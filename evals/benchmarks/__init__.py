"""固定题目的 fixture 准备、参考解和独立执行验收，供不同入口复用。"""

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import cast

from .catalog import BenchmarkError, ROOT, get_case, resource


@dataclass(frozen=True)
class CheckResult:
    """确定性验收结果；passed=False 仅用于候选不合格，基础设施错误另抛异常。"""

    passed: bool
    reason: str
    details: dict[str, object] = field(default_factory=dict)


def _environment() -> dict[str, str]:
    """测试进程不继承凭据/模型环境，Python PATH 指向 evals 的依赖；不提供安全隔离。"""
    return {"PATH": str(Path(sys.executable).parent) + ":/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}


def _run(command: list[str], workspace: Path, log: Path, *, timeout: float) -> int | None:
    """在独立进程组运行；timeout 是秒数，超时返回 None，任何退出均回收整组后代。

    输出写入本地日志而非内存；清理仅针对本次启动的进程组，不触碰 API 或用户进程。
    """
    with log.open("wb") as stream:
        process = subprocess.Popen(command, cwd=workspace, env=_environment(), stdout=stream,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _ = process.wait()


def fixture_hashes(workspace: Path) -> dict[str, str]:
    """仅给只读输入 logs/data 计算哈希，基线随 Run 返回，不写到候选可误改的配置文件中。"""
    return {str(path.relative_to(workspace)): hashlib.sha256(path.read_bytes()).hexdigest()
            for directory in (workspace / "logs", workspace / "data") if directory.exists()
            for path in sorted(directory.rglob("*")) if path.is_file()}


def prepare_case(key: str, workspace: Path) -> dict[str, str]:
    """只在新的任务目录复制/生成官方输入；不执行参考解，不创建答案文件，返回输入哈希。"""
    case = get_case(key)
    if any(workspace.iterdir()):
        raise BenchmarkError("benchmark 必须使用新的空目录")
    if case.family == "terminal_bench":
        source = resource(f"terminal_bench/{case.source_id}/environment")
        if (source / "data").is_dir():
            _ = shutil.copytree(source / "data", workspace / "data")
        if (source / "log_generator_deterministic.py").is_file():
            with tempfile.TemporaryDirectory(prefix="omt-prepare-") as temporary:
                code = _run([sys.executable, str(source / "log_generator_deterministic.py")], workspace,
                            Path(temporary) / "prepare.log", timeout=30)
                if code != 0:
                    raise BenchmarkError("官方日志 fixture 生成失败")
    return fixture_hashes(workspace)


def install_reference(key: str, workspace: Path) -> None:
    """仅离线验收测试调用：安装官方参考解，绝不从做题/评分流程自动调用。"""
    case = get_case(key)
    if case.family == "terminal_bench":
        script = resource(f"terminal_bench/{case.source_id}/solution/solve.sh")
        with tempfile.TemporaryDirectory(prefix="omt-oracle-") as temporary:
            if _run(["bash", str(script)], workspace, Path(temporary) / "reference.log", timeout=60) != 0:
                raise BenchmarkError("上游参考解执行失败")
    else:
        if case.data is None:
            raise BenchmarkError("缺少 EvalPlus 数据路径")
        row = cast(dict[str, object], json.loads(resource(case.data).read_text()))
        _ = (workspace / "solution.py").write_text(str(row["prompt"]) + str(row["canonical_solution"]), encoding="utf-8")


def _copy_candidate(workspace: Path, destination: Path) -> None:
    """验证在副本中运行，避免测试给原目录补答案或修改输入；不跟随候选符号链接。"""
    for path in workspace.rglob("*"):
        if path.is_symlink():
            raise BenchmarkError("候选目录含符号链接，不能安全复制验证副本")
    _ = shutil.copytree(workspace, destination, dirs_exist_ok=True)


def check_case(key: str, workspace: Path, *, inputs: dict[str, str] | None = None) -> CheckResult:
    """验证真实产物并保留证据；最多运行 Case.timeout 秒，不调用模型。

    inputs 是做题前生成的只读输入哈希，指定时检查是否被修改；缺产物或输入被改为 0 分。
    测试在临时副本执行，原始文件与其 SHA-256 快照保留；配置/依赖错误抛 BenchmarkError。
    """
    case = get_case(key)
    if inputs is not None and fixture_hashes(workspace) != inputs:
        return CheckResult(False, "只读输入被修改或删除")
    for name in case.artifacts:
        path = workspace / name
        if not path.is_file() or path.is_symlink():
            return CheckResult(False, f"未生成普通文件 {name}")
    evidence = workspace.parent / (workspace.name + ".evidence")
    evidence.mkdir(exist_ok=True)
    snapshots: dict[str, str] = {}
    for name in case.artifacts:
        _ = shutil.copyfile(workspace / name, evidence / name)
        snapshots[name] = hashlib.sha256((evidence / name).read_bytes()).hexdigest()
    _ = (evidence / "artifacts.json").write_text(json.dumps(snapshots, indent=2) + "\n")
    report = evidence / "verification.json"
    # 再次验证时不接受上次 worker 的成功报告；原候选目录不变。
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="omt-verify-") as temporary:
        work = Path(temporary) / "candidate"
        work.mkdir()
        _copy_candidate(workspace, work)
        code = _run([sys.executable, "-B", str(ROOT / "worker.py"), key, str(work), str(report)],
                    work, evidence / "verification.log", timeout=case.timeout)
    details: dict[str, object] = {"artifacts": snapshots, "evidence": str(evidence)}
    if code is None:
        return CheckResult(False, f"候选验证超过 {case.timeout:g} 秒", details)
    if not report.is_file():
        raise BenchmarkError(f"验证进程未产出完整报告；日志：{evidence / 'verification.log'}")
    result = cast(dict[str, object], json.loads(report.read_text()))
    if result.get("infrastructure_error"):
        raise BenchmarkError(f"测试基础设施失败；日志：{evidence / 'verification.log'}")
    passed = result.get("passed")
    if type(passed) is not bool or code != 0:
        raise BenchmarkError("验证进程报告无效")
    details.update(result)
    return CheckResult(passed, "全部上游测试通过" if passed else "未通过上游测试，详见本地验证日志", details)
