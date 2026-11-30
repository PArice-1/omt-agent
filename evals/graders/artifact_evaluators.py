"""从本次 trial 目录读取实际产物并执行验证，不相信回答中的完成声明。"""

from asyncio import to_thread
from collections.abc import Mapping
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from typing import cast

from langsmith.evaluation import EvaluationResult
from langsmith.schemas import Example, Run

from trial import trial_root


def _verify_fibonacci(workspace: Path, *, timeout: float = 5.0) -> tuple[bool, str]:
    """在产物目录启动验证子进程；timeout 默认 5 秒，超时/失败为 0 分，始终清理进程组。

    候选代码和日志只在本地执行/保存，不将异常原文回传评分；这不是不可信代码沙箱。
    """
    path = workspace / "fibonacci.py"
    if not path.is_file() or path.is_symlink():
        return False, "未生成普通文件 fibonacci.py"
    checker = Path(__file__).with_name("fibonacci_check.py")
    # 日志使用临时文件，避免候选代码大量输出堆积在宿主进程内存；不写入候选目录。
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", str(checker), str(path)],
            cwd=workspace, stdout=log, stderr=log, start_new_session=True,
        )
        try:
            code = process.wait(timeout=timeout)
            marker = b"OMT_FIBONACCI_OK\n"
            _ = log.seek(0, os.SEEK_END)
            size = log.tell()
            _ = log.seek(max(0, size - len(marker)))
            if code != 0 or log.read() != marker:
                return False, "函数验收失败：请检查默认/边界输出、静默导入及脚本入口"
            return True, "同目录实际加载 fibonacci.py；默认、0/1/2/5/12 项及脚本入口全部通过"
        except subprocess.TimeoutExpired:
            return False, "候选程序验证超时"
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _ = process.wait()


async def fibonacci_function(run: Run, _example: Example) -> EvaluationResult:
    """验证本次新目录中的 fibonacci.py；缺少 trial 目录是配置错误而不是模型答错。"""
    outputs = cast(Mapping[str, object], run.outputs or {})
    value = outputs.get("workspace")
    if not isinstance(value, str):
        raise ValueError("fibonacci_function 需要任务开启 fresh_workspace")
    workspace = Path(value).resolve()
    root = trial_root().resolve()
    if workspace.parent != root or not workspace.is_dir():
        raise ValueError("产物目录不属于本次评测的 trial 根目录")
    passed, reason = await to_thread(_verify_fibonacci, workspace)
    return EvaluationResult(key="fibonacci_function", score=float(passed), comment=reason)
