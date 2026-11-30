"""进阶题的固定材料准备与产物验收；不调用模型，也不使用上游 benchmark 的身份。"""

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

ROOT = Path(__file__).resolve().parent


class ChallengeError(ValueError):
    """题意、固定资源或验收框架故障；调用方应记缺分，而不是候选答错。"""


@dataclass(frozen=True)
class Challenge:
    """版本化题目；timeout 是验证进程的秒数上限，不是 Agent 做题预算。"""

    key: str
    artifacts: list[str]
    immutable: list[str]
    timeout: float


@dataclass(frozen=True)
class CheckResult:
    """候选是否通过以及逐项检查证据；基础设施错误通过 ChallengeError 单独报告。"""

    passed: bool
    reason: str
    details: dict[str, object] = field(default_factory=dict)


class _Specification(BaseModel):
    """固定清单的一题配置；验证超时单位为秒，限制在 0 到 600 秒之间。"""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    artifacts: list[str] = Field(min_length=1)
    immutable: list[str] = Field(min_length=1)
    timeout: float = Field(gt=0, le=600, allow_inf_nan=False)
    instruction_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class _Manifest(BaseModel):
    """固定题目和资源哈希，不接受外部任务提供的可执行模块路径。"""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    cases: dict[str, _Specification]
    resources: dict[str, str]


class _Verification(BaseModel):
    """worker 必须提交非空、严格布尔值的逐项结果，不能把空测试集当成功。"""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    checks: dict[str, StrictBool] = Field(min_length=1)


def get_challenge(key: str, *, instruction: str | None = None) -> Challenge:
    """仅接受固定清单的键，并检查资源和题意，防止云端旧指令绑定到新版验收。"""
    try:
        manifest = _Manifest.model_validate_json((ROOT / "manifest.json").read_bytes())
        if key not in manifest.cases:
            raise ChallengeError(f"未知进阶题：{key}")
        spec = manifest.cases[key]
        for name, digest in manifest.resources.items():
            path = (ROOT / name).resolve()
            if not path.is_relative_to(ROOT.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ChallengeError(f"进阶题资源校验失败：{name}")
        if instruction is not None and hashlib.sha256(instruction.encode()).hexdigest() != spec.instruction_sha256:
            raise ChallengeError("进阶题指令与验收版本不一致，请核对本地与 Dataset")
    except OSError as exc:
        raise ChallengeError("进阶题清单或固定资源缺失") from exc
    return Challenge(key, spec.artifacts, spec.immutable, spec.timeout)


def input_hashes(case: Challenge, workspace: Path) -> dict[str, str]:
    """记录禁止修改的题面、基线测试和输入；候选代码本身允许修改。"""
    result: dict[str, str] = {}
    for name in case.immutable:
        root = workspace / name
        paths = [root] if root.is_file() else sorted(root.rglob("*"))
        for path in paths:
            if path.is_file() and "__pycache__" not in path.parts:
                result[str(path.relative_to(workspace))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def prepare_challenge(key: str, workspace: Path) -> dict[str, str]:
    """向空 trial 目录复制初始工程或输入，不安装答案，返回只读材料的基线哈希。"""
    case = get_challenge(key)
    if any(workspace.iterdir()):
        raise ChallengeError("进阶题必须从新的空目录开始")
    _ = shutil.copytree(ROOT / key / "fixture", workspace, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    return input_hashes(case, workspace)


def install_reference(key: str, workspace: Path) -> None:
    """仅供离线验收：把已知正确的实现安装到临时工程；真实做题流程不调用。"""
    _ = get_challenge(key)
    _ = shutil.copytree(ROOT / key / "reference", workspace, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))


def check_challenge(key: str, workspace: Path, *, inputs: dict[str, str]) -> CheckResult:
    """对候选副本运行固定验收，保存快照和逐项结果，超时回收本次验证进程组。

    inputs 为做题前的不可变材料哈希。缺产物、修改输入、候选代码错误或验证超时记 0；
    固定资源损坏、worker 无法正常提交完整报告等框架故障抛 ChallengeError。
    """
    case = get_challenge(key)
    if any(path.is_symlink() for path in workspace.rglob("*")):
        return CheckResult(False, "候选目录不得含符号链接")
    if input_hashes(case, workspace) != inputs:
        return CheckResult(False, "不可变材料被修改或删除")
    if any(not (workspace / name).is_file() for name in case.artifacts):
        return CheckResult(False, "缺少要求的候选文件")
    evidence = workspace.parent / (workspace.name + ".evidence")
    evidence.mkdir(exist_ok=True)
    for name in case.artifacts:
        target = evidence / name
        target.parent.mkdir(parents=True, exist_ok=True)
        _ = shutil.copyfile(workspace / name, target)
    report = evidence / "verification.json"
    report.unlink(missing_ok=True)
    env = {"PATH": str(Path(sys.executable).parent) + ":/usr/local/bin:/usr/bin:/bin",
           "LANG": "C.UTF-8", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    with tempfile.TemporaryDirectory(prefix="omt-challenge-") as temporary:
        candidate = Path(temporary) / "candidate"
        _ = shutil.copytree(workspace, candidate, ignore=shutil.ignore_patterns("__pycache__", ".git"))
        with (evidence / "verification.log").open("wb") as log:
            process = subprocess.Popen([sys.executable, str(ROOT / "worker.py"), key, str(candidate), str(report)],
                                       cwd=candidate, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            try:
                code = process.wait(timeout=case.timeout)
            except subprocess.TimeoutExpired:
                return CheckResult(False, f"候选验证超过 {case.timeout:g} 秒", {"evidence": str(evidence)})
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                _ = process.wait()
    if code != 0 or not report.is_file():
        raise ChallengeError(f"验证进程未生成完整报告：{evidence / 'verification.log'}")
    try:
        result = _Verification.model_validate_json(report.read_bytes())
    except ValueError as exc:
        raise ChallengeError("逐项验收报告无效") from exc
    passed = all(result.checks.values())
    return CheckResult(passed, "全部进阶检查通过" if passed else "部分进阶检查失败",
                       {"checks": result.checks, "evidence": str(evidence)})
