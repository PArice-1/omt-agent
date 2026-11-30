"""把同目录 benchmark 执行结果映射到 LangSmith feedback；不创建候选答案。"""

from asyncio import to_thread
import json
from pathlib import Path
from typing import cast

from langsmith.evaluation import EvaluationResult
from langsmith.schemas import Example, Run

from benchmarks import check_case
from benchmarks.catalog import BenchmarkError, get_case
from trial import trial_root


async def _grade(run: Run, example: Example, *, name: str, terminal: bool) -> EvaluationResult:
    """核对 Run/Example 绑定、目录归属和输入哈希；环境故障缺分，候选失败为 0 分。"""
    outputs = cast(dict[str, object], run.outputs or {})
    key = (example.inputs or {}).get("benchmark")
    value = outputs.get("workspace")
    if not isinstance(key, str) or outputs.get("benchmark") != key or not isinstance(value, str):
        raise ValueError("benchmark Run 与 Dataset 绑定缺失或不一致")
    workspace = Path(value).resolve()
    if workspace.parent != trial_root().resolve() or not workspace.is_dir():
        raise ValueError("benchmark workspace 不属于本次 trial 根目录")
    case = get_case(key)
    if (case.family == "terminal_bench") != terminal:
        raise ValueError("benchmark 与评分器类别不一致")
    raw = outputs.get("fixture_hashes")
    hashes = cast(object, json.loads(raw)) if isinstance(raw, str) else None
    if not isinstance(hashes, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in cast(dict[object, object], hashes).items()):
        raise ValueError("缺少做题前的输入文件哈希")
    try:
        result = await to_thread(check_case, key, workspace, inputs=cast(dict[str, str], hashes))
    except BenchmarkError as exc:
        return EvaluationResult(key=name, comment=str(exc), extra={"error": True})
    return EvaluationResult(key=name, score=float(result.passed), comment=result.reason, extra=result.details)


async def terminal_bench_tests(run: Run, example: Example) -> EvaluationResult:
    """执行所选 Terminal-Bench 原始 pytest；仅路径/环境适配，结果为 1/0 或基础设施缺分。"""
    return await _grade(run, example, name="terminal_bench_tests", terminal=True)


async def evalplus_tests(run: Run, example: Example) -> EvaluationResult:
    """复用官方 EvalPlus 引擎检查全部 base/plus 输入；不使用参考代码填补 Agent 文件。"""
    return await _grade(run, example, name="evalplus_tests", terminal=False)
