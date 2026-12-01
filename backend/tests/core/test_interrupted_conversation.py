"""中断上下文回归：本地假模型、临时 SQLite 与内存检查点，不请求真实服务。"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from omt.agent.agent import Agent
from omt.core.conversation import Conversation


def test_async_partial_output_survives_sqlite_reopen_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流中途失败后保留用户指令及已收到的部分文本，重开连接继续时不重复历史。"""
    async def fail_stream(
        self: FakeListChatModel, *args: object, **kwargs: object,
    ) -> AsyncIterator[ChatGenerationChunk]:
        yield ChatGenerationChunk(message=AIMessageChunk(
            content=[{"type": "reasoning", "reasoning": "先检查已有结果", "index": 0}], id="partial-output",
        ))
        yield ChatGenerationChunk(message=AIMessageChunk(
            content=[{"type": "text", "text": "已分析第一部分", "index": 1}], id="partial-output",
        ))
        raise RuntimeError("private-stream-error")

    async def execute() -> None:
        path = tmp_path / "interrupted.sqlite"
        config: RunnableConfig = {"configurable": {"thread_id": "partial"}}
        original = FakeListChatModel._astream
        monkeypatch.setattr(FakeListChatModel, "_astream", fail_stream)
        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            conversation = Conversation(
                Agent(FakeListChatModel(responses=["未使用"]), checkpointer=saver),
                config, system_prompt="保留原系统规则", skill_roots=[],
            )
            with pytest.raises(RuntimeError, match="private-stream-error"):
                await conversation.arun("继续分析这个项目")
            assert [message.text for message in conversation.messages] == [
                "保留原系统规则", "继续分析这个项目", "已分析第一部分",
            ]
        monkeypatch.setattr(FakeListChatModel, "_astream", original)
        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            conversation = Conversation(
                Agent(FakeListChatModel(responses=["剩余部分完成"]), checkpointer=saver),
                skill_roots=[],
            )
            await conversation.load_history("partial")
            assert any(block["type"] == "reasoning" and block.get("reasoning") == "先检查已有结果"
                       for block in conversation.messages[-1].content_blocks)
            assert await conversation.arun("继续") == "剩余部分完成"
            assert [message.text for message in conversation.messages] == [
                "保留原系统规则", "继续分析这个项目", "已分析第一部分", "继续", "剩余部分完成",
            ]
            saved = await conversation.agent.agent.aget_state(conversation.config)
            assert saved.values["messages"] == conversation.messages
    asyncio.run(execute())


def test_sync_partial_output_is_retained_and_can_continue(monkeypatch: pytest.MonkeyPatch) -> None:
    """同步入口与异步入口遵守相同中断契约，部分输出不能冒充成功回答。"""
    def fail_stream(
        self: FakeListChatModel, *args: object, **kwargs: object,
    ) -> Iterator[ChatGenerationChunk]:
        yield ChatGenerationChunk(message=AIMessageChunk(content="已完成的分析片段"))
        raise RuntimeError("本地流失败")

    original = FakeListChatModel._stream
    monkeypatch.setattr(FakeListChatModel, "_stream", fail_stream)
    conversation = Conversation(
        Agent(FakeListChatModel(responses=["继续完成"]), checkpointer=InMemorySaver()),
        skill_roots=[],
    )
    with pytest.raises(RuntimeError, match="本地流失败"):
        conversation.run("原始任务")
    assert [message.text for message in conversation.messages] == ["原始任务", "已完成的分析片段"]
    monkeypatch.setattr(FakeListChatModel, "_stream", original)
    assert conversation.run("继续") == "继续完成"
    assert [message.text for message in conversation.messages] == [
        "原始任务", "已完成的分析片段", "继续", "继续完成",
    ]


def test_stream_creation_failure_keeps_original_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """流尚未创建就失败也不能丢失已接纳的用户输入，恢复后不需要重新描述任务。"""
    async def execute() -> None:
        agent = Agent(FakeListChatModel(responses=["已继续"]), checkpointer=InMemorySaver())
        conversation = Conversation(agent, skill_roots=[])
        original = agent.astream_event
        monkeypatch.setattr(agent, "astream_event", AsyncMock(side_effect=RuntimeError("创建流失败")))
        with pytest.raises(RuntimeError, match="创建流失败"):
            await conversation.arun("原始任务指令")
        restored = Conversation(agent, skill_roots=[])
        await restored.load_history(conversation.config.get("configurable", {})["thread_id"])
        assert [message.text for message in restored.messages] == ["原始任务指令"]
        monkeypatch.setattr(agent, "astream_event", original)
        assert await restored.arun("继续") == "已继续"
        assert [message.text for message in restored.messages] == ["原始任务指令", "继续", "已继续"]
    asyncio.run(execute())


def test_pending_tool_calls_are_closed_without_replaying_completed_tools() -> None:
    """旧检查点部分工具已有结果时，仅补缺失调用的中断结果，不执行旧任务节点。"""
    from typing import Self, override

    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool

    calls: list[str] = []

    @tool
    def old_operation() -> str:
        """不应被历史恢复触发的本地副作用替身。"""
        calls.append("replayed")
        return "不应执行"

    class LocalModel(FakeMessagesListChatModel):
        """允许组装测试工具，但只返回预设的新一轮回答。"""

        @override
        def bind_tools(self, tools: object, **kwargs: object) -> Self:
            return self

    async def execute() -> None:
        agent = Agent(LocalModel(responses=[AIMessage(content="按新指令继续")]),
                      tools=[old_operation], checkpointer=InMemorySaver())
        config: RunnableConfig = {"configurable": {"thread_id": "old-pending"}}
        history = [
            HumanMessage(content="执行两个步骤"),
            AIMessage(content="", tool_calls=[
                {"name": "old_operation", "args": {}, "id": "done"},
                {"name": "old_operation", "args": {}, "id": "pending"},
            ]),
            ToolMessage(content="第一步已完成", tool_call_id="done", artifact={"keep": True}),
        ]
        _ = await agent.agent.aupdate_state(config, {"messages": history}, as_node="model")
        assert (await agent.agent.aget_state(config)).next == ("tools",)
        conversation = Conversation(agent, skill_roots=[])
        await conversation.load_history("old-pending")
        assert not calls and len(conversation.messages) == 3
        assert await conversation.arun("继续") == "按新指令继续"
        assert calls == []
        results = [message for message in conversation.messages if isinstance(message, ToolMessage)]
        assert len(results) == 2
        assert results[0].tool_call_id == "done" and results[0].artifact == {"keep": True}
        assert results[0].status == "success"
        assert results[1].tool_call_id == "pending" and results[1].status == "error"
        assert "副作用" in results[1].text
        assert [message.text for message in conversation.messages][-2:] == ["继续", "按新指令继续"]
    asyncio.run(execute())
