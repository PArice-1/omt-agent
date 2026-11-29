"""容器主进程：统一管理 API / Next.js 生命周期，使评测与 Agent 共用任务目录。"""

from __future__ import annotations

import argparse
from http.client import HTTPResponse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import cast
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
# 既支持包导入，也支持镜像 CMD 通过绝对文件路径直接运行。
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.run_web import StopRequested, available_port, stop_processes, wait_for_api


WORKSPACE = Path("/sandbox/workspace")


def container_mode() -> str:
    """模式只接受 idle/web，默认 web；拼写错误必须失败，不能悄悄停在待命状态。"""
    mode = os.environ.get("OMT_CONTAINER_MODE", "web")
    if mode not in ("idle", "web"):
        raise ValueError("OMT_CONTAINER_MODE 只支持 idle 或 web")
    return mode


def health() -> int:
    """idle 表示主进程待命；web 同时检查 API 和前端代理存活，不发送模型请求。"""
    if container_mode() == "idle":
        return 0
    for url in ("http://127.0.0.1:8000/health", "http://127.0.0.1:3000/api/omt/health"):
        with cast(HTTPResponse, urlopen(url, timeout=3)) as response:
            if json.loads(response.read()) != {"status": "ok"}:
                return 1
    return 0


def serve(*, workspace: Path = WORKSPACE, timeout: float = 60.0) -> int:
    """启动单 worker API 和生产构建的前端；任何子进程失败时退出并回收同组进程。

    workspace 是 API、evals 共用的实际 cwd，默认 /sandbox/workspace，不根据单条指令切换。
    timeout 是等待 API /health 的有限正数秒数，默认 60；只影响启动，不限制模型执行时长。
    """
    if not 0 < timeout < float("inf"):
        raise ValueError("启动超时必须为有限正数")
    mode = container_mode()
    processes: list[subprocess.Popen[bytes]] = []

    def stop(signum: int, _frame: object) -> None:
        """把容器停止信号转换为受控退出，finally 只清理本次创建的进程组。"""
        raise StopRequested(signum)

    old_handlers = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        if mode == "idle":
            print("测试容器待命：可执行 omt --plain 配置模型；API 和 Web 尚未启动。", flush=True)
            while True:
                time.sleep(1)
        if not workspace.is_dir():
            raise RuntimeError(f"任务工作目录不存在：{workspace}")
        available_port(8000)
        available_port(3000)
        # 容器内需接受宿主机端口转发；compose.yaml 将两个端口都限制在宿主机回环地址。
        api = subprocess.Popen([
            str(ROOT / "backend/.venv/bin/python"), "-m", "uvicorn", "omt.api.app:create_app",
            "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1",
        ], cwd=workspace, start_new_session=True)
        processes.append(api)
        wait_for_api(api, "http://127.0.0.1:8000", timeout)
        web = subprocess.Popen([
            "node", str(ROOT / "frontend/node_modules/next/dist/bin/next"),
            "start", "--hostname", "0.0.0.0", "--port", "3000",
        ], cwd=ROOT / "frontend", env=dict(os.environ, OMT_BACKEND_URL="http://127.0.0.1:8000"),
            start_new_session=True)
        processes.append(web)
        print("测试工作台已启动：API :8000，Web :3000；Agent 与 evals 共用 " + str(workspace), flush=True)
        while True:
            for name, process in (("API", api), ("Web", web)):
                if process.poll() is not None:
                    raise RuntimeError(f"{name} 已退出，状态码 {process.returncode}。")
            time.sleep(0.2)
    except StopRequested as requested:
        return 128 + requested.signum
    except (OSError, RuntimeError) as error:
        print(f"测试容器启动失败：{error}", file=sys.stderr)
        return 1
    finally:
        for sig in old_handlers:
            _ = signal.signal(sig, signal.SIG_IGN)
        stop_processes(processes)
        for sig, handler in old_handlers.items():
            _ = signal.signal(sig, handler)


class ContainerArguments(argparse.Namespace):
    """容器内部动作，只接受管理主进程或执行无模型请求的健康检查。"""

    action: str = "serve"


def main() -> int:
    """镜像 CMD 和健康检查共用入口；健康失败返回非零，不输出配置或凭据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("action", choices=("serve", "health"))
    args = parser.parse_args(namespace=ContainerArguments())
    try:
        return health() if args.action == "health" else serve()
    except (OSError, ValueError) as error:
        print(f"测试容器状态检查失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
