"""评测 CLI 的本地环境配置。"""

from pathlib import Path

from dotenv import load_dotenv


def load_eval_env() -> None:
    """读取评测目录下可选的 .env，补充当前进程环境，不覆盖已设置的值。

    路径相对于 evals 源码而非当前工作目录；容器已注入的环境变量也优先。
    """
    _ = load_dotenv(Path(__file__).resolve().with_name(".env"), override=False)
