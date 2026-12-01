"""HTTP 与会话管理集成测试：临时 SQLite、真实 Agent 图和本地假模型。"""

import asyncio
import json
import sqlite3
from collections.abc import AsyncGenerator, Iterator, Sequence
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any, Self, override
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.outputs import ChatResult
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import Field, SecretStr, ValidationError

from omt.agent.agent import Agent
from omt.api.app import create_app
from omt.api.settings import ApiSettings
from omt.core.configuration import StdioServerSettings, HttpServerSettings
from omt.core import bootstrap, model_configuration, settings as settings_module
from omt.ai.model import Model
from omt.core.session_manager import SessionError, SessionManager
from omt.core.store import SessionStore


TOKEN = "test-only-http-token-not-a-model-key"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
SCHEMA = """
CREATE TABLE sessions (
    thread_id TEXT PRIMARY KEY NOT NULL,
    workspace_path TEXT NOT NULL,
    title TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class LocalModel(FakeMessagesListChatModel):
    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)

    @override
    def bind_tools(self, tools: Sequence[object], **kwargs: Any) -> Self:
        return self

    @override
    async def _agenerate(
        self, messages: list[BaseMessage], stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None, **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        return await super()._agenerate(messages, stop, run_manager, **kwargs)


class FlakyModel(LocalModel):
    """在第 failure_call 次请求抛安全测试异常，其他请求仍走真实本地图。

    failure_call 从 1 计数；只失败一次，用来验证显式继续时的完整上下文。
    """

    failure_call: int = 1
    calls: int = 0

    @override
    async def _agenerate(
        self, messages: list[BaseMessage], stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None, **kwargs: Any,
    ) -> ChatResult:
        self.calls += 1
        if self.calls == self.failure_call:
            self.seen_messages.append(list(messages))
            raise RuntimeError("private-upstream-failure")
        return await super()._agenerate(messages, stop, run_manager, **kwargs)


@pytest.fixture(autouse=True)
def isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings_module, "root", tmp_path / ".omt")
    settings_module.load_settings.cache_clear()
    # 即使宿主机配置了这些环境变量，离线测试也只使用显式配置。
    for name in ("OMT_API_ACCESS_TOKEN", "OMT_API_DB_PATH", "OMT_API_WORKSPACE_PATH",
                 "OMT_API_MCP_SERVERS", "OMT_API_SKILL_ROOTS", "OMT_API_MAX_CONCURRENT_RUNS",
                 "defaultProvider", "defaultModel"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMT_API_MCP_SERVERS", "{}")
    yield
    settings_module.load_settings.cache_clear()


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "api.sqlite"
    with closing(sqlite3.connect(path)) as connection:
        _ = connection.executescript(SCHEMA)
        connection.commit()
    return path


@pytest.fixture
def options(database: Path, tmp_path: Path) -> ApiSettings:
    return ApiSettings(db_path=database, workspace_path=tmp_path, skill_roots=[])


def application(options: ApiSettings, model: LocalModel, tools: Sequence[BaseTool] = ()) -> FastAPI:
    """注入真实 SessionRuntime 和本地模型；配置与数据库均位于测试临时目录。"""
    _ = model_configuration.save_model_login(
        model_configuration.ModelLogin(provider="deepseek", api_key=SecretStr("test-only-key"),
                                       model_name="test-model"), model_names=["test-model"],
    )

    @asynccontextmanager
    async def factory(config: ApiSettings) -> AsyncGenerator[bootstrap.SessionRuntime]:
        """保持真实 Runtime/Manager/Saver 生命周期，只替换模型和工具输入。"""
        async with AsyncSqliteSaver.from_conn_string(str(config.db_path)) as saver:
            manager = SessionManager(
                Agent(model, tools=tools, checkpointer=saver), SessionStore(config.db_path),
                workspace_path=config.workspace_path, system_prompt="私有系统提示词",
                skill_roots=config.skill_roots or [], max_concurrent_runs=config.max_concurrent_runs,
            )
            selection = settings_module.load_settings()
            definition = settings_module.load_model_store()[selection.defaultProvider].models[0]
            runtime = bootstrap.SessionRuntime(manager, selection, definition, saver, tools)
            try:
                yield runtime
            finally:
                await runtime.aclose()
    return create_app(options, runtime_factory=factory)


def new_session(client: TestClient) -> str:
    response = client.post("/api/omt/sessions", json={"title": "测试会话"}, headers=HEADERS)
    assert response.status_code == 201
    return response.json()["session_id"]


@pytest.mark.parametrize("token", ["", TOKEN])
@pytest.mark.parametrize("headers", [{}, HEADERS, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic invalid"}])
def test_http_sessions_do_not_require_bearer(
    options: ApiSettings, token: str, headers: dict[str, str],
) -> None:
    # 即使保留了旧令牌配置，当前路由也不会恢复鉴权；四个业务接口均验证。
    configured = options.model_copy(update={"access_token": SecretStr(token)})
    model = LocalModel(responses=[AIMessage(content="免认证回答")])
    with TestClient(application(configured, model)) as client:
        response = client.post("/api/omt/sessions", json={}, headers=headers)
        assert response.status_code == 201
        session_id = response.json()["session_id"]
        response = client.get("/api/omt/sessions", headers=headers)
        assert response.status_code == 200
        assert [item["session_id"] for item in response.json()] == [session_id]
        response = client.get(f"/api/omt/sessions/{session_id}/messages", headers=headers)
        assert response.status_code == 200 and response.json() == []
        response = client.post(
            f"/api/omt/sessions/{session_id}/runs", json={"message": "本地请求"}, headers=headers,
        )
        assert response.status_code == 200
        assert response.json()["answer"] == "免认证回答"
        history = client.get(f"/api/omt/sessions/{session_id}/messages", headers=headers)
        assert history.status_code == 200
        assert [item["text"] for item in history.json()] == ["本地请求", "免认证回答"]
        assert "WWW-Authenticate" not in response.headers


@pytest.mark.parametrize("headers", [{}, HEADERS])
def test_http_input_validation_and_health(options: ApiSettings, headers: dict[str, str]) -> None:
    model = LocalModel(responses=[AIMessage(content="未调用")])
    app = application(options, model)
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 200
        # OpenAPI 与实际路由都只暴露固定业务前缀，不保留版本路径别名。
        paths = set(client.get("/openapi.json").json()["paths"])
        assert paths == {
            "/health", "/api/omt/runtime", "/api/omt/providers", "/api/omt/models",
            "/api/omt/model-logins", "/api/omt/model-logins/{login_id}/confirm",
            "/api/omt/runtime/model", "/api/omt/runtime/thinking", "/api/omt/sessions",
            "/api/omt/sessions/{session_id}/messages", "/api/omt/sessions/{session_id}/runs",
            "/api/omt/sessions/{session_id}/runs/stream",
        }
        for path in ("/api/v1/runtime", "/api/v2/sessions", "/api/omt/api/v1/sessions"):
            assert client.get(path).status_code == 404
        for message in ("", " \n", "a\x00b", "x" * 32001, 42):
            response = client.post(
                "/api/omt/sessions/missing/runs", json={"message": message}, headers=headers,
            )
            assert response.status_code == 422
            assert response.json()["error"]["code"] == "invalid_request"
            assert "input" not in response.text
        response = client.post("/api/omt/sessions", json={"workspace_path": "/arbitrary"}, headers=headers)
        assert response.status_code == 422
        assert client.get("/api/omt/sessions", headers=headers).json() == []
    assert model.seen_messages == []


def test_http_multiturn_restart_empty_session_and_history_projection(
    options: ApiSettings, database: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    @tool(response_format="content_and_artifact")
    def local_note() -> tuple[str, dict[str, str]]:
        """返回本地测试结果及不可展示的内部字段。"""
        return "公开工具结果", {"internal": "不可展示的 artifact"}

    model = LocalModel(responses=[
        AIMessage(content="读取中", tool_calls=[{"name": "local_note", "args": {}, "id": "call-1"}]),
        AIMessage(content="第一轮回答", response_metadata={"internal": "模型内部元数据"}),
    ])
    app = application(options, model, [local_note])
    with TestClient(app) as client:
        session_id = new_session(client)
        empty_id = new_session(client)
        assert client.get(f"/api/omt/sessions/{session_id}/messages", headers=HEADERS).json() == []
        with closing(sqlite3.connect(database)) as connection:
            _ = connection.execute("UPDATE sessions SET updated_at = '2000-01-01 00:00:00'")
            connection.commit()
        response = client.post(f"/api/omt/sessions/{session_id}/runs", json={"message": "  读取\n"}, headers=HEADERS)
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "completed" and data["answer"] == "第一轮回答"
        assert data["run_id"] and data["session_id"] == session_id
        history = client.get(f"/api/omt/sessions/{session_id}/messages", headers=HEADERS)
        assert [item["role"] for item in history.json()] == ["user", "assistant", "tool", "assistant"]
        assert history.json()[0]["text"] == "  读取\n"
        assert history.json()[1]["tool_calls"][0]["id"] == "call-1"
        assert history.json()[2]["tool_call_id"] == "call-1"
        assert "私有系统提示词" not in history.text
        assert "不可展示的 artifact" not in history.text and "模型内部元数据" not in history.text
        assert client.get("/api/omt/sessions", headers=HEADERS).json()[0]["session_id"] == session_id

    # 新应用、新 Manager、新 Saver 连接，不复用内存会话。
    second_model = LocalModel(responses=[AIMessage(content="第二轮回答"), AIMessage(content="空会话首轮")])
    with TestClient(application(options, second_model, [local_note])) as client:
        response = client.post(f"/api/omt/sessions/{session_id}/runs", json={"message": "继续"}, headers=HEADERS)
        assert response.status_code == 200 and response.json()["answer"] == "第二轮回答"
        history = client.get(f"/api/omt/sessions/{session_id}/messages", headers=HEADERS).json()
        assert len(history) == 6
        assert sum(isinstance(item, SystemMessage) for item in second_model.seen_messages[0]) == 1
        assert client.post(f"/api/omt/sessions/{empty_id}/runs", json={"message": "首轮"}, headers=HEADERS).status_code == 200

    with closing(sqlite3.connect(database)) as connection:
        row = connection.execute("SELECT updated_at, title FROM sessions WHERE thread_id = ?", (session_id,)).fetchone()
    assert row[0] != "2000-01-01 00:00:00" and row[1] == "测试会话"
    assert "[助手]" not in capsys.readouterr().out


def test_http_missing_foreign_and_pending_sessions(options: ApiSettings, tmp_path: Path) -> None:
    """目录隔离仍生效；只有用户输入的旧检查点可直接读取并继续。"""
    async def seed() -> None:
        store = SessionStore(options.db_path)
        await store.insert_session("foreign", tmp_path / "other")
        await store.insert_session("pending", tmp_path)
        async with AsyncSqliteSaver.from_conn_string(str(options.db_path)) as saver:
            agent = Agent(LocalModel(responses=[AIMessage(content="未调用")]), checkpointer=saver)
            _ = await agent.agent.aupdate_state(
                {"configurable": {"thread_id": "pending"}},
                {"messages": [HumanMessage(content="尚未完成")]},
            )
    asyncio.run(seed())
    model = LocalModel(responses=[AIMessage(content="未调用")])
    with TestClient(application(options, model)) as client:
        assert len(client.get("/api/omt/sessions", headers=HEADERS).json()) == 1
        for session_id in ("missing", "foreign"):
            for suffix in ("messages", "runs"):
                url = f"/api/omt/sessions/{session_id}/{suffix}"
                response = (client.get(url, headers=HEADERS) if suffix == "messages"
                            else client.post(url, json={"message": "hi"}, headers=HEADERS))
                assert response.status_code == 404
        history = client.get("/api/omt/sessions/pending/messages")
        assert history.status_code == 200 and history.json()[0]["text"] == "尚未完成"
        response = client.post("/api/omt/sessions/pending/runs", json={"message": "继续"}, headers=HEADERS)
        assert response.status_code == 200
        assert [message.text for message in model.seen_messages[0]] == ["尚未完成", "继续"]


def test_http_failed_run_keeps_context_and_accepts_explicit_continuation(options: ApiSettings) -> None:
    """失败响应脱敏，但不封锁会话；继续时补缺失工具结果，不重放旧调用。"""
    calls: list[str] = []

    @tool
    async def broken() -> str:
        """模拟带内部细节的工具失败。"""
        calls.append("broken")
        raise RuntimeError("private-test-marker-do-not-expose")

    model = LocalModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "broken", "args": {}, "id": "broken-1"}]),
        AIMessage(content="继续处理完成"),
    ])
    with TestClient(application(options, model, [broken])) as client:
        session_id = new_session(client)
        url = f"/api/omt/sessions/{session_id}/runs"
        response = client.post(url, json={"message": "执行"}, headers=HEADERS)
        assert response.status_code == 502
        assert response.json()["error"]["code"] == "run_failed"
        assert response.json()["error"]["run_id"]
        assert "private-test-marker" not in response.text
        history = client.get(f"/api/omt/sessions/{session_id}/messages")
        assert history.status_code == 200
        assert history.json()[0]["text"] == "执行"
        assert calls == ["broken"] and len(model.seen_messages) == 1
        retry = client.post(url, json={"message": "继续"}, headers=HEADERS)
        assert retry.status_code == 200 and retry.json()["answer"] == "继续处理完成"
        assert calls == ["broken"]
        continued = model.seen_messages[-1]
        result = next(message for message in continued if isinstance(message, ToolMessage))
        assert result.status == "error" and result.tool_call_id == "broken-1"
        assert "中断" in result.text and "副作用" in result.text
        assert "private-test-marker" not in result.text
        assert continued[-1].text == "继续"
        with closing(sqlite3.connect(options.db_path)) as connection:
            _ = connection.execute("DROP TABLE sessions")
            connection.commit()
        response = client.get("/api/omt/sessions", headers=HEADERS)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "storage_unavailable"
        assert "sessions" not in response.json()["error"]["message"]


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("restart", [False, True])
def test_failed_model_context_survives_and_continues(
    options: ApiSettings, streaming: bool, restart: bool,
) -> None:
    """JSON/SSE 失败都保留原指令；同进程或重新打开 SQLite 后可显式继续。"""
    model = FlakyModel(responses=[AIMessage(content="接着完成")])
    with TestClient(application(options, model)) as client:
        session_id = new_session(client)
        suffix = "runs/stream" if streaming else "runs"
        url = f"/api/omt/sessions/{session_id}/{suffix}"
        failed = client.post(url, json={"message": "不要丢掉这条任务指令"})
        if streaming:
            events = [json.loads(line[6:]) for line in failed.text.splitlines() if line.startswith("data: ")]
            assert events[-1]["type"] == "run.failed"
        else:
            assert failed.status_code == 502
        assert "private-upstream-failure" not in failed.text
        history = client.get(f"/api/omt/sessions/{session_id}/messages")
        assert history.status_code == 200
        assert [message["text"] for message in history.json()] == ["不要丢掉这条任务指令"]
        assert model.calls == 1  # 读取上下文不会自动重试模型。
        if not restart:
            continued = client.post(url, json={"message": "继续"})
            assert continued.status_code == 200
            assert "接着完成" in continued.text
            assert [message.text for message in model.seen_messages[-1]][-2:] == ["不要丢掉这条任务指令", "继续"]
    if restart:
        second = LocalModel(responses=[AIMessage(content="重启后继续完成")])
        with TestClient(application(options, second)) as client:
            result = client.post(f"/api/omt/sessions/{session_id}/runs", json={"message": "继续"})
            assert result.status_code == 200 and result.json()["answer"] == "重启后继续完成"
            assert [message.text for message in second.seen_messages[0]][-2:] == ["不要丢掉这条任务指令", "继续"]


def test_completed_skill_tool_context_is_not_replayed_after_failure(options: ApiSettings) -> None:
    """已读取的技能正文和工具结果跨失败保留，继续不重复执行已完成的工具。"""
    calls: list[str] = []
    skill_root = options.workspace_path / "skills"
    skill_file = skill_root / "repair" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    _ = skill_file.write_text("---\nname: repair\ndescription: 修复任务\n---\n技能步骤：先检查现有结果，再完成剩余任务。")
    configured = options.model_copy(update={"skill_roots": [skill_root]})

    @tool
    def read_skill() -> str:
        """模拟已激活技能的正文读取，只操作测试内存。"""
        calls.append("read")
        return skill_file.read_text()

    model = FlakyModel(failure_call=2, responses=[
        AIMessage(content="先读技能", tool_calls=[{"name": "read_skill", "args": {}, "id": "skill-1"}]),
        AIMessage(content="使用已有技能上下文继续完成"),
    ])
    with TestClient(application(configured, model, [read_skill])) as client:
        session_id = new_session(client)
        url = f"/api/omt/sessions/{session_id}/runs"
        assert client.post(url, json={"message": "按技能执行任务"}).status_code == 502
        before = client.get(f"/api/omt/sessions/{session_id}/messages")
        assert before.status_code == 200 and calls == ["read"]
        assert sum(message["role"] == "tool" for message in before.json()) == 1
        continued = client.post(url, json={"message": "继续"})
        assert continued.status_code == 200 and calls == ["read"]
        messages = model.seen_messages[-1]
        results = [message for message in messages if isinstance(message, ToolMessage)]
        assert len(results) == 1 and "技能步骤" in results[0].text
        assert str(skill_file) in messages[0].text and "技能步骤" not in messages[0].text
        assert results[0].status == "success" and messages[-1].text == "继续"
        assert sum(isinstance(message, SystemMessage) for message in messages) == 1


def test_timestamp_failure_returns_completed_with_warning(
    options: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken_update(self: SessionStore, thread_id: str) -> str:
        raise sqlite3.OperationalError("private database location")
    monkeypatch.setattr(SessionStore, "update_session_updated_at", broken_update)
    with TestClient(application(options, LocalModel(responses=[AIMessage(content="已完成")]))) as client:
        session_id = new_session(client)
        response = client.post(f"/api/omt/sessions/{session_id}/runs", json={"message": "执行"}, headers=HEADERS)
        assert response.status_code == 200
        assert response.json()["answer"] == "已完成"
        assert response.json()["warnings"] == ["session_timestamp_update_failed"]
        assert len(client.get(f"/api/omt/sessions/{session_id}/messages", headers=HEADERS).json()) == 2


@pytest.mark.parametrize("limit", [1, 2])
def test_manager_concurrency_cancellation_and_shutdown(options: ApiSettings, limit: int) -> None:
    async def execute() -> None:
        started = asyncio.Event()
        cleaned = asyncio.Event()

        @tool
        async def wait_here() -> str:
            """等待测试取消，不操作外部资源。"""
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            return "不可到达"

        model = LocalModel(responses=[
            AIMessage(content="", tool_calls=[{"name": "wait_here", "args": {}, "id": "wait-1"}]),
            AIMessage(content="另一会话完成"),
        ])
        async with AsyncSqliteSaver.from_conn_string(str(options.db_path)) as saver:
            manager = SessionManager(
                Agent(model, tools=[wait_here], checkpointer=saver), SessionStore(options.db_path),
                workspace_path=options.workspace_path, system_prompt="系统", skill_roots=[],
                max_concurrent_runs=limit,
            )
            first = await manager.create_session()
            second = await manager.create_session()
            task = asyncio.create_task(manager.run(first.thread_id, "等待"))
            try:
                await asyncio.wait_for(started.wait(), 5)
                with pytest.raises(SessionError) as raised:
                    await manager.run(first.thread_id, "重入")
                assert raised.value.code == "session_busy"
                if limit == 1:
                    with pytest.raises(SessionError) as raised:
                        await manager.run(second.thread_id, "另一个")
                    assert raised.value.code == "capacity_exceeded"
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                    assert cleaned.is_set()
                    assert (await manager.run(second.thread_id, "另一个")).answer == "另一会话完成"
                else:
                    assert (await manager.run(second.thread_id, "另一个")).answer == "另一会话完成"
                await manager.aclose()
                assert cleaned.is_set() and task.done()
                history = await saver.aget_tuple({"configurable": {"thread_id": second.thread_id}})
                assert history is not None
                assert [m.text for m in history.checkpoint["channel_values"]["messages"] if isinstance(m, HumanMessage)] == ["另一个"]
                with pytest.raises(SessionError) as raised:
                    await manager.run(second.thread_id, "关闭后")
                assert raised.value.code == "manager_closed"
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await manager.aclose()
    asyncio.run(execute())


@pytest.mark.parametrize("token", [None, "", " ", "short-test-token", TOKEN])
def test_settings_accept_optional_access_token(token: str | None) -> None:
    configured = ApiSettings() if token is None else ApiSettings(access_token=SecretStr(token))
    assert configured.access_token.get_secret_value() == (token if token is not None else "")
    if token is not None and token.strip():
        assert token not in repr(configured)


def test_settings_and_unconfigured_startup(
    options: ApiSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OMT_API_ACCESS_TOKEN", TOKEN)
    assert ApiSettings().access_token.get_secret_value() == TOKEN
    missing = options.model_copy(update={"db_path": tmp_path / "missing.sqlite"})
    with TestClient(create_app(missing)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/omt/runtime").json()["ready"] is False
        assert client.post("/api/omt/sessions", json={}).status_code == 503
    assert not missing.db_path.exists()
    with pytest.raises(ValueError):
        with TestClient(create_app(options.model_copy(update={"workspace_path": tmp_path / "other"}))):
            pytest.fail("错误工作目录不得启动")

    # 配置齐全但数据库缺失/缺表时保留配置入口，不自动建库或修复。
    directory = settings_module.root / "agent"
    directory.mkdir(parents=True)
    (directory / "settings.json").write_text(json.dumps({
        "defaultProvider": "deepseek", "defaultModel": "test-model",
    }), encoding="utf-8")
    (directory / "auth.json").write_text(json.dumps({
        "deepseek": {"type": "api_key", "key": "test-only-key"},
    }), encoding="utf-8")
    (directory / "model-store.json").write_text(json.dumps({
        "deepseek": {"models": [{"id": "test-model", "baseUrl": "https://example.test"}]},
    }), encoding="utf-8")
    with TestClient(create_app(missing)) as client:
        assert client.get("/api/omt/runtime").json()["configured"] is True
        assert client.get("/api/omt/runtime").json()["ready"] is False
    assert not missing.db_path.exists()
    with closing(sqlite3.connect(options.db_path)) as connection:
        _ = connection.execute("DROP TABLE sessions")
        connection.commit()
    with TestClient(create_app(options)) as client:
        assert client.get("/api/omt/runtime").json()["ready"] is False
        assert client.get("/api/omt/providers").status_code == 200


def test_default_lifespan_builds_dependencies_once_and_cleans_up(
    options: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = settings_module.root / "agent"
    directory.mkdir(parents=True)
    _ = (directory / "settings.json").write_text(json.dumps({
        "defaultProvider": "deepseek", "defaultModel": "test-model",
    }), encoding="utf-8")
    (directory / "auth.json").write_text(json.dumps({
        "deepseek": {"type": "api_key", "key": "test-only-key"},
    }), encoding="utf-8")
    (directory / "model-store.json").write_text(json.dumps({
        "deepseek": {"models": [{"id": "test-model", "baseUrl": "https://example.test"}]},
    }), encoding="utf-8")
    # 每轮使用独立消息，避免假模型循环复用已分配 ID 的对象替换旧历史。
    model = LocalModel(responses=[AIMessage(content="本地回答"), AIMessage(content="本地回答")])
    wrapper = Mock(spec=Model)
    wrapper.model = model
    model_factory = Mock(return_value=wrapper)
    discover = AsyncMock(return_value=[])
    monkeypatch.setattr(bootstrap, "build_model", model_factory)
    monkeypatch.setattr(bootstrap, "get_tools", discover)
    configured = options.model_copy(update={"mcp_servers": {
        "local": StdioServerSettings(transport="stdio", command="test-not-executed", args=[]),
    }})
    app = create_app(configured)
    model_factory.assert_not_called()
    discover.assert_not_called()
    with TestClient(app) as client:
        session_id = new_session(client)
        for message in ("第一轮", "第二轮"):
            response = client.post(f"/api/omt/sessions/{session_id}/runs", json={"message": message}, headers=HEADERS)
            assert response.status_code == 200
            assert response.json()["answer"] == "本地回答"
        model_factory.assert_called_once()
        discover.assert_awaited_once()
        assert discover.call_args.args[0]["local"]["command"] == "test-not-executed"
    # 离开 lifespan 后 Manager 不再可用，且 SQLite 连接已退出上下文。
    response = client.get("/api/omt/sessions", headers=HEADERS)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "manager_closed"


def test_api_mcp_is_optional_and_ignores_cli_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMT_API_MCP_SERVERS")
    monkeypatch.setenv("OMT_CLI_MCP_SERVERS", '{"local": {"transport": "stdio", "command": "fake-server"}}')
    assert ApiSettings().mcp_servers == {}


def test_api_mcp_environment_can_disable_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMT_API_MCP_SERVERS", "{}")
    monkeypatch.setenv("OMT_CLI_MCP_SERVERS", '{"local": {"transport": "stdio", "command": "fake-server"}}')
    assert ApiSettings().mcp_servers == {}


def test_api_mcp_invalid_environment_does_not_fall_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMT_API_MCP_SERVERS", '{"local": {"transport": "stdio", "command": ""}}')
    with pytest.raises(ValidationError):
        _ = ApiSettings()


def test_mcp_configuration_is_explicit_and_secrets_are_not_rendered(
    options: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert options.mcp_servers == {}
    monkeypatch.setenv("OMT_API_ACCESS_TOKEN", TOKEN)
    monkeypatch.setenv("OMT_API_MCP_SERVERS", json.dumps({
        "http": {"transport": "streamable_http", "url": "https://example.test/mcp",
                 "headers": {"Authorization": "test-only-private-header"}},
    }))
    configured = ApiSettings()
    assert set(configured.mcp_servers) == {"http"}
    connection = configured.mcp_servers["http"].connection()
    assert connection["transport"] == "streamable_http"
    assert isinstance(configured.mcp_servers["http"], HttpServerSettings)
    assert "test-only-private-header" not in repr(configured)
    assert TOKEN not in repr(configured)
    short_token = "short-private-token"
    short_configured = ApiSettings(access_token=SecretStr(short_token))
    assert short_configured.access_token.get_secret_value() == short_token
    assert short_token not in repr(short_configured)
    # 令牌不再触发校验错误，改用仍非法的运行容量检查异常脱敏。
    with pytest.raises(ValidationError) as raised:
        _ = ApiSettings(access_token=SecretStr(short_token), max_concurrent_runs=0)
    assert "max_concurrent_runs" in str(raised.value)
    assert short_token not in str(raised.value)
    assert TOKEN not in str(raised.value)
    assert "test-only-private-header" not in str(raised.value)


def test_cli_and_http_share_one_manager_without_leaking_terminal_output(
    options: ApiSettings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from httpx import ASGITransport, AsyncClient
    from prompt_toolkit import PromptSession
    from prompt_toolkit.input import DummyInput
    from prompt_toolkit.output import DummyOutput
    from omt.cli.app import run_cli
    from omt.cli.settings import CliSettings

    _ = model_configuration.save_model_login(
        model_configuration.ModelLogin(provider="deepseek", api_key=SecretStr("test-only-key"),
                                       model_name="test-model"), model_names=["test-model"],
    )

    async def execute() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(options.db_path)) as saver:
            model = LocalModel(responses=[AIMessage(content="CLI 回答"), AIMessage(content="HTTP 回答")])
            manager = SessionManager(
                Agent(model, checkpointer=saver), SessionStore(options.db_path),
                workspace_path=options.workspace_path, system_prompt="共享规则", skill_roots=[],
            )

            selection = settings_module.load_settings()
            definition = settings_module.load_model_store()[selection.defaultProvider].models[0]
            runtime = bootstrap.SessionRuntime(manager, selection, definition, saver, [])

            @asynccontextmanager
            async def http_factory(_config: ApiSettings) -> AsyncGenerator[bootstrap.SessionRuntime]:
                """HTTP 只注入 Runtime；最外层持有共享资源，CLI 仍借用其 Manager。"""
                yield runtime

            @asynccontextmanager
            async def cli_factory(config: CliSettings) -> AsyncGenerator[SessionManager]:
                yield manager

            app = create_app(options, runtime_factory=http_factory)
            try:
                async with app.router.lifespan_context(app):
                    async with AsyncClient(transport=ASGITransport(app), base_url="http://local.test") as client:
                        response = await client.post("/api/omt/sessions", json={}, headers=HEADERS)
                        session_id = response.json()["session_id"]
                        reader = AsyncMock(side_effect=["/resume", "/resume 1", "CLI 问题", "/exit"])
                        monkeypatch.setattr("omt.cli.app.read_input", reader)
                        await run_cli(
                            CliSettings(db_path=options.db_path, workspace_path=options.workspace_path),
                            manager_factory=cli_factory,
                            terminal=PromptSession(input=DummyInput(), output=DummyOutput()),
                        )
                        assert capsys.readouterr().out.count("CLI 回答") == 1
                        response = await client.post(
                            f"/api/omt/sessions/{session_id}/runs", json={"message": "HTTP 问题"}, headers=HEADERS,
                        )
                        assert response.status_code == 200 and response.json()["answer"] == "HTTP 回答"
                        assert capsys.readouterr().out == ""
                        history = await client.get(f"/api/omt/sessions/{session_id}/messages", headers=HEADERS)
                        assert [m["text"] for m in history.json()] == ["CLI 问题", "CLI 回答", "HTTP 问题", "HTTP 回答"]
            finally:
                await runtime.aclose()
    asyncio.run(execute())
