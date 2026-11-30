"""直接评测本地 Task 快照，不创建 LangSmith Client、Dataset 或云端 Experiment。"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from statistics import fmean
from uuid import uuid4

from langsmith.schemas import Example, Run
from langsmith.evaluation import EvaluationResult

from graders.graders import evaluator_names, get_evaluators, grade_trial
from graders.llm_evaluators import LLMJudge
from tasks import Task
from trial import TrialExecutionError, run_trial
from . import SuiteResult


@dataclass(frozen=True)
class LocalSuiteResult(SuiteResult):
    """本地索引兼容 suite 汇总，并额外保存逐题结果、产物位置、评分证据和原始回答。"""

    trials: list[dict[str, object]] = field(default_factory=list)
    skipped_trials: int = 0


async def run_local_suites(
    groups: Mapping[str, Sequence[Task]], agent: Callable[[str], Awaitable[str]], *,
    trials: int = 1, max_concurrency: int = 1, judge: LLMJudge | None = None,
) -> dict[str, LocalSuiteResult]:
    """固定本地快照后每题执行 trials 次，默认各一次、并发 1；不联网读取/上传 Dataset。

    先校验所有评分器再调用 Agent；运行错误与评分缺失单独统计，不当作 0 分。
    此类故障后未接纳的任务标记 skipped，不继续 POST 造成容量拒绝；已在途调用不重试。
    做题/评分使用与云端相同的 run_trial、grade_trial；保留详细本地报告以便复查。
    逐题输出 ID、分数与耗时，方便长任务观察进度，不在终端输出指令、回答或凭据。
    """
    if type(trials) is not int or trials < 1 or type(max_concurrency) is not int or max_concurrency < 1:
        raise ValueError("trials 和 max_concurrency 必须是正整数")
    if not groups or any(not tasks for tasks in groups.values()):
        raise ValueError("至少需要一个非空 suite")
    registry = get_evaluators(judge=judge)
    plans = {suite: [(task, Example(id=uuid4(), inputs={"instruction": task.instruction, "benchmark": task.benchmark,
                                                                    "challenge": task.challenge},
                                   outputs={"answer": task.expected_output},
                                   metadata={"task_id": task.id, "evaluators": task.evaluators})) for task in tasks]
             for suite, tasks in groups.items()}
    for items in plans.values():
        for _task, example in items:
            _ = evaluator_names(example, registry)
    capacity = asyncio.Semaphore(max_concurrency)
    stopped = asyncio.Event()

    async def one(task: Task, example: Example, repetition: int) -> tuple[dict[str, object], list[EvaluationResult]]:
        """一次调用失败不重试；记录错误类别，不将任意异常正文中的用户数据写入报告。"""
        async with capacity:
            if stopped.is_set():
                return {"task_id": task.id, "benchmark": task.benchmark, "repetition": repetition,
                        "skipped": True, "reason": "前序运行或评分故障，未向 Agent 提交", "feedback": []}, []
            started = datetime.now(UTC)
            print(f"[local] {task.id} 第 {repetition} 次：开始", flush=True)
            record: dict[str, object] = {"task_id": task.id, "benchmark": task.benchmark, "repetition": repetition,
                                         "started_at": started.isoformat()}
            try:
                outputs = await run_trial(task.instruction, agent, fresh_workspace=task.fresh_workspace,
                                          benchmark=task.benchmark, challenge=task.challenge)
            except Exception as exc:
                stopped.set()
                error = exc.error_type if isinstance(exc, TrialExecutionError) else type(exc).__name__
                record.update({"error": error, "unscored": False, "feedback": [],
                               "duration_seconds": (datetime.now(UTC) - started).total_seconds()})
                if isinstance(exc, TrialExecutionError):
                    record.update({"outputs": exc.outputs, "error_message": exc.reason,
                                   "session_id": exc.session_id, "http_status": exc.status_code})
                print(f"[local] {task.id}：运行失败（{error}），停止提交后续题，不自动重试", flush=True)
                return record, []
            run_id = uuid4()
            run = Run(id=run_id, trace_id=run_id, name=task.id, run_type="chain", start_time=started, outputs=outputs)
            grades = (await grade_trial(run, example, registry=registry)).get("results", [])
            record.update({"outputs": outputs, "feedback": [grade.model_dump(mode="json") for grade in grades],
                           "unscored": any(grade.score is None for grade in grades),
                           "duration_seconds": (datetime.now(UTC) - started).total_seconds()})
            if any(grade.score is None for grade in grades):
                stopped.set()
            labels = "，".join(f"{grade.key}={grade.score if grade.score is not None else '缺分'}" for grade in grades)
            print(f"[local] {task.id}：{labels}，耗时 {record['duration_seconds']} 秒", flush=True)
            return record, grades

    reports: dict[str, LocalSuiteResult] = {}
    for suite, items in plans.items():
        outcomes = await asyncio.gather(*(one(task, example, repeat + 1) for repeat in range(trials) for task, example in items))
        rows = [row for row, _grades in outcomes]
        scores: dict[str, list[float]] = {}
        for _row, grades in outcomes:
            for grade in grades:
                if grade.score is not None:
                    scores.setdefault(grade.key, []).append(float(grade.score))
        reports[suite] = LocalSuiteResult(
            dataset_name="local-" + suite, experiment_name="local-" + suite + "-" + uuid4().hex[:8], experiment_url=None,
            trial_count=len(rows), failed_trials=sum(bool(row.get("error")) for row in rows),
            unscored_trials=sum(bool(row.get("unscored")) for row in rows),
            mean_scores={name: fmean(values) for name, values in scores.items()}, trials=rows,
            skipped_trials=sum(bool(row.get("skipped")) for row in rows),
        )
    return reports
