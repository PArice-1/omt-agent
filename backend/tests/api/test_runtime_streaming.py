"""运行设置、首次配置及 SSE 的离线契约；真实图和 SQLite，不访问上游。"""

import asyncio
import json
import os
import sqlite3
from collections.abc import AsyncGenerator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any, Self, override
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatResult
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.prebuilt import ToolRuntime
from starlette.types import Message, Scope
from starlette.requests import ClientDisconnect
from pydantic import SecretStr

from omt.agent.agent import Agent
from omt.ai.model import Model
from omt.api.app import create_app
from omt.api.schemas import RuntimeResponse, StreamEvent
from omt.api.settings import ApiSettings
from omt.core import bootstrap, model_configuration, settings
from omt.core.session_manager import SessionError, SessionManager
from omt.core.store import SessionRecord, SessionStore, initialize_session_database


MODELS = ["deepseek-flash", "deepseek-v4-pro", "test-plain"]
KEY = "test-only-preview-secret"


class RecordingModel(FakeMessagesListChatModel):
    seen: list[list[BaseMessage]] = []

    @override
    def bind_tools(self, tools: Sequence[object], **kwargs: Any) -> Self:
        return self

    @override
    async def _agenerate(
        self, messages: list[BaseMessage], stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None, **kwargs: Any,
    ) -> ChatResult:
        self.seen.append(list(messages))
        return await super()._agenerate(messages, stop, run_manager, **kwargs)


@pytest.fixture(autouse=True)
def isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk_reasoning: Callable[..., None],
) -> Iterator[None]:
    for model in MODELS[:2]:
        sdk_reasoning("deepseek", model, ("low", "high", "max"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "root", tmp_path / ".omt")
    for name in tuple(os.environ):
        if name.startswith("OMT_API_") or name in {"defaultProvider", "defaultModel"}:
            monkeypatch.delenv(name, raising=False)
    settings.load_settings.cache_clear()
    monkeypatch.setattr(model_configuration, "discover_models", AsyncMock(return_value=MODELS))
    monkeypatch.setattr(bootstrap, "get_tools", AsyncMock(return_value=[]))
    yield
    settings.load_settings.cache_clear()


@pytest.fixture
def config(tmp_path: Path) -> ApiSettings:
    return ApiSettings(db_path=tmp_path / "state.sqlite", workspace_path=tmp_path, skill_roots=[], mcp_servers={})


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> list[RecordingModel]:
    models: list[RecordingModel] = []

    def build(selection: settings.Settings, *, definition: settings.ModelDefinition | None = None) -> Model:
        model = RecordingModel(responses=[AIMessage(content=f"回答:{selection.defaultModel}"),
                                          AIMessage(content="后续回答")])
        models.append(model)
        wrapper = Mock(spec=Model)
        wrapper.model = model
        return wrapper

    monkeypatch.setattr(bootstrap, "build_model", build)
    return models


def seed(config: ApiSettings, model: str = "deepseek-flash") -> None:
    model_configuration.save_model_login(
        model_configuration.ModelLogin(provider="deepseek", api_key=SecretStr(KEY), model_name=model), model_names=MODELS,
    )
    initialize_session_database(config.db_path)


def preview(client: TestClient) -> str:
    response = client.post("/api/omt/model-logins", json={"provider": "deepseek", "api_key": KEY})
    assert response.status_code == 201
    assert KEY not in response.text
    return response.json()["login_id"]


def session(client: TestClient) -> str:
    response = client.post("/api/omt/sessions", json={})
    assert response.status_code == 201
    return response.json()["session_id"]


def events(body: str) -> list[StreamEvent]:
    return [StreamEvent.model_validate_json(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


def application(config: ApiSettings, model: RecordingModel, tools: Sequence[BaseTool] = ()) -> FastAPI:
    """为流式契约注入真实 SessionRuntime，所有配置、历史及工具均由测试创建。"""
    seed(config)

    @asynccontextmanager
    async def factory(options: ApiSettings) -> AsyncGenerator[bootstrap.SessionRuntime]:
        """持有 Runtime 与 Saver，退出时先关闭当前 Manager 再释放数据库连接。"""
        async with AsyncSqliteSaver.from_conn_string(str(options.db_path)) as saver:
            manager = SessionManager(Agent(model, tools=tools, checkpointer=saver), SessionStore(options.db_path),
                                     workspace_path=options.workspace_path, system_prompt="私有系统提示词",
                                     skill_roots=[], max_concurrent_runs=options.max_concurrent_runs)
            selection = settings.load_settings()
            definition = settings.load_model_store()[selection.defaultProvider].models[0]
            runtime = bootstrap.SessionRuntime(manager, selection, definition, saver, tools)
            try:
                yield runtime
            finally:
                await runtime.aclose()
    return create_app(config, runtime_factory=factory)


def test_usage_stream_aligns_initial_window_each_model_call_and_restart_history(
    config: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """连接即给容量；工具请求也统计，终态快照不重复累计，重启可从历史恢复。"""
    from omt.core.usage import UsageSnapshot

    monkeypatch.setattr("omt.ai.litellm_backend.get_context_window", Mock(return_value=272000))

    @tool
    def local_lookup() -> str:
        """返回内存值，不访问外部服务。"""
        return "结果"

    model = RecordingModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "local_lookup", "args": {}, "id": "usage-tool"}],
                  usage_metadata={"input_tokens": 20000, "output_tokens": 1000, "total_tokens": 21000}),
        AIMessage(content="完成", usage_metadata={"input_tokens": 25000, "output_tokens": 2200, "total_tokens": 27200}),
        AIMessage(content="第二轮", usage_metadata={"input_tokens": 30000, "output_tokens": 2000, "total_tokens": 32000}),
    ])
    app = application(config, model, [local_lookup])
    with TestClient(app) as client:
        initial = UsageSnapshot.model_validate(client.get("/api/omt/runtime").json()["usage"])
        assert initial.total_tokens == 0 and initial.context_used_percent == 0
        assert initial.context_window == 272000 and initial.context_remaining_tokens == 272000
        identifier = session(client)
        output = events(client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "查询"}).text)
        assert output[0].type == "run.started" and output[0].data["usage"] == initial.model_dump()
        reports = [UsageSnapshot.model_validate(event.data["usage"]) for event in output if event.type == "usage.updated"]
        assert [report.total_tokens for report in reports] == [21000, 48200]
        assert reports[-1].context_used_percent == 10 and reports[-1].context_remaining_tokens == 244800
        assert output[-1].type == "run.completed" and output[-1].data["usage"] == reports[-1].model_dump()
    with TestClient(app) as client:
        history = client.get(f"/api/omt/sessions/{identifier}/messages").json()
        assert [message["usage"]["total_tokens"] for message in history if message["role"] == "assistant"] == [21000, 27200]
        output = events(client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "继续"}).text)
        assert UsageSnapshot.model_validate(output[0].data["usage"]).total_tokens == 48200
        assert UsageSnapshot.model_validate(output[-1].data["usage"]).total_tokens == 80200
        assert len(model.seen) == 3


