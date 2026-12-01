"""入口无关的会话执行：消费模型/工具事件、校验终态并保留完整历史。"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from langchain.agents.middleware.types import InputAgentState
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig

from omt.agent.agent import Agent

from . import settings
from .events import EventHandler, RunEvent
from .skills import discover_skills, render_skills_prompt
from .usage import UsageSnapshot, token_counts, usage_from_messages

if TYPE_CHECKING:
    from langchain_protocol.protocol import MessagesData, ToolsData
    from langgraph.stream import ProtocolEvent


class _MessageEvents:
    """按模型内容块顺序投影正文和 reasoning；finish 只补未发送的尾部。"""

    def __init__(self, emit: EventHandler, message_id: str | None) -> None:
        self.emit: EventHandler = emit
        self.message_id: str = message_id or str(uuid4())
        self.started: bool = False
        self.parts: dict[tuple[str, int], str] = {}

    def consume(self, event: MessagesData) -> None:
        if event["event"] == "message-start":
            if not self.started:
                self.message_id = event["id"]
        elif event["event"] == "content-block-delta":
            delta = event["delta"]
            if delta["type"] == "text-delta":
                self.emit_delta("text", event["index"], delta["text"])
            elif delta["type"] == "reasoning-delta":
                self.emit_delta("reasoning", event["index"], delta["reasoning"])
        elif event["event"] == "content-block-finish":
            block = event["content"]
            if block["type"] == "text":
                self._finish("text", event["index"], block["text"])
            elif block["type"] == "reasoning":
                self._finish("reasoning", event["index"], block.get("reasoning", ""))

    def _finish(self, kind: Literal["text", "reasoning"], index: int, value: str) -> None:
        previous = self.parts.get((kind, index), "")
        if value.startswith(previous):
            self.emit_delta(kind, index, value[len(previous):])

    def emit_delta(self, kind: Literal["text", "reasoning"], index: int, value: str) -> None:
        if not value:
            return
        if not self.started:
            self.emit(RunEvent("assistant.started", message_id=self.message_id))
            self.started = True
        key = (kind, index)
        self.parts[key] = self.parts.get(key, "") + value
        event_kind = "assistant.delta" if kind == "text" else "assistant.reasoning.delta"
        self.emit(RunEvent(event_kind, text=value, message_id=self.message_id))

    def complete(self) -> None:
        if self.started:
            self.emit(RunEvent("assistant.completed", message_id=self.message_id))

    def interrupted_message(self) -> AIMessage | None:
        """保留已收到的正文/思考片段，不猜测未生成完的工具参数。"""
        if not self.parts:
            return None
        return AIMessage(content=[
            {"type": "text", "text": value} if kind == "text"
            else {"type": "reasoning", "reasoning": value}
            for (kind, _), value in self.parts.items()
        ], id=self.message_id)


class _RunEvents:
    """同步/异步共用的根图原始事件投影，不订阅惰性的每工具子通道。"""

    def __init__(self, emit: EventHandler, messages: Sequence[AnyMessage]) -> None:
        """用已提交历史初始化累计下界，每次模型结束（含纯工具请求）更新一次。"""
        self.emit: EventHandler = emit
        self.models: dict[str, _MessageEvents] = {}
        self.tools: dict[str, str] = {}
        self.usage: UsageSnapshot = usage_from_messages(messages)
        self.reported: set[str] = set()
        self.observed_messages: list[AnyMessage] = []  # 补充检查点尚未落盘的可见输出。

    def interrupted_messages(self, saved: list[AnyMessage]) -> list[AnyMessage]:
        """以检查点为准补齐可见输出；完整消息优先于相同 ID 的流式片段。"""
        result = list(saved)
        known = {message.id for message in saved if message.id is not None}
        partial = [model.interrupted_message() for model in self.models.values()]
        for message in [*self.observed_messages, *partial]:
            if message is not None and (message.id is None or message.id not in known):
                result.append(message)
                if message.id is not None:
                    known.add(message.id)
        return result

    def report_usage(self, message_id: str, value: object) -> None:
        """同一消息只计费一次；缺失用量仍通知入口该次统计不完整。"""
        if message_id in self.reported:
            return
        self.reported.add(message_id)
        self.usage = self.usage.add_call(token_counts(value))
        self.emit(RunEvent("usage.updated", message_id=message_id, data=self.usage))

    def consume(self, event: ProtocolEvent) -> None:
        # 与原根级 messages/tool_calls 投影保持一致，不混入子图。
        if event["params"]["namespace"]:
            return
        if event["method"] == "messages":
            # 根图消息通道是 (协议片段或完整消息, metadata)，不是直接的 MessagesData。
            entry: tuple[MessagesData | BaseMessage, dict[str, object]] = event["params"]["data"]
            payload, metadata = entry
            if isinstance(payload, AIMessage) and not isinstance(payload, AIMessageChunk):
                self._whole_message(payload)
            elif isinstance(payload, dict):
                run_id = metadata.get("run_id", "")
                key = run_id if isinstance(run_id, str) else ""
                if payload["event"] == "message-start" and payload["role"] == "ai":
                    self.models[key] = _MessageEvents(self.emit, payload["id"])
                model = self.models.get(key)
                if model is not None:
                    model.consume(payload)
                    if payload["event"] == "message-finish":
                        model.complete()
                        message = model.interrupted_message()
                        if message is not None:
                            self.observed_messages.append(message)
                        self.report_usage(model.message_id, payload.get("usage"))
                        del self.models[key]
        elif event["method"] == "tools":
            data: ToolsData = event["params"]["data"]
            identifier = data["tool_call_id"]
            if data["event"] == "tool-started":
                self.tools[identifier] = data["tool_name"]
                self.emit(RunEvent("tool.started", tool_name=data["tool_name"], data=data.get("input"),
                                   tool_call_id=identifier))
            elif data["event"] == "tool-output-delta":
                self.emit(RunEvent("tool.delta", tool_name=self.tools.get(identifier, identifier),
                                   data=data["delta"], tool_call_id=identifier))
            elif data["event"] == "tool-error":
                self.emit(RunEvent("tool.failed", tool_name=self.tools.pop(identifier, identifier),
                                   text=data["message"], tool_call_id=identifier))
            elif data["event"] == "tool-finished":
                name = self.tools.pop(identifier, identifier)
                output: object = data["output"]
                if isinstance(output, ToolMessage):
                    self.observed_messages.append(output)
                if isinstance(output, ToolMessage) and output.status == "error":
                    self.emit(RunEvent("tool.failed", tool_name=name, text=output.text, data=output,
                                       tool_call_id=identifier))
                else:
                    self.emit(RunEvent("tool.completed", tool_name=name, data=output,
                                       tool_call_id=identifier))

    def _whole_message(self, message: AIMessage) -> None:
        """非原生分片模型可能只返回完整消息；按标准块补发一次，不依赖子通道回放。"""
        self.observed_messages.append(message)
        projection = _MessageEvents(self.emit, message.id)
        blocks = message.content_blocks
        if not any(block["type"] == "reasoning" for block in blocks):
            legacy = message.additional_kwargs.get("reasoning_content")
            if isinstance(legacy, str):
                projection.emit_delta("reasoning", -1, legacy)
        for index, block in enumerate(blocks):
            if block["type"] == "text":
                projection.emit_delta("text", index, block["text"])
            elif block["type"] == "reasoning":
                projection.emit_delta("reasoning", index, block.get("reasoning", ""))
        projection.complete()
        self.report_usage(projection.message_id, message.usage_metadata)


class Conversation:
    """保存一个会话的完整内存历史，供同一实例的后续调用继续使用。

    每轮提交已有历史和新用户消息，成功后以最终状态中的 messages 替换历史。
    保留原始消息对象，包括 AIMessage.tool_calls、ToolMessage 和最终 AIMessage；
    不从终端文本重建历史，也不自行执行工具。有检查点时，失败/取消仍保存
    用户输入、已完成消息与可见部分输出；下一轮由新输入继续，不自动重放旧工具。
    未提供 thread_id 时自动生成 UUID v4，同一 Session 的多轮调用复用该 ID。
    无需 checkpointer 即可在当前进程内连续对话；持久化委托注入的 Checkpointer，不自行管理磁盘文件。
    初始化时将可选提示词文本与 Skills 目录合并为首条 SystemMessage，空内容不插入。
    默认扫描用户和项目 Skills；传入 skill_roots=[] 可关闭扫描。
    同一份基础提示词不要同时传给 Agent.system_prompt 和本会话，避免重复发送。
    load_history() 可从检查点加载已完成或中断的会话；所有操作仅支持顺序调用。
    默认不展示过程，event_handler 可接收事件；终端渲染属于 cli.terminal。
    """

    def __init__(
        self,
        agent: Agent,
        config: RunnableConfig | None = None,
        *,
        system_prompt: str = "",
        skill_roots: Sequence[Path] | None = None,
        event_handler: EventHandler | None = None,
    ) -> None:
        """agent 是已组装的执行器，config 的 thread_id 决定检查点归属。

        system_prompt 是新会话的提示词正文，不是文件路径；skill_roots=None
        扫描默认目录，[] 关闭发现。event_handler 是同步快速回调，None 静默；
        它只接收过程，不得从片段重建历史，最终历史以图终态为准。
        """
        self._event_handler: EventHandler | None = event_handler
        self.agent: Agent = agent
        self.messages: list[AnyMessage] = self._prepare_messages(system_prompt, skill_roots)
        # 复制需要修改的两层字典，避免向调用者的原始配置写入 thread_id。
        self.config: RunnableConfig = {**(config or {})}
        configurable = dict(self.config.get("configurable", {}))
        if "thread_id" not in configurable:
            configurable["thread_id"] = str(uuid4())
        self.config["configurable"] = configurable

    def _prepare_messages(
        self,
        system_prompt: str,
        skill_roots: Sequence[Path] | None,
    ) -> list[AnyMessage]:
        """初始化一次提示词与 Skills 目录，不加载正文、不恢复磁盘历史。"""
        if skill_roots is None:
            # 复用配置根目录，保持路径一致且允许测试隔离；项目版本最后覆盖。
            skill_roots = [
                settings.root / "agent" / "skills",
                Path.cwd() / "skills",
            ]
        result = discover_skills(skill_roots)
        for diagnostic in result.diagnostics:
            self._emit(RunEvent("skills.diagnostic", text=diagnostic))

        skills_prompt = render_skills_prompt(result.skills)
        parts = [part for part in (system_prompt, skills_prompt) if part.strip()]
        if not parts:
            return []
        return [SystemMessage(content="\n\n".join(parts))]

    def _emit(self, event: RunEvent) -> None:
        if self._event_handler is not None:
            self._event_handler(event)

    def _prepare_turn(self, message: str) -> list[AnyMessage]:
        """保留旧上下文，补齐缺失工具结果后追加新输入，不自动重放旧工具。

        缺失结果只表示没有完成记录，不能据此假定工具没有产生副作用。
        已有工具结果（含错误）原样保留，由模型结合新指令决定后续行动。
        """
        messages: list[AnyMessage] = []
        pending: dict[str, str] = {}

        def close_pending() -> None:
            for identifier, name in pending.items():
                messages.append(ToolMessage(
                    content="上轮执行已中断，未获得此工具调用的完成结果；可能已有副作用。"
                            + "请先检查当前状态，再按用户的新指令决定是否重新调用。",
                    tool_call_id=identifier, name=name, status="error",
                ))
            pending.clear()

        for previous in self.messages:
            if isinstance(previous, ToolMessage):
                _ = pending.pop(previous.tool_call_id, None)
            else:
                close_pending()
            messages.append(previous)
            if isinstance(previous, AIMessage):
                for call in previous.tool_calls:
                    identifier = call.get("id")
                    if identifier:
                        pending[identifier] = call["name"]
        close_pending()
        return [*messages, HumanMessage(content=message, id=str(uuid4()))]

    def _execute(self, messages: list[AnyMessage]) -> dict[str, Any] | None:
        """保存新输入后消费根图原始事件；失败时补存已收到的中断上下文。"""
        input_state: InputAgentState = {"messages": [*messages]}
        projection = _RunEvents(self._emit, self.messages)
        persistent = bool(self.agent.agent.checkpointer)
        if persistent:
            # 先持久化新输入，即使创建流失败也能在原会话继续。
            _ = self.agent.agent.update_state(self.config, input_state, as_node="__start__")
        try:
            with self.agent.stream_event(input=input_state, config=self.config) as stream:
                for event in stream:
                    projection.consume(event)
                return stream.output
        except BaseException:
            if persistent:
                snapshot = self.agent.agent.get_state(self.config)
                self.messages = projection.interrupted_messages(list(snapshot.values.get("messages", messages)))
                _ = self.agent.agent.update_state(self.config, {"messages": self.messages}, as_node="__start__")
            self._emit(RunEvent("usage.updated", data=projection.usage.interrupted()))
            raise

    async def _aexecute(self, messages: list[AnyMessage]) -> dict[str, Any] | None:
        """异步保存输入并消费原始事件；异常/取消清理后保存可恢复的上下文。"""
        input_state: InputAgentState = {"messages": [*messages]}
        projection = _RunEvents(self._emit, self.messages)
        persistent = bool(self.agent.agent.checkpointer)
        if persistent:
            # 使用新输入启动一轮，而不是以 None 恢复旧图的待执行工具节点。
            _ = await self.agent.agent.aupdate_state(self.config, input_state, as_node="__start__")
        try:
            async with await self.agent.astream_event(input=input_state, config=self.config) as stream:
                async for event in stream:
                    projection.consume(event)
                return await stream.output()
        except BaseException:
            if persistent:
                snapshot = await self.agent.agent.aget_state(self.config)
                self.messages = projection.interrupted_messages(list(snapshot.values.get("messages", messages)))
                _ = await self.agent.agent.aupdate_state(self.config, {"messages": self.messages}, as_node="__start__")
            self._emit(RunEvent("usage.updated", data=projection.usage.interrupted()))
            raise

    def _commit_result(self, result: dict[str, Any] | None) -> str:
        """只在拿到无待执行工具的最终 AIMessage 后替换历史，返回最后回答。"""
        if result is None:
            raise RuntimeError("Agent 未返回最终状态")
        messages: list[AnyMessage] = list(result["messages"])
        if not messages:
            raise RuntimeError("Agent 未返回最终 AIMessage")
        final_message = messages[-1]
        if not isinstance(final_message, AIMessage) or final_message.tool_calls:
            raise RuntimeError("Agent 未返回最终 AIMessage，可能仍处于工具调用或中断状态")
        self.messages = messages
        return final_message.text

    async def arun(self, message: str) -> str:
        """异步执行一轮；有检查点时失败/取消保留上下文，仍传播执行错误。

        同一实例仅支持顺序调用；CancelledError 原样传播，不被当作普通失败。
        关闭流不保证同步工具线程或已经发生的外部副作用被撤销。
        """
        if not message.strip():
            raise ValueError("message不能为空")
        input_messages = self._prepare_turn(message)
        try:
            result = await self._aexecute(input_messages)
            return self._commit_result(result)
        except Exception as exc:
            self._emit(RunEvent("run.failed", text=str(exc)))
            raise

    def run(self, message: str) -> str:
        """同步执行一轮：发送过程事件，保存完整历史，只返回最后的模型回答文本。

        有检查点时失败仍保留上下文并抛出异常；不会撤销工具副作用。
        """
        if not message.strip():
            raise ValueError("message不能为空")
        input_messages = self._prepare_turn(message)
        try:
            result = self._execute(input_messages)
            return self._commit_result(result)
        except Exception as exc:
            self._emit(RunEvent("run.failed", text=str(exc)))
            raise

    async def load_history(self, thread_id: str) -> None:
        """按 thread_id 加载最新检查点，包括失败/取消后的中间上下文。

        不执行模型或工具，不重新扫描 Skills，不读写会话索引。
        目标缺失、查询失败或被取消时保留当前会话；异常向外传播。
        不支持与 run、arun 或另一次切换并发调用，调用方应先等待当前操作结束。
        """
        if not thread_id.strip():
            raise ValueError("thread_id 不能为空")

        config: RunnableConfig = {**self.config}
        configurable = dict(config.get("configurable", {}))
        # 切换会话时不能沿用旧快照、子图命名空间或检查点映射。
        for key in ("checkpoint_id", "checkpoint_ns", "checkpoint_map"):
            _ = configurable.pop(key, None)
        configurable["thread_id"] = thread_id
        config["configurable"] = configurable
        snapshot = await self.agent.agent.aget_state(config)
        if snapshot.created_at is None:
            raise ValueError("目标会话不存在或没有可恢复的 messages")
        messages: list[AnyMessage] = list(snapshot.values.get("messages", []))

        # 查询和校验都成功后才更新；保留原始消息及其工具调用、附加数据和 ID。
        self.messages, self.config = messages, config

    def get_config(self) -> RunnableConfig:
        """返回当前运行配置；应用入口由 Manager 注入 ID，不反向读取来建索引。"""
        return self.config
