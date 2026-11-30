"""验证器的子进程辅助函数；只执行候选公开入口并保留可诊断失败。"""

from pathlib import Path
import subprocess
import sys


def run_python(workspace: Path, code: str, *, timeout: float = 20) -> None:
    """在候选 cwd 运行断言，要求正常返回及完成标记，避免提前 exit(0) 被误判通过。"""
    result = subprocess.run([sys.executable, "-c", code + "\nprint('__OMT_CHECK_OK__')\n"],
                            cwd=workspace, capture_output=True, text=True, timeout=timeout)
    assert result.returncode == 0 and "__OMT_CHECK_OK__" in result.stdout, result.stdout + result.stderr
