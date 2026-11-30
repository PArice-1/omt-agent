"""用临时程序验证单容器 API/Web 主进程的启动顺序、工作目录和退出清理，不调用真实后端。"""

from __future__ import annotations

from functools import cached_property
import io
import json
import os
from pathlib import Path
import shutil
import select
import signal
import subprocess
import sys
import tempfile
import time
from typing import cast, override
import unittest
from unittest.mock import patch

from scripts.evals import container


SOURCE = Path(__file__).resolve().parents[1]
FAKE_PROCESS = '''
import json, os, signal, subprocess, sys, time
from pathlib import Path
name = "api" if "uvicorn" in sys.argv else "web"
root = Path(os.environ["FAKE_ROOT"])
def record(event):
    with (root / "events.jsonl").open("a") as stream:
        stream.write(json.dumps(event) + "\\n")
record({"name": name, "pid": os.getpid(), "cwd": os.getcwd(), "args": sys.argv[1:],
        "url": os.environ.get("OMT_BACKEND_URL")})
if os.environ.get("FAKE_EXIT") == name:
    raise SystemExit(7)
worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
record({"name": "worker", "pid": worker.pid})
def stop(signum, frame):
    worker.terminate()
    worker.wait(timeout=3)
    raise SystemExit(128 + signum)
signal.signal(signal.SIGTERM, stop)
while True:
    time.sleep(0.05)
'''
ISOLATED_RUNNER = '''
import json, os, sys, time
from pathlib import Path
from scripts.evals import container
root = Path(os.environ["FAKE_ROOT"])
container.ROOT = root
container.available_port = lambda port: None
def ready(process, url, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("API 提前退出")
        path = root / "events.jsonl"
        if path.exists() and os.environ.get("FAKE_HANG") != "1":
            events = [json.loads(line) for line in path.read_text().splitlines()]
            if any(event["name"] == "worker" for event in events):
                return
        time.sleep(0.01)
    raise RuntimeError("API 启动超时")
container.wait_for_api = ready
raise SystemExit(container.serve(workspace=root / "workspace", timeout=0.3))
'''


