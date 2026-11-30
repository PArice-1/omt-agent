"""把进阶题的真实工程验收映射为统一反馈，不使用最终回答代替产物。"""

from asyncio import to_thread
import json
from pathlib import Path
from typing import cast

from langsmith.evaluation import EvaluationResult
from langsmith.schemas import Example, Run

from challenges import ChallengeError, check_challenge
from trial import trial_root


async def agent_boundary_tests(run: Run, example: Example) -> EvaluationResult:
    """核对题目绑定、trial 目录和材料基线；返回总分及每项检查，框架故障记缺分。"""
    outputs = cast(dict[str, object], run.outputs or {})
    key = (example.inputs or {}).get("challenge")
    value = outputs.get("workspace")
    if not isinstance(key, str) or outputs.get("challenge") != key or not isinstance(value, str):
        raise ValueError("进阶题与 trial 产物绑定缺失或不一致")
    workspace = Path(value).resolve()
    if workspace.parent != trial_root().resolve() or not workspace.is_dir():
        raise ValueError("进阶题目录不属于本次 trial")
    raw = outputs.get("fixture_hashes")
    hashes = cast(object, json.loads(raw)) if isinstance(raw, str) else None
    if not isinstance(hashes, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in cast(dict[object, object], hashes).items()):
        raise ValueError("进阶题缺少不可变材料基线")
    try:
        result = await to_thread(check_challenge, key, workspace, inputs=cast(dict[str, str], hashes))
    except ChallengeError as exc:
        return EvaluationResult(key="agent_boundary_tests", comment=str(exc), extra={"error": True})
    return EvaluationResult(key="agent_boundary_tests", score=float(result.passed), comment=result.reason,
                            extra=result.details)
