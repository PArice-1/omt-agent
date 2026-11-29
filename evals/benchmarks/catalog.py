"""读取固定 benchmark 清单，验证资源和题意；不执行候选代码或联网。"""

import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent


class BenchmarkError(ValueError):
    """资源、环境或测试基础设施错误；必须缺分，而不是模型答错。"""


class Case(BaseModel):
    """一题的本地验收契约；timeout 是整个验证进程的秒数上限，不是 HTTP 超时。"""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)
    family: Literal["terminal_bench", "humaneval", "mbpp"]
    source_id: str
    revision: str
    artifacts: list[str]
    timeout: float = Field(gt=0, le=600, allow_inf_nan=False)
    instruction_sha256: str
    data: str | None = None
    entry_point: str | None = None


class Manifest(BaseModel):
    """固定资源的 SHA-256 与上游来源；只接受当前 schema，不扫描任意测试路径。"""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1]
    adapted: Literal[True]
    cases: dict[str, Case]
    resources: dict[str, str]
    original_sha256: dict[str, str]
    archives: dict[str, dict[str, str]]
    source_revisions: dict[str, str]


def resource(name: str) -> Path:
    """解析包内资源路径，拒绝绝对路径、目录穿越和外部符号链接。"""
    path = (ROOT / name).resolve()
    if not path.is_relative_to(ROOT.resolve()):
        raise BenchmarkError("benchmark 资源路径越界")
    return path


def get_case(key: str, *, instruction: str | None = None) -> Case:
    """每次调用核对全部资源哈希与本题环境，避免已注册题意与本地验收错配。

    instruction 非空时验证注册指令的 SHA-256；运行/注册预检时使用，不容许云端
    静默改变题意却沿用旧 grader。只检查依赖可导入，不安装依赖或请求外网。
    """
    try:
        manifest = Manifest.model_validate_json((ROOT / "manifest.json").read_bytes())
        case = manifest.cases[key]
        for name, expected in manifest.resources.items():
            if hashlib.sha256(resource(name).read_bytes()).hexdigest() != expected:
                raise BenchmarkError(f"benchmark 资源校验失败：{name}")
        if instruction is not None and hashlib.sha256(instruction.encode()).hexdigest() != case.instruction_sha256:
            raise BenchmarkError("benchmark 指令与固定题目不一致，请核对本地与 Dataset 版本")
        for name in ("numpy", "psutil") if case.family != "terminal_bench" else ("pytest",):
            if find_spec(name) is None:
                raise BenchmarkError(f"benchmark 缺少依赖：{name}，请按 evals/uv.lock 同步")
        if case.source_id == "multi-source-data-merger":
            for name in ("pandas", "pyarrow"):
                if find_spec(name) is None:
                    raise BenchmarkError(f"benchmark 缺少依赖：{name}，请按 evals/uv.lock 同步")
        return case
    except (KeyError, OSError) as exc:
        raise BenchmarkError("benchmark 题目或资源缺失，请核对镜像与清单版本") from exc


def all_cases() -> dict[str, Case]:
    """列出固定题目，不联网；调用方执行前仍须调用 get_case 验证资源。"""
    return Manifest.model_validate(json.loads((ROOT / "manifest.json").read_text())).cases