class ContainerProcessTests(unittest.TestCase):
    """通过真实测试子进程覆盖容器主进程能力，所有网络探测和业务程序都使用替身。"""

    @cached_property
    def root(self) -> Path:
        temporary = tempfile.TemporaryDirectory(prefix="omt-container-")
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    @cached_property
    def env(self) -> dict[str, str]:
        values = os.environ.copy()
        values.update(FAKE_ROOT=str(self.root), OMT_CONTAINER_MODE="web", PYTHONPATH=str(self.root),
                      PATH=str(self.root / "bin") + os.pathsep + os.environ["PATH"])
        return values

    @override
    def setUp(self) -> None:
        """复制脚本与极小前后端结构，测试启动的只能是本用例生成的进程。"""
        _ = shutil.copytree(SOURCE / "scripts", self.root / "scripts")
        (self.root / "workspace").mkdir()
        (self.root / "frontend/node_modules/next/dist/bin").mkdir(parents=True)
        (self.root / "frontend/node_modules/next/dist/bin/next").touch()
        for path in (self.root / "backend/.venv/bin/python", self.root / "bin/node"):
            path.parent.mkdir(parents=True, exist_ok=True)
            _ = path.write_text(f"#!{sys.executable}\n" + FAKE_PROCESS)
            path.chmod(0o755)
        _ = (self.root / "runner.py").write_text(ISOLATED_RUNNER)

    def events(self) -> list[dict[str, object]]:
        path = self.root / "events.jsonl"
        if not path.exists():
            return []
        return [cast(dict[str, object], json.loads(line)) for line in path.read_text().splitlines()]

    def launch(self) -> subprocess.Popen[str]:
        """运行容器管理入口，stdout 合并 stderr，失败时也能保留完整诊断信号。"""
        process = subprocess.Popen([sys.executable, str(self.root / "runner.py")], env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self.close_process, process)
        return process

    def close_process(self, process: subprocess.Popen[str]) -> None:
        """只回收测试创建的进程，给主进程的 finally 留出清理子进程的时间。"""
        if process.poll() is None:
            process.terminate()
        try:
            _ = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            _ = process.communicate(timeout=3)
            self.fail("容器主进程未及时清理测试子进程")

    def wait_for_web(self, process: subprocess.Popen[str]) -> None:
        """等待前端及其子进程创建后再发送退出信号，避免启动时序导致虚假通过。"""
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            events = self.events()
            if any(event["name"] == "web" for event in events) and len(events) >= 4:
                return
            if process.poll() is not None:
                self.fail(process.communicate()[0])
            time.sleep(0.01)
        self.fail("前端替身未启动")

    def assert_stopped(self) -> None:
        """确认所有已记录的业务/worker PID 已停止，Linux 僵尸只视为等待系统回收。"""
        for event in self.events():
            pid = cast(int, event["pid"])
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            status = Path(f"/proc/{pid}/stat")
            if status.exists() and status.read_text().split(") ", 1)[1].startswith("Z "):
                continue
            self.fail(f"测试进程 {pid} 未停止")

    def test_api_and_web_start_in_order_and_are_cleaned_on_signals(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum):
                (self.root / "events.jsonl").unlink(missing_ok=True)
                process = self.launch()
                self.wait_for_web(process)
                events = [event for event in self.events() if event["name"] in ("api", "web")]
                self.assertEqual([event["name"] for event in events], ["api", "web"])
                self.assertEqual(events[0]["cwd"], str(self.root / "workspace"))
                self.assertEqual(events[1]["cwd"], str(self.root / "frontend"))
                self.assertIn("0.0.0.0", cast(list[str], events[0]["args"]))
                self.assertIn("0.0.0.0", cast(list[str], events[1]["args"]))
                self.assertEqual(events[1]["url"], "http://127.0.0.1:8000")
                process.send_signal(signum)
                output = process.communicate(timeout=10)[0]
                self.assertEqual(process.returncode, 128 + signum, output)
                self.assert_stopped()

    def test_startup_failure_and_child_exit_stop_owned_processes(self) -> None:
        for failure in ("api", "web", "timeout"):
            with self.subTest(failure=failure):
                (self.root / "events.jsonl").unlink(missing_ok=True)
                self.env["FAKE_EXIT"] = failure
                self.env["FAKE_HANG"] = "1" if failure == "timeout" else "0"
                process = self.launch()
                output = process.communicate(timeout=10)[0]
                self.assertEqual(process.returncode, 1, output)
                if failure != "web":
                    self.assertFalse(any(event["name"] == "web" for event in self.events()))
                self.assert_stopped()

    def test_idle_waits_without_starting_api_or_web_and_accepts_stop(self) -> None:
        """最多等 5 秒收到待命日志再停止，避免慢启动时尚未安装信号处理器就被误判为失败。"""
        self.env["OMT_CONTAINER_MODE"] = "idle"
        process = self.launch()
        stream = process.stdout
        assert stream is not None
        readable, _, _ = select.select([stream], [], [], 5)
        self.assertTrue(readable, "容器未及时输出待命信号")
        ready = cast(str, stream.readline())
        self.assertIn("测试容器待命", ready)
        self.assertIsNone(process.poll())
        self.assertEqual(self.events(), [])
        process.terminate()
        output = process.communicate(timeout=3)[0]
        self.assertEqual(process.returncode, 143, ready + output)

    def test_health_uses_both_api_and_frontend_without_model_calls(self) -> None:
        with patch.dict(os.environ, OMT_CONTAINER_MODE="web"), patch.object(
            container, "urlopen", side_effect=[io.BytesIO(b'{"status":"ok"}'), io.BytesIO(b'{"status":"ok"}')],
        ) as request:
            self.assertEqual(container.health(), 0)
            self.assertEqual([call.args[0] for call in request.call_args_list], [
                "http://127.0.0.1:8000/health", "http://127.0.0.1:3000/api/omt/health"])
        with patch.dict(os.environ, OMT_CONTAINER_MODE="web"), patch.object(
            container, "urlopen", return_value=io.BytesIO(b'{"status":"failed"}'),
        ):
            self.assertEqual(container.health(), 1)
        with patch.dict(os.environ, OMT_CONTAINER_MODE="idle"), patch.object(container, "urlopen") as request:
            self.assertEqual(container.health(), 0)
            request.assert_not_called()
        with patch.dict(os.environ, OMT_CONTAINER_MODE="typo"):
            with self.assertRaises(ValueError):
                _ = container.container_mode()


if __name__ == "__main__":
    _ = unittest.main()
