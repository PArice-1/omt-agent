"""通过三个公开脚本验证单容器构建、配置、Web 和评测；不接触真实服务。"""

from __future__ import annotations

from functools import cached_property
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from typing import cast, override
import unittest

from scripts.evals import runner


SOURCE = Path(__file__).resolve().parents[1]

# 替代 Docker 边界：在临时 HOME 执行真实的容器内配置代码，所有模块、数据和网络响应均为测试创建。
FAKE_DOCKER = r'''
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
project = args[args.index("-p") + 1]
command = args[args.index("-p") + 2:]
root = Path(os.environ["FAKE_ROOT"])
with (root / "events.jsonl").open("a") as stream:
    stream.write(json.dumps({"project": project, "command": command, "args": args}) + "\n")
assert len([arg for arg in args if arg == "-f"]) == 1
if command[0] == "config":
    sys.exit(0)
if command[0] == "build":
    assert command == ["build", "omt"]
    sys.exit(0)
workspace = root / "api-workspace"
workspace.mkdir(exist_ok=True)
if command[0] == "up":
    assert command[-1] == "omt"
    if os.environ.get("FAKE_UP_FAIL") == "1":
        sys.exit(8)
    path = root / "engine.json"
    previous = json.loads(path.read_text()) if path.exists() else {}
    mode = os.environ["OMT_CONTAINER_MODE"]
    capacity = os.environ["OMT_EVALS_MAX_CONCURRENCY"]
    changed = (previous.get("mode") != mode or previous.get("capacity") != capacity
               or "--force-recreate" in command)
    state = {"mode": mode, "capacity": capacity, "services": ["omt"],
             "generation": previous.get("generation", 0) + int(changed),
             "environment": {"OMT_API_MAX_CONCURRENT_RUNS": capacity}}
    path.write_text(json.dumps(state))
    if mode == "web":
        (workspace / "artifact.txt").write_text("api-generated")
    sys.exit(0)
assert command[0] == "exec", command
command = command[1:]
if command[0] == "-T":
    command = command[1:]
assert command[:2] == ["--workdir", "/sandbox/workspace"], command
service, *process = command[2:]
assert service == "omt", service
env = os.environ.copy()
env["HOME"] = str(root / "home")
env["PYTHONPATH"] = str(root / "modules")
env["LANGSMITH_API_KEY"] = "" if env.get("FAKE_MISSING_KEY") else "fake-test-key"
if process[0] == "/app/backend/.venv/bin/omt":
    assert process == ["/app/backend/.venv/bin/omt", "--plain"]
    if env.get("FAKE_SKIP_LOGIN"):
        sys.exit(0)
    path = root / "home/.omt/agent/settings.json"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"defaultProvider": "demo", "defaultModel": "demo-model"}))
        path.chmod(0o600)
    sys.exit(0)
assert process[0] in ("/app/backend/.venv/bin/python", "/app/evals/.venv/bin/python"), process
if len(process) > 2 and "/api/omt/runtime" in process[2]:
    settings = json.loads((root / "home/.omt/agent/settings.json").read_text())
    print(json.dumps({"configured": True, "ready": env.get("FAKE_NOT_READY") != "1",
                      "thinking": {"provider": settings["defaultProvider"], "model": settings["defaultModel"],
                                   "level": settings["defaultThinkingLevel"],
                                   "reasoning_effort": settings["defaultThinkingLevel"]}}))
    sys.exit(0)
translated = process[1:]
if process[0] == "/app/evals/.venv/bin/python":
    # evals 是未安装项目，真实 python -c 不会自动搜索项目目录；不能由替身 PYTHONPATH 掩盖。
    env.pop("PYTHONPATH", None)
    if translated[0] == "-c":
        translated[1] = translated[1].replace("/app/evals", str(root / "container-evals"))
if translated[0].startswith("/app/evals/"):
    translated[0] = str(root / "container-evals" / Path(translated[0]).name)
if "--report" in translated:
    index = translated.index("--report") + 1
    translated[index] = translated[index].replace("/app/evals/output", env["OMT_EVALS_OUTPUT_DIR"])
sys.exit(subprocess.run([sys.executable, *translated], env=env, cwd=workspace).returncode)
'''

