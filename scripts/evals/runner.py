"""单容器测试工作台的构建配置、Web 启动与评测编排；宿主机只需标准库和 Docker。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import TypedDict, cast
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[2]
STATE_DIR = ROOT / "evals/.docker-evals"

# 在后端容器中使用公开配置入口，只读取本地能力，不发起模型请求或输出凭据。
MODEL_CONTEXT = '''
import json
import sys
from omt.core.model_configuration import check_model_configuration
from omt.core.settings import load_settings, load_model_store
status = check_model_configuration()
if not status.ready:
    raise SystemExit("模型配置未完成，请重新运行初始化脚本并完成 /login。")
settings = load_settings()
definition = next(item for item in load_model_store()[settings.defaultProvider].models
                  if item.id == settings.defaultModel)
levels = definition.available_thinking_levels
'''
MODEL_INFO = MODEL_CONTEXT + '''
print(json.dumps({"provider": settings.defaultProvider, "model": settings.defaultModel,
                  "levels": levels, "level": settings.defaultThinkingLevel or "none"}))
'''
SET_THINKING = MODEL_CONTEXT + r'''
import os
from pathlib import Path
import stat
import tempfile
level = sys.argv[1]
if level not in levels:
    raise SystemExit("模型不支持所选思考等级，未修改配置。")
path = Path.home() / ".omt/agent/settings.json"
document = json.loads(path.read_text(encoding="utf-8"))
document["defaultThinkingLevel"] = level
fd, temporary = tempfile.mkstemp(prefix=".settings-", dir=path.parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), stat.S_IMODE(path.stat().st_mode))
        stream.write(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    os.replace(temporary, path)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
print("已保存 defaultThinkingLevel = " + level)
'''
LIST_SUITES = '''
import json
from tasks import TASKS_DIR, dataset_name
names = sorted(path.name for path in TASKS_DIR.iterdir()
               if path.is_dir() and not path.name.startswith("."))
for name in names:
    dataset_name(name)
print(json.dumps(names))
'''
VALIDATE_SUITES = '''
import sys
from tasks import load_tasks, load_suite_config
for name in sys.argv[1:]:
    load_tasks(suite=name)
    load_suite_config(name)
'''
CHECK_LANGSMITH = '''
import os
from eval_env import load_eval_env
load_eval_env()
if not os.environ.get("LANGSMITH_API_KEY", "").strip():
    raise SystemExit("缺少 LANGSMITH_API_KEY，请先在宿主机 evals/.env 中配置，再重新初始化。")
'''
RUNTIME_INFO = '''
import json
from urllib.request import urlopen
with urlopen("http://127.0.0.1:8000/api/omt/runtime", timeout=5) as response:
    print(json.dumps(json.load(response)))
'''


class SavedSelection(TypedDict):
    """初始化成功后保存的非凭据状态；路径为宿主机绝对路径，按 Compose 项目隔离。"""

    version: int
    project: str
    suites: list[str]
    env_file: str
    output_dir: str
    uid: str
    gid: str
    web_port: str
    api_port: str


class Arguments(argparse.Namespace):
    """脚本参数；次数和并发为正整数，HTTP 超时单位为秒，默认顺序各运行一次。"""

    project: str = "omt-test"
    build: bool = False
    trials: int = 1
    max_concurrency: int = 1
    timeout: float = 60.0
    startup_timeout: int = 90
    no_upload: bool = False
    local: bool = False
    suite: list[str] | None = None
    judge: str = "none"
    judge_timeout: float = 60.0


def project_name(value: str) -> str:
    """限定合法的 Compose 项目名，也保证状态文件名不含路径成分。"""
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value) is None:
        raise argparse.ArgumentTypeError("项目名须以小写字母或数字开头，仅包含小写字母、数字、_、-")
    return value


def suite_name(value: str) -> str:
    """限定 suite 目录名，参数阶段拒绝路径穿越，不启动 Docker。"""
    if re.fullmatch(r"[a-z][a-z0-9_-]*", value) is None:
        raise argparse.ArgumentTypeError("suite 须以小写字母开头，仅包含小写字母、数字、_、-")
    return value


def positive_int(value: str) -> int:
    """校验次数、并发和启动等待秒数；拒绝零或负数，避免启动后才发现参数无效。"""
    try:
        result = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("必须为正整数") from None
    if result <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return result


def positive_seconds(value: str) -> float:
    """校验单次 HTTP 操作超时（秒），拒绝非有限值和非正数。"""
    try:
        result = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("超时必须为有限正数（秒）") from None
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("超时必须为有限正数（秒）")
    return result


def parse_args(action: str, argv: Sequence[str]) -> Arguments:
    """三个入口共用项目和构建选项；初始化默认构建，Web/评测默认复用镜像。"""
    entry = action if action in ("web", "run") else "setup"
    parser = argparse.ArgumentParser(
        prog=f"scripts/evals/{entry}.sh",
        description={
            "setup": "构建唯一镜像，交互配置模型、默认思考等级及 LangSmith suite。",
            "web": "启动同一测试容器中的 API 和完整前端，供浏览器/宿主机外部测试。",
            "run": "执行初始化选中的 suite；会调用真实模型、执行工具并可能计费。",
        }[entry],
    )
    _ = parser.add_argument("--project", "-p", type=project_name, default="omt-test", help="Compose 项目名，默认 omt-test")
    build = parser.add_mutually_exclusive_group()
    _ = build.add_argument("--build", dest="build", action="store_true", help="构建唯一测试镜像（初始化默认构建）")
    _ = build.add_argument("--no-build", dest="build", action="store_false", help="复用已有镜像，跳过构建")
    # Namespace 的类属性也会被 argparse 视为已有值，须在实例上设置不同入口的默认构建策略。
    namespace = Arguments()
    namespace.build = entry == "setup"
    _ = parser.add_argument("--startup-timeout", type=positive_int, default=90, help="等待容器健康的秒数，默认 90")
    if entry in ("web", "run"):
        _ = parser.add_argument("--max-concurrency", type=positive_int, default=1, help="API 容量/评测并发，默认 1")
    if entry == "run":
        _ = parser.add_argument("--trials", type=positive_int, default=1, help="每条题目重复次数，默认 1")
        _ = parser.add_argument("--timeout", type=positive_seconds, default=60.0, help="单次 HTTP 阻塞操作超时（秒），默认 60")
        source = parser.add_mutually_exclusive_group()
        _ = source.add_argument("--no-upload", action="store_true", help="仍读取云端 Dataset，但不上传本次 Experiment")
        _ = source.add_argument("--local", action="store_true", help="直接运行本地任务，不注册/访问 LangSmith Dataset")
        _ = parser.add_argument("--suite", action="append", type=suite_name, help="覆盖保存的 suite，可重复指定；不修改初始化记录")
        _ = parser.add_argument("--judge", choices=("none", "omt"), help="显式启用 OMT 新会话评委，默认 none；额外调用模型")
        _ = parser.add_argument("--judge-timeout", type=positive_seconds, default=60.0, help="评委 HTTP 操作超时（秒），默认 60")
    return parser.parse_args(argv, namespace=namespace)


def json_object(raw: str) -> dict[str, object]:
    """解析对象形式的 JSON 边界数据，不把意外响应或配置原文带入错误信息。"""
    value = cast(object, json.loads(raw))
    if not isinstance(value, dict):
        raise ValueError("预期 JSON 对象，请检查初始化状态或容器响应")
    return cast(dict[str, object], value)


def string_list(value: object) -> list[str]:
    """检查菜单和状态中的非空字符串列表，不允许空列表或重复项。"""
    if not isinstance(value, list):
        raise ValueError("预期非空名称列表")
    items = cast(list[object], value)
    if not items or any(not isinstance(item, str) or not item for item in items):
        raise ValueError("没有可选项，或名称列表无效")
    names = cast(list[str], items)
    if len(names) != len(set(names)):
        raise ValueError("名称列表不能重复")
    return names


def write_selection(path: Path, selection: SavedSelection) -> None:
    """所有注册成功后原子保存非凭据状态；文件权限为 0600，不保存 Key 或 shell 命令。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".selection-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            _ = stream.write(json.dumps(selection, ensure_ascii=False, indent=2) + "\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_selection(project: str) -> SavedSelection:
    """恢复同项目的成功初始化记录；损坏或缺失时拒绝启动和评测，不执行配置文本。"""
    path = STATE_DIR / f"{project}.json"
    if not path.is_file():
        raise ValueError(f"尚未完成初始化，请先运行 scripts/evals/setup.sh --project {project}")
    record = json_object(path.read_text(encoding="utf-8"))
    if record.get("version") != 2 or record.get("project") != project:
        raise ValueError("初始化记录版本或项目名不匹配，请重新初始化")
    suites = string_list(record.get("suites"))
    if any(re.fullmatch(r"[a-z][a-z0-9_-]*", name) is None for name in suites):
        raise ValueError("初始化记录中的 suite 名无效，请重新初始化")
    for field in ("env_file", "output_dir"):
        value = record.get(field)
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError("初始化记录中的路径无效，请重新初始化")
    for field in ("uid", "gid", "web_port", "api_port"):
        value = record.get(field)
        if not isinstance(value, str) or not value.isascii() or not value.isdigit():
            raise ValueError("初始化记录中的身份或端口无效，请重新初始化")
    return {"version": 2, "project": project, "suites": suites,
            "env_file": cast(str, record["env_file"]), "output_dir": cast(str, record["output_dir"]),
            "uid": cast(str, record["uid"]), "gid": cast(str, record["gid"]),
            "web_port": cast(str, record["web_port"]), "api_port": cast(str, record["api_port"])}