def test_usage_unknown_model_missing_report_and_model_switch_are_explicit(
    config: ApiSettings, sdk: list[RecordingModel], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未知目录/未报告用量不虚报零；切模型响应在下一次请求前就更新容量。"""
    from omt.core.usage import UsageSnapshot

    seed(config)
    monkeypatch.setattr("omt.ai.litellm_backend.get_context_window",
                        lambda *, provider, model: 272000 if model == "deepseek-flash" else None)
    with TestClient(create_app(config)) as client:
        assert client.get("/api/omt/runtime").json()["usage"]["context_window"] == 272000
        identifier = session(client)
        output = events(client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "没有用量"}).text)
        snapshot = UsageSnapshot.model_validate(output[-1].data["usage"])
        assert snapshot.total_tokens == 0 and not snapshot.usage_complete
        assert snapshot.context_tokens is None and snapshot.context_used_percent is None
        changed = client.put("/api/omt/runtime/model", json={"provider": "deepseek", "model": "test-plain"}).json()
        assert changed["usage"]["context_window"] is None
        output = events(client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "未知窗口"}).text)
        assert UsageSnapshot.model_validate(output[0].data["usage"]).context_window is None
        assert UsageSnapshot.model_validate(output[-1].data["usage"]).usage_complete is False


def test_runtime_factory_supports_switching_and_closes_current_manager(
    config: ApiSettings, sdk: list[RecordingModel],
) -> None:
    """注入的工厂走完整配置路径，切换后退出也必须关闭继任 Manager。"""
    seed(config)
    opened: list[bootstrap.SessionRuntime] = []
    closed: list[bool] = []

    @asynccontextmanager
    async def factory(options: ApiSettings) -> AsyncGenerator[bootstrap.SessionRuntime]:
        """记录真实 Runtime 上下文的进入与退出，不替换会话或模型切换实现。"""
        async with bootstrap.open_session_runtime(options) as runtime:
            opened.append(runtime)
            yield runtime
        closed.append(True)

    app = create_app(config, runtime_factory=factory)
    assert not opened and not sdk
    with TestClient(app) as client:
        state = RuntimeResponse.model_validate(client.get("/api/omt/runtime").json())
        assert state.configured and state.ready and state.mutable
        assert state.thinking is not None and state.thinking.model == "deepseek-flash"
        assert client.get("/api/omt/providers").status_code == 200
        assert client.get("/api/omt/models").status_code == 200
        identifier = session(client)
        old_manager = opened[0].manager
        response = client.put("/api/omt/runtime/model", json={"provider": "deepseek", "model": "test-plain"})
        assert response.status_code == 200
        assert response.json()["thinking"]["model"] == "test-plain"
        assert opened[0].manager is not old_manager
        result = client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": "继续"})
        assert result.status_code == 200 and result.json()["answer"] == "回答:test-plain"
        assert len(opened) == 1 and not closed
    assert closed == [True]
    with pytest.raises(SessionError) as raised:
        _ = asyncio.run(opened[0].manager.create_session())
    assert raised.value.code == "manager_closed"


@pytest.mark.parametrize("cancel", [False, True])
def test_request_lease_blocks_switch_before_manager_admission(
    config: ApiSettings, sdk: list[RecordingModel], monkeypatch: pytest.MonkeyPatch, cancel: bool,
) -> None:
    """请求已借用但 Manager 尚未占位时禁止切换，成功或取消后均释放借用。"""
    from httpx import ASGITransport, AsyncClient
    seed(config)

    async def execute() -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        original = SessionManager.create_session

        async def blocked_create(manager: SessionManager, title: str | None = None) -> SessionRecord:
            """在进入真实会话登记前等待，暴露仅由请求借用保护的时间窗口。"""
            entered.set()
            await release.wait()
            return await original(manager, title)

        monkeypatch.setattr(SessionManager, "create_session", blocked_create)
        app = create_app(config)
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://local.test") as client:
                pending = asyncio.create_task(client.post("/api/omt/sessions", json={}))
                try:
                    _ = await asyncio.wait_for(entered.wait(), 5)
                    state = RuntimeResponse.model_validate((await client.get("/api/omt/runtime")).json())
                    assert state.busy is True and state.running == 0
                    rejected = await client.put("/api/omt/runtime/thinking", json={"level": "high"})
                    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "manager_busy"
                    if cancel:
                        _ = pending.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await pending
                    else:
                        release.set()
                        assert (await asyncio.wait_for(pending, 5)).status_code == 201
                    assert (await client.get("/api/omt/runtime")).json()["busy"] is False
                    switched = await client.put("/api/omt/runtime/thinking", json={"level": "high"})
                    assert switched.status_code == 200 and switched.json()["thinking"]["level"] == "high"
                    assert len(sdk) == 2
                finally:
                    _ = pending.cancel()
                    _ = await asyncio.gather(pending, return_exceptions=True)
    asyncio.run(execute())


def test_first_configuration_is_preview_then_confirm_and_runs(config: ApiSettings, sdk: list[RecordingModel]) -> None:
    with TestClient(create_app(config)) as client:
        status = client.get("/api/omt/runtime").json()
        assert status["configured"] is False and status["ready"] is False
        assert client.get("/api/omt/models").json() == []
        assert client.get("/api/omt/providers").json() == [
            {"provider": provider, "logged_in": False,
             "requires_api_key": model_configuration.provider_requires_api_key(provider)}
            for provider in model_configuration.supported_providers()
        ]
        assert not settings.root.exists() and not config.db_path.exists() and not sdk
        assert client.post("/api/omt/sessions", json={}).json()["error"]["code"] == "runtime_not_ready"
        login_id = preview(client)
        assert not settings.root.exists() and not config.db_path.exists()
        invalid = client.post(f"/api/omt/model-logins/{login_id}/confirm", json={"model": "unknown"})
        assert invalid.status_code == 422
        response = client.post(f"/api/omt/model-logins/{login_id}/confirm", json={"model": "deepseek-flash"})
        assert response.status_code == 200
        assert response.json()["configuration_saved"] and response.json()["runtime_ready"]
        assert not response.json()["runtime"]["changing"]
        assert response.json()["error"] is None
        assert config.db_path.exists() and len(sdk) == 1
        expected_levels = ["none", "low", "high", "max"]
        assert response.json()["runtime"]["thinking"]["available_levels"] == expected_levels
        assert client.get("/api/omt/runtime").json()["thinking"]["available_levels"] == expected_levels
        catalog = client.get("/api/omt/models").json()
        assert set(item["model"] for item in catalog) == set(MODELS)
        assert next(item for item in catalog if item["model"] == "deepseek-flash")["available_levels"] == expected_levels
        assert client.post(f"/api/omt/model-logins/{login_id}/confirm", json={"model": "deepseek-flash"}).status_code == 404
        identifier = session(client)
        assert client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": "你好"}).json()["answer"] == "回答:deepseek-flash"
        for path in ("/api/omt/runtime", "/api/omt/models", "/api/omt/providers"):
            assert KEY not in client.get(path).text


@pytest.mark.parametrize("key_fields", [{}, {"api_key": None}, {"api_key": ""}, {"api_key": "test-unused-key"}])
def test_ollama_configuration_without_key_runs_switches_and_restarts(
    config: ApiSettings, monkeypatch: pytest.MonkeyPatch, key_fields: dict[str, str | None],
) -> None:
    names = ["qwen3:8b", "llama3.2:latest"]
    discover = AsyncMock(return_value=names)
    monkeypatch.setattr(model_configuration, "discover_models", discover)
    factory = Mock(return_value=RecordingModel(responses=[
        AIMessage(content="本地回答"), AIMessage(content="本地后续回答"),
    ]))
    monkeypatch.setattr("omt.ai.litellm_backend.initialize_litellm_model", factory)
    with TestClient(create_app(config)) as client:
        providers = client.get("/api/omt/providers").json()
        assert next(item for item in providers if item["provider"] == "ollama") == {
            "provider": "ollama", "logged_in": False, "requires_api_key": False,
        }
        preview_response = client.post("/api/omt/model-logins", json={"provider": "ollama", **key_fields})
        assert preview_response.status_code == 201
        assert not settings.root.exists() and not config.db_path.exists()
        assert discover.call_args.args[0].api_key is None
        response = client.post(f"/api/omt/model-logins/{preview_response.json()['login_id']}/confirm",
                               json={"model": names[0]})
        assert response.status_code == 200
        assert response.json()["configuration_saved"] and response.json()["runtime_ready"]
        assert not (settings.root / "agent" / "auth.json").exists()
        assert {item["model"] for item in client.get("/api/omt/models").json()} == set(names)
        identifier = session(client)
        assert client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": "你好"}).json()["answer"] == "本地回答"
        switched = client.put("/api/omt/runtime/model", json={"provider": "ollama", "model": names[1]})
        assert switched.status_code == 200 and switched.json()["thinking"]["model"] == names[1]
        assert factory.call_args.kwargs["model"] == names[1] and "api_key" not in factory.call_args.kwargs
        streamed = client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "继续"})
        assert events(streamed.text)[-1].type == "run.completed"
        assert settings.load_settings().defaultModel == names[0]
        assert "test-unused-key" not in preview_response.text + response.text
    with TestClient(create_app(config)) as client:
        status = client.get("/api/omt/runtime").json()
        assert status["configured"] and status["ready"] and status["thinking"]["model"] == names[0]
        restored = client.get(f"/api/omt/sessions/{identifier}/messages")
        assert restored.status_code == 200
        assert [item["text"] for item in restored.json()] == ["你好", "本地回答", "继续", "本地后续回答"]
    assert not (settings.root / "agent" / "auth.json").exists()


@pytest.mark.parametrize("failure", ["unavailable", "empty"])
def test_ollama_preview_failure_reports_service_not_key(
    failure: str, config: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    discover = (AsyncMock(side_effect=ValueError("test-private-marker")) if failure == "unavailable" else
                AsyncMock(return_value=[]))
    monkeypatch.setattr(model_configuration, "discover_models", discover)
    with TestClient(create_app(config)) as client:
        response = client.post("/api/omt/model-logins", json={"provider": "ollama"})
        assert response.status_code == 422 and response.json()["error"]["code"] == "login_preview_failed"
        assert "推理服务" in response.json()["error"]["message"]
        assert "API Key" not in response.text and "test-private-marker" not in response.text
    assert not settings.root.exists() and not config.db_path.exists()


def test_preview_limits_expiry_and_errors_do_not_persist(
    config: ApiSettings, sdk: list[RecordingModel], monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr("omt.api.runtime.monotonic", lambda: now[0])
    limited = config.model_copy(update={"login_preview_limit": 1, "login_preview_ttl": 2})
    with TestClient(create_app(limited)) as client:
        login_id = preview(client)
        assert client.post("/api/omt/model-logins", json={"provider": "deepseek", "api_key": KEY}).status_code == 429
        now[0] += 3
        assert client.post(f"/api/omt/model-logins/{login_id}/confirm", json={"model": MODELS[0]}).status_code == 404
        preview(client)
        assert not settings.root.exists() and not sdk
    with TestClient(create_app(config)) as client:
        assert client.post(f"/api/omt/model-logins/{login_id}/confirm", json={"model": MODELS[0]}).status_code == 404
        monkeypatch.setattr(model_configuration, "discover_models", AsyncMock(side_effect=RuntimeError(KEY)))
        response = client.post("/api/omt/model-logins", json={"provider": "deepseek", "api_key": KEY})
        assert response.status_code == 422 and KEY not in response.text
        for body in ({"provider": "deepseek", "api_key": " "}, {"provider": "deepseek", "api_key": KEY, "base_url": "https://example.test"}):
            response = client.post("/api/omt/model-logins", json=body)
            assert response.status_code == 422 and KEY not in response.text
        assert not settings.root.exists() and not config.db_path.exists()


def test_confirmation_reports_saved_but_not_enabled(
    config: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bootstrap, "build_model", Mock(side_effect=RuntimeError(KEY)))
    with TestClient(create_app(config)) as client:
        login_id = preview(client)
        response = client.post(f"/api/omt/model-logins/{login_id}/confirm", json={"model": MODELS[0]})
        data = response.json()
        assert data["configuration_saved"] is True and data["runtime_ready"] is False
        assert data["error"]["code"] == "runtime_initialization_failed"
        assert KEY not in response.text
        assert settings.load_settings().defaultModel == MODELS[0]
        assert client.get("/api/omt/runtime").json()["ready"] is False


def test_quick_switch_and_thinking_preserve_history_and_configuration(
    config: ApiSettings, sdk: list[RecordingModel], monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed(config)
    files = {path: path.read_bytes() for path in (settings.root / "agent").iterdir()}
    with TestClient(create_app(config)) as client:
        identifier = session(client)
        assert client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": "第一轮"}).status_code == 200
        response = client.put("/api/omt/runtime/thinking", json={"level": "high"})
        assert response.status_code == 200 and response.json()["thinking"]["reasoning_effort"] == "high"
        assert response.json()["changing"] is False
        assert client.put("/api/omt/runtime/thinking", json={"level": "unknown"}).status_code == 422
        response = client.put("/api/omt/runtime/model", json={"provider": "deepseek", "model": "test-plain"})
        assert response.json()["thinking"]["level"] == "high"
        assert response.json()["thinking"]["reasoning_effort"] == "none"
        assert response.json()["thinking"]["available_levels"] == ["none"]
        assert client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": "第二轮"}).json()["answer"] == "回答:test-plain"
        assert [m.text for m in sdk[-1].seen[0] if m.type == "human"] == ["第一轮", "第二轮"]
        assert len(client.get("/api/omt/sessions").json()) == 1
        assert files == {path: path.read_bytes() for path in (settings.root / "agent").iterdir()}
        monkeypatch.setattr(bootstrap, "build_model", Mock(side_effect=RuntimeError(KEY)))
        response = client.put("/api/omt/runtime/model", json={"provider": "deepseek", "model": MODELS[1]})
        assert response.status_code == 502 and KEY not in response.text
        assert client.get("/api/omt/runtime").json()["thinking"]["model"] == "test-plain"


def test_deepseek_v4_flash_can_select_max_with_real_sdk_metadata(config: ApiSettings) -> None:
    """旧 Flash ID 不使用 SDK 元数据替身；网页读取与切换档位都不发起模型请求。"""
    model = "deepseek-v4-flash"
    model_configuration.save_model_login(
        model_configuration.ModelLogin(provider="deepseek", api_key=SecretStr(KEY), model_name=model),
        model_names=[model],
    )
    initialize_session_database(config.db_path)
    with TestClient(create_app(config)) as client:
        state = RuntimeResponse.model_validate_json(client.get("/api/omt/runtime").content).thinking
        assert state is not None and state.available_levels == ["none", "low", "high", "max"]
        assert client.get("/api/omt/models").json() == [
            {"provider": "deepseek", "model": model, "available_levels": state.available_levels, "current": True},
        ]
        selected = client.put("/api/omt/runtime/thinking", json={"level": "max"})
        assert selected.status_code == 200
        thinking = RuntimeResponse.model_validate_json(selected.content).thinking
        assert thinking is not None and thinking.level == thinking.reasoning_effort == "max"
        assert client.put("/api/omt/runtime/thinking", json={"level": "medium"}).status_code == 422


def test_restart_uses_saved_defaults_not_temporary_selection(config: ApiSettings, sdk: list[RecordingModel]) -> None:
    seed(config)
    with TestClient(create_app(config)) as client:
        assert client.put("/api/omt/runtime/thinking", json={"level": "high"}).status_code == 200
        assert client.put("/api/omt/runtime/model", json={"provider": "deepseek", "model": "test-plain"}).status_code == 200
    with TestClient(create_app(config)) as client:
        state = client.get("/api/omt/runtime").json()["thinking"]
        assert state["model"] == "deepseek-flash" and state["level"] == "none"


def test_inflight_previews_are_limited_and_cancellation_releases_slot(
    config: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from httpx import ASGITransport, AsyncClient

    async def execute() -> None:
        entered = asyncio.Event()

        async def discover(connection: model_configuration.ProviderConnection) -> list[str]:
            entered.set()
            await asyncio.Event().wait()
            return MODELS

        monkeypatch.setattr(model_configuration, "discover_models", discover)
        app = create_app(config.model_copy(update={"login_preview_limit": 1}))
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://local.test") as client:
                pending = asyncio.create_task(client.post("/api/omt/model-logins", json={"provider": "deepseek", "api_key": KEY}))
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    rejected = await client.post("/api/omt/model-logins", json={"provider": "deepseek", "api_key": KEY})
                    assert rejected.status_code == 429
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                    monkeypatch.setattr(model_configuration, "discover_models", AsyncMock(return_value=MODELS))
                    assert (await client.post("/api/omt/model-logins", json={"provider": "deepseek", "api_key": KEY})).status_code == 201
                    assert not settings.root.exists()
                finally:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
    asyncio.run(execute())


def test_switch_cancellation_blocks_new_work_and_keeps_old_runtime(
    config: ApiSettings, sdk: list[RecordingModel], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from httpx import ASGITransport, AsyncClient
    seed(config)

    async def execute() -> None:
        entered = asyncio.Event()
        app = create_app(config)
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://local.test") as client:
                async def blocked_build(*args: object, **kwargs: object) -> Agent:
                    entered.set()
                    await asyncio.Event().wait()
                    raise AssertionError("不可到达")
                monkeypatch.setattr(bootstrap, "build_agent", blocked_build)
                pending = asyncio.create_task(client.put("/api/omt/runtime/model", json={"provider": "deepseek", "model": "test-plain"}))
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    assert (await client.get("/api/omt/runtime")).json()["changing"] is True
                    assert (await client.post("/api/omt/sessions", json={})).status_code == 409
                    assert (await client.put("/api/omt/runtime/thinking", json={"level": "high"})).status_code == 409
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                    current = (await client.get("/api/omt/runtime")).json()
                    assert current["changing"] is False and current["thinking"]["model"] == "deepseek-flash"
                    identifier = (await client.post("/api/omt/sessions", json={})).json()["session_id"]
                    response = await client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": "继续"})
                    assert response.json()["answer"] == "回答:deepseek-flash"
                finally:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
    asyncio.run(execute())


def test_stream_protocol_reasoning_tool_links_and_restart_history(config: ApiSettings) -> None:
    @tool
    def note(value: str, runtime: ToolRuntime) -> str:
        """返回本地文本。"""
        runtime.emit_output_delta({"progress": value})
        return f"结果:{value}"

    model = RecordingModel(responses=[
        AIMessage(id="plan", content=[{"type": "reasoning", "reasoning": "先分析"},
                                       {"type": "text", "text": "读取中"}],
                  tool_calls=[{"id": "call-1", "name": "note", "args": {"value": "一"}},
                              {"id": "call-2", "name": "note", "args": {"value": "二"}}]),
        AIMessage(id="final", content=[{"type": "reasoning", "reasoning": "再总结"},
                                       {"type": "text", "text": "最终答案"}]),
    ])
    with TestClient(application(config, model, [note])) as client:
        identifier = session(client)
        response = client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "执行"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        # 检查原始网络帧，避免 Pydantic 忽略多余字段掩盖 version 未移除。
        assert all('"version"' not in line for line in response.text.splitlines() if line.startswith("data: "))
        received = events(response.text)
        assert received[0].type == "run.started" and received[-1].type == "run.completed"
        assert received[0].data["thinking"] == client.get("/api/omt/runtime").json()["thinking"]
        assert [item.seq for item in received] == list(range(1, len(received) + 1))
        assert len({item.run_id for item in received}) == 1
        assert all(item.session_id == identifier for item in received)
        assert [item.data["delta"] for item in received if item.type == "assistant.reasoning.delta"] == ["先分析", "再总结"]
        assert received[-1].data["answer"] == "最终答案"
        tools = [item for item in received if item.type.startswith("tool.")]
        assert {item.tool_call_id for item in tools} == {"call-1", "call-2"}
        assert all(item.role == "tool" for item in tools)
        assert {item.tool_call_id for item in tools if item.type == "tool.delta"} == {"call-1", "call-2"}
        assistant_ids = {item.message_id for item in received if item.type == "assistant.started"}
        history = client.get(f"/api/omt/sessions/{identifier}/messages").json()
        assert assistant_ids == {item["message_id"] for item in history if item["role"] == "assistant"}
        assert [item.get("reasoning") for item in history if item["role"] == "assistant"] == ["先分析", "再总结"]
        assert "私有系统提示词" not in response.text
        schema = client.get("/openapi.json").json()
        stream_schema = schema["paths"]["/api/omt/sessions/{session_id}/runs/stream"]["post"]
        assert set(stream_schema["responses"]["200"]["content"]) == {"text/event-stream"}
        assert stream_schema["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith("/HttpErrorResponse")
    with TestClient(application(config, RecordingModel(responses=[AIMessage(content="后续")]))) as client:
        restored = client.get(f"/api/omt/sessions/{identifier}/messages").json()
        assert restored == history


def test_history_projects_legacy_reasoning_without_duplicating_standard_blocks(config: ApiSettings) -> None:
    model = RecordingModel(responses=[
        AIMessage(content="旧回答", additional_kwargs={"reasoning_content": "旧思考"}),
        AIMessage(content=[{"type": "reasoning", "reasoning": "标准思考"}, {"type": "text", "text": "新回答"}],
                  additional_kwargs={"reasoning_content": "标准思考"}),
    ])
    with TestClient(application(config, model)) as client:
        identifier = session(client)
        for prompt in ("第一轮", "第二轮"):
            assert client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": prompt}).status_code == 200
        history = client.get(f"/api/omt/sessions/{identifier}/messages").json()
        assert [item["reasoning"] for item in history if item["role"] == "assistant"] == ["旧思考", "标准思考"]
        assert [item["text"] for item in history if item["role"] == "assistant"] == ["旧回答", "新回答"]


def test_stream_rejections_and_sanitized_execution_failure(config: ApiSettings) -> None:
    """接纳失败仍拒绝；执行失败脱敏并保留上下文，允许显式继续。"""
    @tool
    async def broken() -> str:
        """抛出私有异常。"""
        raise RuntimeError(KEY)

    model = RecordingModel(responses=[AIMessage(content="", tool_calls=[{"name": "broken", "id": "bad", "args": {}}],
        usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}), AIMessage(content="继续完成")])
    with TestClient(application(config, model, [broken])) as client:
        assert client.post("/api/omt/sessions/missing/runs/stream", json={"message": "执行"}).status_code == 404
        assert not model.seen
        identifier = session(client)
        response = client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "执行"})
        received = events(response.text)
        assert response.status_code == 200 and received[-1].type == "run.failed"
        assert received[-1].data["code"] == "run_failed" and KEY not in response.text
        usage = received[-1].data["usage"]
        assert isinstance(usage, dict) and usage["total_tokens"] == 120
        assert usage["usage_complete"] is False and usage["context_tokens"] is None
        assert not any(item.type == "run.completed" for item in received)
        assert client.get(f"/api/omt/sessions/{identifier}/messages").status_code == 200
        retry = client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "继续"})
        assert retry.status_code == 200 and events(retry.text)[-1].type == "run.completed"
        assert events(retry.text)[-1].data["answer"] == "继续完成"


def test_handled_tool_error_and_timestamp_warning_still_complete(
    config: ApiSettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    @tool
    def handled() -> ToolMessage:
        """返回已处理的工具错误，而非抛出执行异常。"""
        return ToolMessage(content="可展示的错误说明", status="error", tool_call_id="handled-call")

    async def fail_timestamp(self: SessionStore, thread_id: str) -> str:
        raise sqlite3.OperationalError(KEY)

    monkeypatch.setattr(SessionStore, "update_session_updated_at", fail_timestamp)
    model = RecordingModel(responses=[
        AIMessage(content="", tool_calls=[{"id": "handled-call", "name": "handled", "args": {}}]),
        AIMessage(content="错误已解释"),
    ])
    with TestClient(application(config, model, [handled])) as client:
        identifier = session(client)
        response = client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "执行"})
        received = events(response.text)
        assert any(item.type == "tool.failed" and item.data["text"] == "可展示的错误说明" for item in received)
        assert received[-1].type == "run.completed"
        assert received[-1].data["warnings"] == ["session_timestamp_update_failed"]
        assert received[-1].data["answer"] == "错误已解释" and KEY not in response.text


def test_stream_storage_failure_before_admission_is_http_error(config: ApiSettings) -> None:
    model = RecordingModel(responses=[AIMessage(content="不应执行")])
    with TestClient(application(config, model)) as client:
        with closing(sqlite3.connect(config.db_path)) as connection:
            _ = connection.execute("DROP TABLE sessions")
            connection.commit()
        response = client.post("/api/omt/sessions/any/runs/stream", json={"message": "执行"})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "storage_unavailable"
        assert "run.started" not in response.text and not model.seen


def request_scope(path: str) -> Scope:
    return {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "scheme": "http", "path": path,
            "raw_path": path.encode(), "query_string": b"", "root_path": "",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1234), "server": ("local.test", 80)}


@pytest.mark.parametrize("mode", ["disconnect", "receive_disconnect", "send_timeout", "complete"])
def test_live_stream_is_incremental_and_disconnect_cleans_up(
    config: ApiSettings, sdk: list[RecordingModel], monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    """真实 ASGI 断线清理后可读上下文并继续，运行期间仍保留互斥/容量限制。"""
    seed(config)
    configured = config.model_copy(update={"stream_send_timeout": 0.5})

    async def execute() -> None:
        started, cleaned, release, got_data, allow_finish = (asyncio.Event() for _ in range(5))

        @tool
        async def wait_here() -> str:
            """等待测试释放或取消。"""
            started.set()
            try:
                await release.wait()
                return "完成"
            finally:
                cleaned.set()

        model = RecordingModel(responses=[AIMessage(content="准备", tool_calls=[{"name": "wait_here", "id": "wait", "args": {}}]),
                                          AIMessage(content="完成回答"), AIMessage(content="另一会话回答")])
        monkeypatch.setattr(bootstrap, "build_agent", AsyncMock(side_effect=lambda model, **kw: Agent(model.model, tools=[wait_here], checkpointer=kw["checkpointer"])))
        monkeypatch.setattr(bootstrap, "build_model", lambda *a, **kw: Mock(model=model))
        app = create_app(configured)
        from httpx import ASGITransport, AsyncClient
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://local.test") as client:
                identifier = (await client.post("/api/omt/sessions", json={})).json()["session_id"]
                body = json.dumps({"message": "执行"}).encode()
                sent_request = False
                chunks: list[bytes] = []

                async def receive() -> Message:
                    nonlocal sent_request
                    if not sent_request:
                        sent_request = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    if mode == "receive_disconnect":
                        await got_data.wait()
                        await allow_finish.wait()
                        return {"type": "http.disconnect"}
                    await asyncio.Event().wait()
                    return {"type": "http.disconnect"}

                async def send(message: Message) -> None:
                    if message["type"] == "http.response.body" and message.get("body"):
                        chunks.append(message["body"])
                        if b"event: tool.started" in message["body"]:
                            got_data.set()
                            await started.wait()
                            await allow_finish.wait()
                            if mode == "disconnect":
                                raise OSError("client disconnected")
                            if mode in {"send_timeout", "receive_disconnect"}:
                                await asyncio.Event().wait()
                            release.set()

                scope = request_scope(f"/api/omt/sessions/{identifier}/runs/stream")
                if mode == "receive_disconnect":
                    scope["asgi"] = {"version": "3.0", "spec_version": "2.0"}
                task = asyncio.create_task(app(scope, receive, send))
                try:
                    await asyncio.wait_for(got_data.wait(), 5)
                    # 运行尚未结束时客户端已经拿到开始和正文，而非结束后一次返回。
                    assert any(b"event: run.started" in chunk for chunk in chunks)
                    assert any(b"event: assistant.text.delta" in chunk for chunk in chunks)
                    await asyncio.wait_for(started.wait(), 5)
                    assert (await client.get("/api/omt/runtime")).json()["busy"] is True
                    assert (await client.put("/api/omt/runtime/thinking", json={"level": "high"})).status_code == 409
                    assert (await client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "重入"})).status_code == 409
                    other = (await client.post("/api/omt/sessions", json={})).json()["session_id"]
                    assert (await client.post(f"/api/omt/sessions/{other}/runs/stream", json={"message": "满载"})).status_code == 429
                    allow_finish.set()
                    if mode in {"complete", "receive_disconnect"}:
                        await asyncio.wait_for(task, 5)
                    else:
                        with pytest.raises(ClientDisconnect):
                            await asyncio.wait_for(task, 5)
                    await asyncio.wait_for(cleaned.wait(), 5)
                    assert (await client.get("/api/omt/runtime")).json()["busy"] is False
                    history = await client.get(f"/api/omt/sessions/{identifier}/messages")
                    assert history.status_code == 200
                    assert history.json()[0]["text"] == "执行"
                    resumed = await client.post(f"/api/omt/sessions/{identifier}/runs", json={"message": "继续"})
                    assert resumed.status_code == 200
                    assert resumed.json()["answer"] == ("另一会话回答" if mode == "complete" else "完成回答")
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
    asyncio.run(execute())


@pytest.mark.parametrize("limit", ["bytes", "events"])
def test_buffer_overflow_terminates_and_releases_capacity(config: ApiSettings, limit: str) -> None:
    update = {"stream_buffer_bytes": 1024} if limit == "bytes" else {"stream_buffer_events": 1}
    limited = config.model_copy(update=update)
    model = RecordingModel(responses=[AIMessage(content="X" * 4000), AIMessage(content="下一会话")])
    with TestClient(application(limited, model)) as client:
        identifier = session(client)
        response = client.post(f"/api/omt/sessions/{identifier}/runs/stream", json={"message": "大输出"})
        received = events(response.text)
        assert received[-1].type == "run.failed"
        assert received[-1].data["code"] == "stream_buffer_exceeded"
        assert "X" * 4000 not in response.text
        other = session(client)
        assert client.post(f"/api/omt/sessions/{other}/runs", json={"message": "继续"}).status_code == 200
