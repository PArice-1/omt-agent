"""运行指定 suite 的 LangSmith Experiment，并按 suite 展示评测结果入口。"""

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from functools import partial
from math import isfinite
from pathlib import Path

from langsmith import Client
from langsmith.utils import LangSmithError

from eval_env import load_eval_env
from graders.llm_evaluators import make_omt_judge
from harness import SuiteResult, run_suites
from harness.local import LocalSuiteResult, run_local_suites
from omt_adapter import run_omt
from tasks import TASKS_DIR, load_suite_config, load_tasks


class _Arguments(argparse.Namespace):
    """评测配置：默认选全部 suite，每条样例执行一次，并向 LangSmith 上传结果。"""

    tasks_dir: Path = TASKS_DIR
    suite: str | None = None
    base_url: str = "http://127.0.0.1:8000"
    timeout: float = 60.0
    trials: int = 1
    max_concurrency: int = 1
    report: Path | None = None
    no_upload: bool = False
    local: bool = False
    judge: str = "none"
    judge_timeout: float = 60.0


def _positive_seconds(value: str) -> float:
    """模型 HTTP 超时单位为秒，必须是有限正数；在创建客户端前拒绝无效配置。"""
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("超时必须为有限正数（秒）") from None
    if not isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("超时必须为有限正数（秒）")
    return seconds


def _parse_args(argv: Sequence[str] | None) -> _Arguments:
    """解析入口参数；--live 是允许发送模型及工具请求的显式确认。"""
    parser = argparse.ArgumentParser(description="使用 LangSmith 运行 OMT 评测 suite")
    _ = parser.add_argument("--live", action="store_true", required=True, help="确认调用真实 OMT API")
    _ = parser.add_argument("--tasks-dir", type=Path, help="本地任务根目录，默认 evals/tasks")
    _ = parser.add_argument("--suite", help="只跑指定 suite，省略时运行全部")
    _ = parser.add_argument("--base-url", help="OMT API 根地址，默认 http://127.0.0.1:8000")
    _ = parser.add_argument("--timeout", type=_positive_seconds, help="单次 HTTP 阻塞操作超时（秒），默认 60")
    _ = parser.add_argument("--trials", type=int, help="每条样例的重复次数，默认 1")
    _ = parser.add_argument("--max-concurrency", type=int, help="同时运行的 trial 上限，默认 1")
    _ = parser.add_argument("--report", type=Path, help="可选的本地 JSON 实验索引路径，不覆盖已有文件")
    source = parser.add_mutually_exclusive_group()
    _ = source.add_argument("--no-upload", action="store_true", help="读取远端 Dataset，但不上传评测运行")
    _ = source.add_argument("--local", action="store_true", help="直接运行本地任务，不访问 LangSmith；报告包含逐题产物与反馈")
    _ = parser.add_argument("--judge", choices=("none", "omt"), help="显式启用 OMT 新会话评委，默认 none；额外调用模型")
    _ = parser.add_argument("--judge-timeout", type=_positive_seconds, help="评委 HTTP 操作超时（秒），默认 60，仅 --judge omt 生效")
    return parser.parse_args(argv, namespace=_Arguments())


def _write_report(path: Path, reports: Mapping[str, SuiteResult]) -> None:
    """写入按 suite 名分组的实验索引和分数均值，不写提示和模型原文。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump({suite: asdict(result) for suite, result in reports.items()}, file, ensure_ascii=False, indent=2)
        _ = file.write("\n")


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数并启动异步评测；未显式传入 --live 不执行任务。"""
    return asyncio.run(_run(_parse_args(argv)))


async def _run(args: _Arguments) -> int:
    """加载环境后运行已注册的 suite；低分不算运行错误，执行或评分缺失返回 1。"""
    try:
        if not args.local:
            load_eval_env()
        report_path = args.report.expanduser() if args.report is not None else None
        if report_path is not None and report_path.exists():
            raise ValueError(f"报告路径已存在：{report_path}")
        groups = load_tasks(args.tasks_dir, suite=args.suite)
        suites = {suite: load_suite_config(suite, args.tasks_dir) for suite in groups}
        # SDK 的评分可能与后续 target 重叠；同一个 OMT 的做题/评审请求必须共用容量门限。
        capacity = asyncio.Semaphore(args.max_concurrency)

        async def call_omt(instruction: str, *, timeout: float) -> str:
            """复用同一 API 的默认模型；每次新建会话，并限制做题与评审的合计在途调用数。"""
            async with capacity:
                return await run_omt(instruction, base_url=args.base_url, timeout=timeout)

        agent = partial(call_omt, timeout=args.timeout)
        judge = make_omt_judge(partial(call_omt, timeout=args.judge_timeout)) if args.judge == "omt" else None
        reports: Mapping[str, SuiteResult]
        if args.local:
            reports = await run_local_suites(groups, agent, trials=args.trials,
                                             max_concurrency=args.max_concurrency, judge=judge)
        else:
            client = Client(auto_batch_tracing=not args.no_upload)
            reports = await run_suites(
                suites, client, agent, trials=args.trials,
                max_concurrency=args.max_concurrency, upload_runs=not args.no_upload, judge=judge,
            )
            if not args.no_upload:
                await asyncio.to_thread(client.flush)
        for suite, result in reports.items():
            counts = f"{result.failed_trials} 个运行失败，{result.unscored_trials} 个评分缺失"
            if isinstance(result, LocalSuiteResult):
                counts += f"，{result.skipped_trials} 个未提交"
            print(f"[{suite}] {result.experiment_name}：{result.trial_count} 次 trial，{counts}")
            if result.mean_scores:
                averages = "，".join(f"{name}={score:g}" for name, score in result.mean_scores.items())
                print(f"  平均分：{averages}")
            if result.experiment_url:
                print(f"  {result.experiment_url}")
        if report_path is not None:
            _write_report(report_path, reports)
            print(f"报告：{report_path}")
    except (LangSmithError, OSError, TypeError, ValueError) as exc:
        print(f"评测失败：{exc}", file=sys.stderr)
        return 1
    return int(any(result.failed_trials or result.unscored_trials for result in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