FAKE_SETTINGS = '''
import json
from pathlib import Path
from types import SimpleNamespace

def load_settings():
    document = json.loads((Path.home() / ".omt/agent/settings.json").read_text())
    return SimpleNamespace(**({"defaultThinkingLevel": None} | document))

def load_model_store():
    return {"demo": SimpleNamespace(models=[SimpleNamespace(
        id="demo-model", available_thinking_levels=("none", "low", "high"))])}
'''

FAKE_CONFIGURATION = '''
from pathlib import Path
from types import SimpleNamespace

def check_model_configuration():
    return SimpleNamespace(ready=(Path.home() / ".omt/agent/settings.json").exists())
'''

FAKE_TASKS = '''
import json, os, re
from pathlib import Path
TASKS_DIR = Path(os.environ["FAKE_ROOT"]) / "tasks"

def dataset_name(name):
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        raise ValueError("无效 suite")
    return "omt-" + name

def load_tasks(*, suite):
    dataset_name(suite)
    values = json.loads((TASKS_DIR / suite / "task.json").read_text())
    if not values:
        raise ValueError("没有题目")
    return {suite: values}

def load_suite_config(suite):
    return {}
'''

FAKE_REGISTER = '''
import json, os, sys
from pathlib import Path
suite = sys.argv[sys.argv.index("--suite") + 1]
if suite == os.environ.get("FAKE_REGISTER_FAIL"):
    raise SystemExit(3)
with (Path(os.environ["FAKE_ROOT"]) / "remote.jsonl").open("a") as stream:
    stream.write(json.dumps({"suite": suite}) + "\\n")
'''

FAKE_RUN = '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
suite = args[args.index("--suite") + 1]
settings = json.loads((Path.home() / ".omt/agent/settings.json").read_text())
report = {"suite": suite, "thinking": settings["defaultThinkingLevel"],
          "trials": args[args.index("--trials") + 1],
          "max_concurrency": args[args.index("--max-concurrency") + 1],
          "timeout": args[args.index("--timeout") + 1],
          "upload": "--no-upload" not in args and "--local" not in args,
          "local": "--local" in args,
          "judge": args[args.index("--judge") + 1] if "--judge" in args else "none",
          "judge_timeout": args[args.index("--judge-timeout") + 1] if "--judge-timeout" in args else None,
          "artifact": Path("artifact.txt").read_text(), "cwd": str(Path.cwd())}
assert "--live" in args
path = Path(args[args.index("--report") + 1])
path.parent.mkdir(parents=True, exist_ok=True)
with path.open("x") as stream:
    json.dump(report, stream)
