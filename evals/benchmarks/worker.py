"""验证子进程入口：只运行固定上游测试，向父进程提交完整 JSON，不调用任何模型。"""

from collections.abc import Callable, Sequence
from copy import deepcopy
import importlib
import json
import os
from pathlib import Path
import shutil
import sys
from time import perf_counter
from typing import cast

# 按文件启动时不依赖调用者 PYTHONPATH；第三方 EvalPlus 仅在此验证进程可见。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmarks.catalog import BenchmarkError, Case, ROOT, get_case, resource


def _evalplus(case: Case, workspace: Path) -> dict[str, object]:
    """沿用固定 EvalPlus 的 untrusted_check、特殊 oracle、浮点容差与运行时间限制。

    只复用执行评价器，不导入其生成器/模型 SDK；所选题目输入均可直接从 JSON 解码，
    无需 MBPP 中其他题目的 tuple/complex 反序列化。参考答案仅在验证进程内计算。
    """
    if case.data is None or case.entry_point is None:
        raise BenchmarkError("EvalPlus 资源配置不完整")
    sys.path.insert(0, str(ROOT / "vendor"))
    engine = importlib.import_module("evalplus.eval")
    check = cast(Callable[..., tuple[str, Sequence[bool]]], engine.untrusted_check)
    row = cast(dict[str, object], json.loads(resource(case.data).read_text()))
    scope: dict[str, object] = {}
    exec(str(row["prompt"]) + str(row["canonical_solution"]), scope)
    function = cast(Callable[..., object], scope[case.entry_point])
    try:
        candidate = (workspace / "solution.py").read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return {"passed": False, "candidate_error": "solution.py 不是 UTF-8 Python 源码"}
    result: dict[str, object] = {}
    passed = True
    for phase in ("base", "plus"):
        inputs = cast(list[list[object]], row[phase + "_input"])
        expected: list[object] = []
        timings: list[float] = []
        for values in inputs:
            start = perf_counter()
            expected.append(function(*deepcopy(values)))
            timings.append(perf_counter() - start)
        status, details = check(case.family, candidate, inputs, case.entry_point, expected,
                                row["atol"], timings, fast_check=True)
        success = status == "pass" and len(details) == len(inputs) and all(details)
        result[phase + "_passed"] = success
        result[phase + "_inputs"] = len(inputs)
        result[phase + "_checked"] = len(details)
        passed = passed and success
    result["passed"] = passed
    return result


class _TestCounts:
    """从 pytest 的公开 hook 收集用例数，避免空测试集被误记成功。"""

    total: int = 0
    failed: int = 0

    def pytest_sessionfinish(self, session: object, exitstatus: object) -> None:
        """只读取 pytest Session 的计数；不修改测试结果或忽略失败。"""
        _ = exitstatus
        self.total = int(cast(int, getattr(session, "testscollected")))
        self.failed = int(cast(int, getattr(session, "testsfailed")))


def _terminal(case: Case, workspace: Path) -> dict[str, object]:
    """在候选副本中放入原测试；仅测试路径被重定位，不创建或替换候选答案。"""
    import pytest

    tests = resource(f"terminal_bench/{case.source_id}/tests")
    for path in tests.glob("*.py"):
        _ = shutil.copyfile(path, workspace / path.name)
    counts = _TestCounts()
    code = pytest.main(["-q", "--import-mode=importlib", "test_outputs.py", "-p", "no:cacheprovider"], plugins=[counts])
    return {"passed": code == 0 and counts.total > 0, "tests": counts.total, "failed_tests": counts.failed,
            "infrastructure_error": int(code) not in (0, 1) or counts.total == 0}


def main() -> None:
    """父进程管理超时/进程组；未完成的报告绝不由父进程当作通过。"""
    key, directory, report = sys.argv[1:]
    workspace = Path(directory).resolve()
    os.chdir(workspace)
    try:
        case = get_case(key)
        result = _terminal(case, workspace) if case.family == "terminal_bench" else _evalplus(case, workspace)
    except Exception as exc:
        result = {"infrastructure_error": True, "error_type": type(exc).__name__}
        # 日志用于诊断，但 JSON 只保留错误类别，不传播任意异常正文。
        import traceback
        traceback.print_exc()
    _ = Path(report).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