class DockerEvals:
    """管理唯一的 omt 测试容器；backend/evals 各用自己的解释器，共用真实工作目录。"""

    def __init__(self, project: str, selection: SavedSelection | None = None) -> None:
        """初始化环境路径和镜像用户；复用成功记录的身份与路径，允许显式调整宿主机端口。"""
        self.project: str = project
        self.env: dict[str, str] = os.environ.copy()
        defaults = {
            "OMT_EVALS_UID": selection["uid"] if selection else str(os.getuid()),
            "OMT_EVALS_GID": selection["gid"] if selection else str(os.getgid()),
            "OMT_WEB_PORT": selection["web_port"] if selection else "3000",
            "OMT_API_PORT": selection["api_port"] if selection else "8000",
        }
        for variable, default in defaults.items():
            value = self.env.setdefault(variable, default)
            if not value.isascii() or not value.isdigit():
                raise ValueError(f"{variable} 必须为非负整数")
            if variable.endswith("_PORT") and not 1 <= int(value) <= 65535:
                raise ValueError(f"{variable} 必须为 1 到 65535")
            self.env[variable] = str(int(value))
        if selection is not None and (self.env["OMT_EVALS_UID"] != selection["uid"]
                                      or self.env["OMT_EVALS_GID"] != selection["gid"]):
            raise ValueError("UID/GID 与初始化记录不一致；请保留原身份，或使用新项目重新初始化")
        if self.env["OMT_WEB_PORT"] == self.env["OMT_API_PORT"]:
            raise ValueError("Web 和 API 的宿主机端口不能相同")
        paths = ({"OMT_EVALS_ENV_FILE": selection["env_file"], "OMT_EVALS_OUTPUT_DIR": selection["output_dir"]}
                 if selection else {
                     "OMT_EVALS_ENV_FILE": self.env.get("OMT_EVALS_ENV_FILE", str(ROOT / "evals/.env")),
                     "OMT_EVALS_OUTPUT_DIR": self.env.get("OMT_EVALS_OUTPUT_DIR", str(ROOT / "evals/output")),
                 })
        for variable, value in paths.items():
            self.env[variable] = str(Path(value).expanduser().resolve())
        self.state_path: Path = STATE_DIR / f"{project}.json"

    def compose(self, *args: str, capture: bool = False, check: bool = True) -> subprocess.CompletedProcess[str]:
        """只通过根 compose.yaml 操作 omt 服务；不生成额外覆盖文件，不读取根 .env。"""
        command = ["docker", "compose", "--env-file", os.devnull, "--project-directory", str(ROOT),
                   "-f", str(ROOT / "compose.yaml"), "-p", self.project, *args]
        return subprocess.run(command, cwd=ROOT, env=self.env, text=True, check=check,
                              stdout=subprocess.PIPE if capture else None)

    def python(self, environment: str, code: str, *args: str) -> str:
        """选择独立解释器并保持共享 cwd；evals 未安装为包，内联命令须显式加入其源码目录。"""
        if environment not in ("backend", "evals"):
            raise ValueError("未知 Python 环境")
        if environment == "evals":
            # python -c 不会像直接执行 main.py 那样自动加入脚本目录，不能通过改变 cwd 修复。
            code = "import sys\nsys.path.insert(0, '/app/evals')\n" + code
        return self.compose("exec", "-T", "--workdir", "/sandbox/workspace", "omt",
                            f"/app/{environment}/.venv/bin/python", "-c", code, *args, capture=True).stdout

    def start(self, *, mode: str, build: bool, timeout: int, force: bool = False, concurrency: int = 1) -> None:
        """启动单容器并等待模式对应的健康检查；配置模式强制重建，其余复用同配置的 Web 进程。"""
        Path(self.env["OMT_EVALS_OUTPUT_DIR"]).mkdir(parents=True, exist_ok=True)
        self.env["OMT_CONTAINER_MODE"] = mode
        self.env["OMT_EVALS_MAX_CONCURRENCY"] = str(concurrency)
        _ = self.compose("config", "--quiet")
        if build:
            _ = self.compose("build", "omt")
        options = ["--force-recreate"] if force else []
        _ = self.compose("up", "-d", "--wait", "--wait-timeout", str(timeout), *options, "omt")

    def prepare(self, args: Arguments) -> None:
        """先使旧记录失效，默认构建唯一镜像并重建待命容器；保留所有数据卷和报告。"""
        self.state_path.unlink(missing_ok=True)
        self.start(mode="idle", build=args.build, timeout=args.startup_timeout, force=True)

    def model_info(self) -> dict[str, object]:
        """读取当前默认模型及本地能力，不输出或保存认证内容。"""
        return json_object(self.python("backend", MODEL_INFO))

    def choose_thinking(self) -> None:
        """展示实际可选等级，默认保留有效的当前等级；显式选择后持久化到命名卷。"""
        info = self.model_info()
        levels = string_list(info.get("levels"))
        print(f"当前模型：{info['provider']} / {info['model']}", flush=True)
        current = info.get("level")
        default = current if isinstance(current, str) and current in levels else "none"
        chosen = choose_names(levels, multiple=False, default=default)[0]
        print(self.python("backend", SET_THINKING, chosen), end="", flush=True)

    def register(self) -> None:
        """校验选中的 suite，确认后注册；全部成功才保存不含凭据的配置与运行选择。"""
        _ = self.python("evals", CHECK_LANGSMITH)
        names = string_list(cast(object, json.loads(self.python("evals", LIST_SUITES))))
        selected = choose_names(names, multiple=True)
        _ = self.python("evals", VALIDATE_SUITES, *selected)
        print("将向 LangSmith 上传所选题目的指令、参考答案和评分名单；不会运行模型。", flush=True)
        if input("确认注册 " + ", ".join(selected) + "？[y/N] ").strip().lower() not in ("y", "yes"):
            raise ValueError("已取消注册，未保存成功初始化记录")
        for suite in selected:
            _ = self.compose("exec", "-T", "--workdir", "/sandbox/workspace", "omt",
                             "/app/evals/.venv/bin/python", "/app/evals/register_datasets.py", "--suite", suite)
        selection: SavedSelection = {
            "version": 2, "project": self.project, "suites": selected,
            "env_file": self.env["OMT_EVALS_ENV_FILE"], "output_dir": self.env["OMT_EVALS_OUTPUT_DIR"],
            "uid": self.env["OMT_EVALS_UID"], "gid": self.env["OMT_EVALS_GID"],
            "web_port": self.env["OMT_WEB_PORT"], "api_port": self.env["OMT_API_PORT"],
        }
        write_selection(self.state_path, selection)
        print(f"初始化记录已保存：{self.state_path}", flush=True)

    def web(self, args: Arguments) -> None:
        """启动 API 和完整 Next.js 前端；无模型或未注册 suite 也可打开页面进行人工测试。"""
        self.start(mode="web", build=args.build, timeout=args.startup_timeout, concurrency=args.max_concurrency)
        print(f"Web：http://127.0.0.1:{self.env['OMT_WEB_PORT']}\n"
              + f"API：http://127.0.0.1:{self.env['OMT_API_PORT']}\n"
              + f"日志：docker compose -p {self.project} logs -f omt", flush=True)

    def run(self, args: Arguments, selection: SavedSelection | None) -> int:
        """复用/启动同一 Web 容器，在 API 的实际 cwd 中执行评测；不重置任务产物。

        所有题目默认串行；并发同时调整 API 容量，改变容量可能重建容器，应先结束人工操作。
        报告使用挂载目录中的绝对路径，避免把文件误写到 Agent 工作目录。
        """
        self.web(args)
        runtime = json_object(self.python("backend", RUNTIME_INFO))
        if runtime.get("configured") is not True or runtime.get("ready") is not True:
            raise ValueError("API 已启动但模型运行环境未就绪；请查看 omt 日志并重新配置，未执行评测")
        print("API 运行环境已就绪。", flush=True)
        thinking = runtime.get("thinking")
        if isinstance(thinking, dict):
            print("当前模型和思考状态：" + json.dumps(thinking, ensure_ascii=False), flush=True)
        suites = list(dict.fromkeys(args.suite or (selection["suites"] if selection else [])))
        if not args.local:
            _ = self.python("evals", CHECK_LANGSMITH)
        _ = self.python("evals", VALIDATE_SUITES, *suites)
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
        reports = Path(self.env["OMT_EVALS_OUTPUT_DIR"]) / run_id
        reports.mkdir()
        failed = False
        print("开始评测：与 Agent 共用 /sandbox/workspace；会调用模型及工具，可能计费，失败不自动重试。", flush=True)
        for suite in suites:
            command = ["exec", "-T", "--workdir", "/sandbox/workspace", "omt",
                       "/app/evals/.venv/bin/python", "/app/evals/main.py", "--live", "--suite", suite,
                       "--trials", str(args.trials), "--max-concurrency", str(args.max_concurrency),
                       "--timeout", str(args.timeout), "--report", f"/app/evals/output/{run_id}/{suite}.json"]
            if args.local:
                command.append("--local")
            elif args.no_upload:
                command.append("--no-upload")
            if args.judge == "omt":
                command.extend(["--judge", "omt", "--judge-timeout", str(args.judge_timeout)])
            result = self.compose(*command, check=False)
            failed = failed or result.returncode != 0
            if args.local and result.returncode != 0:
                print("本地评测存在运行/评分故障，后续 suite 未提交；请检查报告，不自动重试。", flush=True)
                break
        print(f"本次报告目录：{reports}", flush=True)
        return int(failed)


