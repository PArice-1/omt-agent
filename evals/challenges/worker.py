"""隔离进程中的进阶题验证入口；仅选择固定模块，不导入任意题目路径。"""

from collections.abc import Callable
import importlib
import json
from pathlib import Path
import sys
import traceback
from typing import cast, Protocol

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from challenges import get_challenge


class VerificationModule(Protocol):
    """每个固定验证模块只需公开具名检查函数列表。"""

    CHECKS: list[Callable[[Path], None]]


def main() -> None:
    """在候选副本验证公开接口；每个检查独立报告，候选异常不能中止剩余检查。"""
    key, directory, report = sys.argv[1:]
    _ = get_challenge(key)
    module = cast(VerificationModule, cast(object, importlib.import_module(f"challenges.{key}.verify")))
    checks: dict[str, bool] = {}
    for check in module.CHECKS:
        try:
            check(Path(directory))
        except BaseException:
            checks[check.__name__] = False
            traceback.print_exc()
        else:
            checks[check.__name__] = True
        print(check.__name__, "PASS" if checks[check.__name__] else "FAIL", flush=True)
    _ = Path(report).write_text(json.dumps({"checks": checks}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
