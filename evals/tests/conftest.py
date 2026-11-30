"""为 OMT 评测测试提供默认离线保护。"""

import socket
from pathlib import Path

import pytest

import eval_env


@pytest.fixture(autouse=True)
def isolate_eval_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """评测测试只允许从临时目录查找 .env，不读取使用者配置。"""
    monkeypatch.setattr(eval_env, "__file__", str(tmp_path / "eval_env.py"))


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """在 DNS 和 TCP 连接前拒绝所有真实网络请求，包括 SDK 后台请求。"""
    def reject(*_args: object, **_kwargs: object) -> None:
        """测试只能通过显式替身访问 OMT 或 LangSmith。"""
        pytest.fail("评测测试不允许真实网络请求")

    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setattr(socket, "getaddrinfo", reject)
    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket.socket, "connect_ex", reject)
