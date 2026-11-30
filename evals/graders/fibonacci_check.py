"""在候选文件的目录执行确定性验收；由独立 Python 子进程运行，不调用模型。"""

from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import runpy
import sys


def check(path: Path) -> None:
    """验收默认、0/1/2/5/12 项、静默导入及脚本入口；失败抛异常，由进程退出码表示。"""
    spec = importlib.util.spec_from_file_location("candidate_fibonacci", path)
    if spec is None or spec.loader is None:
        raise ValueError("无法加载候选文件")
    module = importlib.util.module_from_spec(spec)
    captured = io.StringIO()
    with redirect_stdout(captured):
        spec.loader.exec_module(module)
    if captured.getvalue():
        raise ValueError("导入时有输出")
    function = getattr(module, "print_fibonacci", None)
    if not callable(function):
        raise ValueError("缺少 print_fibonacci 函数")
    for count in (None, 0, 1, 2, 5, 12):
        n = 10 if count is None else count
        values: list[str] = []
        a, b = 0, 1
        for _ in range(n):
            values.append(str(a))
            a, b = b, a + b
        captured = io.StringIO()
        with redirect_stdout(captured):
            result = function() if count is None else function(count)
        if result is not None or captured.getvalue() != " ".join(values) + "\n":
            raise ValueError("函数输出或返回值不符合约定")
    captured = io.StringIO()
    with redirect_stdout(captured):
        _ = runpy.run_path(str(path), run_name="__main__")
    if captured.getvalue() != "0 1 1 2 3 5 8 13 21 34\n":
        raise ValueError("直接运行未输出默认序列")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
    print("OMT_FIBONACCI_OK")
