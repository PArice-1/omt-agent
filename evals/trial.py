"""单次任务执行：可选创建全新目录，给 Agent 和 grader 传递同一个产物位置。"""

from asyncio import to_thread
from collections.abc import Awaitable, Callable
import json
from pathlib import Path
import tempfile
import sys

from benchmarks import prepare_case
from benchmarks.catalog import get_case
from challenges import get_challenge, prepare_challenge
from omt_adapter import OmtAdapterError


class TrialExecutionError(RuntimeError):
    """保留失败 trial 的产物位置与安全传输诊断，不把未完成调用当作可评分回答。"""

    def __init__(self, outputs: dict[str, str], cause: Exception) -> None:
        """只保存准备阶段的输出与错误类别；任意第三方异常原文不进入本地报告。"""
        self.outputs: dict[str, str] = outputs.copy()
        self.error_type: str = type(cause).__name__
        self.reason: str = str(cause) if isinstance(cause, OmtAdapterError) else "Agent 执行失败"
        self.session_id: str | None = cause.session_id if isinstance(cause, OmtAdapterError) else None
        self.status_code: int | None = cause.status_code if isinstance(cause, OmtAdapterError) else None
        super().__init__(self.reason)


def trial_root() -> Path:
    """返回当前评测 cwd 下的产物根目录；不读取用户配置，不改变进程 cwd。"""
    return Path.cwd() / ".omt-evals/trials"


async def run_trial(
    instruction: str, agent: Callable[[str], Awaitable[str]], *, fresh_workspace: bool = False,
    benchmark: str | None = None, challenge: str | None = None,
) -> dict[str, str]:
    """执行一次 Agent 调用，原样保留回答；新目录模式额外返回 workspace。

    fresh_workspace 默认 False，兼容文本任务；True 时每次创建独立空目录并将绝对路径
    明确加入指令，避免前一次成功产物污染评分。只约定工具操作目录，不改变 API cwd，
    也不提供安全隔离。失败和成功目录均保留供排查，不清理其他目录或用户文件。
    benchmark 默认 None；指定时必须是固定清单中的键且开启新目录，做题前复制/生成
    官方输入并返回基线哈希，给 Agent 提供当前评测解释器，但不提供参考解或测试答案。
    challenge 默认 None，为自建进阶题准备初始工程；与 benchmark 互斥，同样要求新目录。
    """
    if challenge is not None:
        if benchmark is not None or not fresh_workspace:
            raise ValueError("challenge 要求新目录，且不能同时指定 benchmark")
        _ = get_challenge(challenge, instruction=instruction)
    if benchmark is not None:
        if not fresh_workspace:
            raise ValueError("benchmark 必须开启 fresh_workspace")
        _ = get_case(benchmark, instruction=instruction)
    outputs: dict[str, str] = {}
    if fresh_workspace:
        root = trial_root()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        workspace = Path(tempfile.mkdtemp(prefix="trial-", dir=root))
        outputs["workspace"] = str(workspace)
        if benchmark is not None or challenge is not None:
            if challenge is not None:
                hashes = await to_thread(prepare_challenge, challenge, workspace)
                outputs["challenge"] = challenge
            else:
                assert benchmark is not None
                hashes = await to_thread(prepare_case, benchmark, workspace)
                outputs["benchmark"] = benchmark
            outputs["fixture_hashes"] = json.dumps(hashes, sort_keys=True)
            instruction = ("任务 Python 解释器（已安装所需依赖，JSON 字符串）：" + json.dumps(sys.executable)
                           + "\n可直接用此解释器运行代码；不要修改输入文件或访问评价资源。\n\n" + instruction)
        instruction = (
            "本次任务目录（JSON 字符串）：" + json.dumps(str(workspace), ensure_ascii=False)
            + "\n请只在此目录内创建或修改任务文件，文件工具使用该绝对路径，"
            + "Bash 命令先切换到此目录；下文相对路径均相对于此目录。\n\n" + instruction
        )
    try:
        outputs["answer"] = await agent(instruction)
    except Exception as exc:
        raise TrialExecutionError(outputs, exc) from exc
    return outputs