raise SystemExit(1 if suite == os.environ.get("FAKE_RUN_FAIL") else 0)
'''


class EvalsScriptTests(unittest.TestCase):
    """验证唯一 omt 容器、持久化选择、同工作目录文件可见性以及失败时的可观察边界。"""

    @cached_property
    def base(self) -> Path:
        temporary = tempfile.TemporaryDirectory(prefix="omt-test-scripts-")
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    @property
    def root(self) -> Path:
        return self.base / "repo with spaces"

    @property
    def workspace(self) -> Path:
        return self.base / "outside workspace"

    @property
    def settings(self) -> Path:
        return self.base / "home/.omt/agent/settings.json"

    @property
    def auth(self) -> Path:
        return self.settings.with_name("auth.json")

    @cached_property
    def env(self) -> dict[str, str]:
        values = {key: value for key, value in os.environ.items()
                  if not key.startswith(("OMT_", "COMPOSE_", "FAKE_", "LANGSMITH_"))}
        values.update(PATH=str(self.base / "bin") + os.pathsep + os.environ["PATH"],
                      FAKE_ROOT=str(self.base), TERM="dumb")
        return values

    @override
    def setUp(self) -> None:
        """隔离脚本副本、模型配置、题目和报告，并以假 Docker 代替所有真实交互。"""
        self.workspace.mkdir()
        _ = shutil.copytree(SOURCE / "scripts", self.root / "scripts")
        (self.root / "evals").mkdir()
        _ = shutil.copyfile(SOURCE / "compose.yaml", self.root / "compose.yaml")
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        _ = docker.write_text(f"#!{sys.executable}\n" + FAKE_DOCKER)
        docker.chmod(0o755)
        self.settings.parent.mkdir(parents=True)
        _ = self.settings.write_text(json.dumps({"defaultProvider": "demo", "defaultModel": "demo-model",
                                                 "defaultThinkingLevel": "none"}))
        self.settings.chmod(0o600)
        _ = self.auth.write_text('{"demo":{"type":"api_key","key":"unchanged-fake-key"}}')
        modules = self.base / "modules"
        (modules / "omt/core").mkdir(parents=True)
        for package in (modules / "omt/__init__.py", modules / "omt/core/__init__.py"):
            package.touch()
        _ = (modules / "omt/core/settings.py").write_text(FAKE_SETTINGS)
        _ = (modules / "omt/core/model_configuration.py").write_text(FAKE_CONFIGURATION)
        folder = self.base / "container-evals"
        folder.mkdir()
        _ = (folder / "tasks.py").write_text(FAKE_TASKS)
        _ = (folder / "eval_env.py").write_text("def load_eval_env():\n    pass\n")
        _ = (folder / "register_datasets.py").write_text(FAKE_REGISTER)
        _ = (folder / "main.py").write_text(FAKE_RUN)
        for suite in ("alpha", "beta"):
            task = self.base / "tasks" / suite / "task.json"
            task.parent.mkdir(parents=True)
            _ = task.write_text('[{"id":"test-task"}]')

    def run_script(self, name: str, *args: str) -> subprocess.CompletedProcess[str]:
        """调用公开入口；替身只在临时目录产生副作用，设置短超时防止测试悬挂。"""
        return subprocess.run(["bash", str(self.root / "scripts" / name), *args], cwd=self.workspace,
                              env=self.env, capture_output=True, text=True, timeout=15)

    def setup_script(
        self, *, project: str = "omt-test", choices: list[tuple[str, str]] | None = None, build: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        """按提示逐次输入，模拟人在交互终端操作，避免多个 Python 阶段预读后续输入。"""
        answers = choices if choices is not None else [("选择思考等级编号/名称", "high"),
                                                       ("选择 suite 编号/名称", "all"),
                                                       ("确认注册", "y")]
        command = ["bash", str(self.root / "scripts/evals/setup.sh"), "--project", project]
        if not build:
            command.append("--no-build")
        process = subprocess.Popen(command, cwd=self.workspace, env=self.env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(self.close_process, process)
        assert process.stdout is not None and process.stdin is not None
        output = bytearray()
        offset = 0
        with selectors.DefaultSelector() as selector:
            _ = selector.register(process.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 15
            while selector.get_map():
                if time.monotonic() > deadline:
                    self.fail("向导未按预期结束：" + output.decode(errors="replace"))
                if not selector.select(timeout=0.1):
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    _ = selector.unregister(process.stdout)
                    break
                output.extend(chunk)
                if answers:
                    prompt, answer = answers[0]
                    index = output.find(prompt.encode(), offset)
                    if index >= 0:
                        _ = answers.pop(0)
                        offset = index + len(prompt.encode())
                        _ = process.stdin.write((answer + "\n").encode())
                        process.stdin.flush()
        return subprocess.CompletedProcess(command, process.wait(timeout=3), output.decode(), "")

    def close_process(self, process: subprocess.Popen[bytes]) -> None:
        """失败时只回收测试创建的向导进程，不向真实容器或用户进程发信号。"""
        if process.poll() is None:
            process.kill()
        _ = process.communicate(timeout=3)

    def state(self, project: str = "omt-test") -> Path:
        return self.root / "evals/.docker-evals" / f"{project}.json"

    def reports(self) -> list[Path]:
        return sorted((self.root / "evals/output").glob("*/*.json"))

    def events(self) -> list[dict[str, object]]:
        path = self.base / "events.jsonl"
        return [runner.json_object(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_help_and_bad_arguments_do_not_start_docker(self) -> None:
        for name in ("evals/setup.sh", "evals/web.sh", "evals/run.sh"):
            result = self.run_script(name, "--help")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--project", result.stdout)
        for name, args in (
            ("evals/setup.sh", ["--project", "../wrong"]),
            ("evals/setup.sh", ["--unknown"]),
            ("evals/run.sh", ["--trials", "0"]),
            ("evals/run.sh", ["--suite", "../wrong"]),
            ("evals/run.sh", ["--local", "--no-upload"]),
            ("evals/run.sh", ["--timeout", "nan"]),
            ("evals/run.sh", ["--timeout", "inf"]),
            ("evals/run.sh", ["--judge", "unknown"]),
            ("evals/run.sh", ["--judge-timeout", "nan"]),
            ("evals/run.sh", ["--judge-timeout", "0"]),
            ("evals/run.sh", ["--max-concurrency", "-1"]),
            ("evals/run.sh", ["--startup-timeout", "0"]),
        ):
            with self.subTest(name=name, args=args):
                self.assertNotEqual(self.run_script(name, *args).returncode, 0)
        self.assertEqual(self.events(), [])
        self.assertFalse((self.root / "evals/output").exists())

    def test_setup_persists_level_selection_and_registers_only_chosen_suites(self) -> None:
        auth_before = self.auth.read_bytes()
        result = self.setup_script(project="isolated", choices=[("选择思考等级编号/名称", "bad"),
                                                                 ("选择思考等级编号/名称", "3"),
                                                                 ("选择 suite 编号/名称", "alpha,alpha"),
                                                                 ("确认注册", "y")])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("选择无效", result.stdout)
        self.assertIn("high", result.stdout)
        self.assertEqual(runner.json_object(self.settings.read_text()), {
            "defaultProvider": "demo", "defaultModel": "demo-model", "defaultThinkingLevel": "high"})
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.auth.read_bytes(), auth_before)
        record = runner.json_object(self.state("isolated").read_text())
        self.assertEqual(record["suites"], ["alpha"])
        self.assertEqual(record["project"], "isolated")
        self.assertNotIn("unchanged-fake-key", self.state("isolated").read_text())
        self.assertEqual(self.state("isolated").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.base / "remote.jsonl").read_text().splitlines(), ['{"suite": "alpha"}'])
        self.assertEqual(runner.json_object((self.base / "engine.json").read_text())["mode"], "idle")
        self.assertEqual(self.reports(), [])
        self.assertFalse(self.state().exists())

    def test_first_setup_creates_model_configuration_before_selecting_thinking(self) -> None:
        self.settings.unlink()
        result = self.setup_script()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(runner.json_object(self.settings.read_text())["defaultThinkingLevel"], "high")
        self.assertEqual(runner.json_object(self.state().read_text())["suites"], ["alpha", "beta"])

    def test_eof_during_thinking_selection_does_not_change_defaults(self) -> None:
        original = self.settings.read_bytes()
        result = subprocess.run([sys.executable, str(self.root / "scripts/evals/runner.py"), "thinking"],
                                cwd=self.workspace, env=self.env, input="", capture_output=True,
                                text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.settings.read_bytes(), original)
        self.assertFalse(self.state().exists())

    def test_setup_preserves_default_on_enter_and_handles_selected_validation(self) -> None:
        result = self.setup_script(choices=[("选择思考等级编号/名称", ""),
                                           ("选择 suite 编号/名称", "out-of-range"),
                                           ("选择 suite 编号/名称", "2"), ("确认注册", "yes")])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(runner.json_object(self.settings.read_text())["defaultThinkingLevel"], "none")
        self.assertEqual(runner.json_object(self.state().read_text())["suites"], ["beta"])

    def test_setup_failure_does_not_publish_success_or_run_evaluations(self) -> None:
        for failure in ("key", "registration", "cancel", "task", "login", "startup"):
            with self.subTest(failure=failure):
                _ = self.env.pop("FAKE_MISSING_KEY", None)
                _ = self.env.pop("FAKE_REGISTER_FAIL", None)
                _ = self.env.pop("FAKE_SKIP_LOGIN", None)
                _ = self.env.pop("FAKE_UP_FAIL", None)
                _ = (self.base / "tasks/beta/task.json").write_text('[{"id":"test-task"}]')
                _ = self.settings.write_text('{"defaultProvider":"demo","defaultModel":"demo-model"}')
                self.state().parent.mkdir(parents=True, exist_ok=True)
                _ = self.state().write_text('{"old":"invalidated"}')
                (self.base / "remote.jsonl").unlink(missing_ok=True)
                choices = None
                if failure == "key":
                    self.env["FAKE_MISSING_KEY"] = "1"
                elif failure == "registration":
                    self.env["FAKE_REGISTER_FAIL"] = "beta"
                elif failure == "cancel":
                    choices = [("选择思考等级编号/名称", "high"), ("选择 suite 编号/名称", "all"),
                               ("确认注册", "n")]
                elif failure == "task":
                    _ = (self.base / "tasks/beta/task.json").write_text("[]")
                elif failure == "login":
                    self.settings.unlink()
                    self.env["FAKE_SKIP_LOGIN"] = "1"
                elif failure == "startup":
                    self.env["FAKE_UP_FAIL"] = "1"
                result = self.setup_script(choices=choices)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(self.state().exists())
                self.assertEqual(self.reports(), [])
                if failure != "registration":
                    self.assertFalse((self.base / "remote.jsonl").exists())

    def test_run_requires_valid_success_record_before_touching_docker(self) -> None:
        result = self.run_script("evals/run.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("evals/setup.sh", result.stderr)
        self.state().parent.mkdir()
        for record in ("{broken", '{"version":1,"project":"other"}',
                       '{"version":1,"project":"omt-test","suites":["../bad"]}'):
            _ = self.state().write_text(record)
            self.assertNotEqual(self.run_script("evals/run.sh").returncode, 0)
        self.assertEqual(self.events(), [])

    def test_local_failure_does_not_submit_later_suites(self) -> None:
        """本地基础设施故障后不再提交后续 suite，避免超时后台仍忙时产生级联 429。"""
        self.assertEqual(self.setup_script().returncode, 0)
        self.env["FAKE_RUN_FAIL"] = "alpha"
        result = self.run_script("evals/run.sh", "--local")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("后续 suite 未提交", result.stdout)
        reports = self.reports()
        self.assertEqual(len(reports), 1)
        self.assertEqual(runner.json_object(reports[0].read_text())["suite"], "alpha")

    def test_first_local_run_needs_neither_registration_record_nor_langsmith_key(self) -> None:
        """模型已经由 Web 配好时，首次本地评测不要求先上传 Dataset 来创建选择记录。"""
        settings = runner.json_object(self.settings.read_text())
        settings["defaultThinkingLevel"] = "high"
        _ = self.settings.write_text(json.dumps(settings))
        self.env["FAKE_MISSING_KEY"] = "1"
        result = self.run_script("evals/run.sh", "--local", "--suite", "beta")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.state().exists())
        self.assertFalse((self.base / "remote.jsonl").exists())
        [path] = self.reports()
        self.assertEqual(runner.json_object(path.read_text())["suite"], "beta")

    def test_local_run_overrides_suite_without_credentials_or_changing_selection(self) -> None:
        """公开脚本本地运行未选中的题集，不检查云端 key、不注册、不改保存记录。"""
        setup = self.setup_script(choices=[("选择思考等级编号/名称", "high"),
                                           ("选择 suite 编号/名称", "alpha"), ("确认注册", "yes")])
        self.assertEqual(setup.returncode, 0, setup.stdout)
        saved = self.state().read_bytes()
        remote = (self.base / "remote.jsonl").read_bytes()
        self.env["FAKE_MISSING_KEY"] = "1"
        result = self.run_script("evals/run.sh", "--local", "--suite", "beta", "--suite", "beta")
        self.assertEqual(result.returncode, 0, result.stderr)
        [path] = self.reports()
        report = runner.json_object(path.read_text())
        self.assertEqual(report["suite"], "beta")
        self.assertTrue(report["local"])
        self.assertFalse(report["upload"])
        self.assertEqual(self.state().read_bytes(), saved)
        self.assertEqual((self.base / "remote.jsonl").read_bytes(), remote)

    def test_run_uses_persisted_selection_config_and_unique_reports(self) -> None:
        setup = self.setup_script()
        self.assertEqual(setup.returncode, 0, setup.stdout)
        for _ in range(2):
            result = self.run_script("evals/run.sh")
            self.assertEqual(result.returncode, 0, result.stderr)
        reports = self.reports()
        self.assertEqual(len(reports), 4)
        self.assertEqual(len({path.parent.name for path in reports}), 2)
        for path in reports:
            report = runner.json_object(path.read_text())
            self.assertEqual(report["thinking"], "high")
            self.assertEqual(report["artifact"], "api-generated")
            self.assertEqual(report["cwd"], str(self.base / "api-workspace"))
            self.assertEqual(report["suite"], path.stem)
            self.assertEqual(report["trials"], "1")
            self.assertIs(report["upload"], True)
            self.assertEqual(report["judge"], "none")
            self.assertIsNone(report["judge_timeout"])
        engine = runner.json_object((self.base / "engine.json").read_text())
        self.assertEqual(engine["mode"], "web")
        self.assertEqual(engine["services"], ["omt"])
        self.assertEqual(engine["environment"], {"OMT_API_MAX_CONCURRENT_RUNS": "1"})

    def test_run_options_custom_paths_and_failure_status(self) -> None:
        output = self.base / "reports with spaces"
        env_file = self.base / "credentials with spaces.env"
        self.env.update(OMT_EVALS_OUTPUT_DIR=str(output), OMT_EVALS_ENV_FILE=str(env_file))
        setup = self.setup_script(project="custom")
        self.assertEqual(setup.returncode, 0, setup.stdout)
        _ = self.env.pop("OMT_EVALS_OUTPUT_DIR")
        _ = self.env.pop("OMT_EVALS_ENV_FILE")
        self.env["FAKE_RUN_FAIL"] = "alpha"
        result = self.run_script("evals/run.sh", "--project", "custom", "--trials", "3",
                                 "--max-concurrency", "2", "--timeout", "12.5", "--no-upload",
                                 "--judge", "omt", "--judge-timeout", "30")
        self.assertEqual(result.returncode, 1, result.stderr)
        reports = sorted(output.glob("*/*.json"))
        self.assertEqual([path.stem for path in reports], ["alpha", "beta"])
        for path in reports:
            report = runner.json_object(path.read_text())
            self.assertIs(report["upload"], False)
            self.assertEqual(report["trials"], "3")
            self.assertEqual(report["max_concurrency"], "2")
            self.assertEqual(report["timeout"], "12.5")
            self.assertEqual(report["judge"], "omt")
            self.assertEqual(report["judge_timeout"], "30.0")
        engine = runner.json_object((self.base / "engine.json").read_text())
        self.assertEqual(engine["environment"], {"OMT_API_MAX_CONCURRENT_RUNS": "2"})

    def test_runtime_not_ready_prevents_model_calls_despite_healthy_container(self) -> None:
        setup = self.setup_script()
        self.assertEqual(setup.returncode, 0, setup.stdout)
        self.env["FAKE_NOT_READY"] = "1"
        result = self.run_script("evals/run.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("运行环境未就绪", result.stderr)
        self.assertEqual(self.reports(), [])
        for event in self.events():
            command = cast(list[str], event["command"])
            self.assertNotIn("/app/evals/main.py", command)

    def test_web_can_start_without_model_setup_or_langsmith_registration(self) -> None:
        self.settings.unlink()
        result = self.run_script("evals/web.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("http://127.0.0.1:3000", result.stdout)
        self.assertIn("http://127.0.0.1:8000", result.stdout)
        self.assertFalse(self.state().exists())
        self.assertFalse((self.base / "remote.jsonl").exists())
        self.assertEqual(runner.json_object((self.base / "engine.json").read_text())["mode"], "web")
        self.assertFalse(any(event["command"] == ["build", "omt"] for event in self.events()))

    def test_setup_builds_one_image_and_run_reuses_the_web_container(self) -> None:
        setup = self.setup_script()
        self.assertEqual(setup.returncode, 0, setup.stdout)
        builds = [event for event in self.events() if event["command"] == ["build", "omt"]]
        self.assertEqual(len(builds), 1)
        web = self.run_script("evals/web.sh")
        self.assertEqual(web.returncode, 0, web.stderr)
        before = runner.json_object((self.base / "engine.json").read_text())["generation"]
        run = self.run_script("evals/run.sh")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(runner.json_object((self.base / "engine.json").read_text())["generation"], before)
        self.assertEqual(len([event for event in self.events() if event["command"] == ["build", "omt"]]), 1)

    def test_setup_can_skip_build_and_run_rejects_changed_image_identity(self) -> None:
        setup = self.setup_script(build=False)
        self.assertEqual(setup.returncode, 0, setup.stdout)
        self.assertFalse(any(event["command"] == ["build", "omt"] for event in self.events()))
        (self.base / "events.jsonl").unlink()
        self.env["OMT_EVALS_UID"] = str(os.getuid() + 1)
        result = self.run_script("evals/run.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("UID/GID", result.stderr)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.reports(), [])

    def test_web_rejects_invalid_or_equal_host_ports_before_starting_docker(self) -> None:
        for port in ("0", "65536", "abc", "03000"):
            with self.subTest(port=port):
                self.env["OMT_API_PORT"] = port
                result = self.run_script("evals/web.sh")
                self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.events(), [])

    def test_evals_inline_commands_resolve_local_modules_without_changing_workspace(self) -> None:
        """真实执行凭据检查、题集发现和校验；不靠 PYTHONPATH 或切换 cwd 才能导入项目模块。"""
        python = runner.DockerEvals("omt-test")
        python.env.update(self.env)
        _ = python.env.pop("PYTHONPATH", None)
        self.assertEqual(python.python("evals", runner.CHECK_LANGSMITH), "")
        self.assertEqual(json.loads(python.python("evals", runner.LIST_SUITES)), ["alpha", "beta"])
        self.assertEqual(python.python("evals", runner.VALIDATE_SUITES, "alpha", "beta"), "")
        cwd = python.python("evals", "from pathlib import Path; print(Path.cwd())").strip()
        self.assertEqual(cwd, str(self.base / "api-workspace"))
        self.assertFalse((self.base / "remote.jsonl").exists())
        self.assertEqual(self.reports(), [])

    def test_container_python_snippets_are_valid_python(self) -> None:
        for name, code in (("model", runner.MODEL_INFO), ("thinking", runner.SET_THINKING),
                           ("list", runner.LIST_SUITES), ("validate", runner.VALIDATE_SUITES),
                           ("credentials", runner.CHECK_LANGSMITH), ("runtime", runner.RUNTIME_INFO)):
            with self.subTest(name=name):
                _ = compile(code, name, "exec")


if __name__ == "__main__":
    _ = unittest.main()