def choose_names(names: list[str], *, multiple: bool, default: str | None = None) -> list[str]:
    """接受编号或精确名称；多选以空格或逗号分隔，all 表示全部，EOF/中断绝不默认为全选。"""
    for index, name in enumerate(names, start=1):
        print(f"  {index}. {name}" + ("（当前）" if name == default else ""), flush=True)
    prompt = "选择 suite 编号/名称（空格或逗号分隔，all 全选）：" if multiple else f"选择思考等级编号/名称（回车保留 {default}）："
    while True:
        value = input(prompt).strip()
        if not value and default is not None:
            return [default]
        if multiple and value.lower() in ("all", "全部"):
            return names.copy()
        selected: list[str] = []
        tokens = value.replace(",", " ").split()
        for token in tokens:
            if token in names:
                item = token
            elif token.isascii() and token.isdigit() and 1 <= int(token) <= len(names):
                item = names[int(token) - 1]
            else:
                break
            if item not in selected:
                selected.append(item)
        else:
            if selected and (multiple or len(tokens) == 1):
                return selected
        print("选择无效，请使用菜单中的编号或名称。", flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    """三个 Bash 入口共用编排；配置失败不继续，运行失败不删除卷或自动重试。"""
    values = list(sys.argv[1:] if argv is None else argv)
    if not values or values[0] not in ("prepare", "login", "thinking", "register", "web", "run"):
        raise SystemExit("请使用 scripts/evals/ 下的 setup.sh、web.sh 或 run.sh")
    action = values.pop(0)
    args = parse_args(action, values)
    try:
        has_selection = (STATE_DIR / f"{args.project}.json").is_file()
        if action == "run" and args.local and not has_selection and not args.suite:
            raise ValueError("首次本地评测须使用 --suite 指定题集；可先通过 web.sh 配置模型，无需注册 Dataset")
        selection = (read_selection(args.project) if (action == "run" and (not args.local or has_selection)) or
                     (action == "web" and has_selection) else None)
        docker = DockerEvals(args.project, selection)
        if action == "prepare":
            docker.prepare(args)
        elif action == "login":
            _ = docker.compose("exec", "--workdir", "/sandbox/workspace", "omt", "/app/backend/.venv/bin/omt", "--plain")
            _ = docker.model_info()
        elif action == "thinking":
            docker.choose_thinking()
        elif action == "register":
            docker.register()
        elif action == "web":
            docker.web(args)
        elif action == "run":
            return docker.run(args, selection)
    except subprocess.CalledProcessError as exc:
        print(f"Docker 测试步骤失败（退出码 {exc.returncode}），请检查上方日志；未删除数据卷。", file=sys.stderr)
        return 1
    except (OSError, ValueError, EOFError, KeyError, TypeError) as exc:
        print(f"Docker 测试失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已中断；不会重试评测或删除数据卷。", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
