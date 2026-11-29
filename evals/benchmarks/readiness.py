"""取消测试先等待可观察的任务启动事件，避免慢容器在导入 asyncio 时就收到 SIGINT。"""

import os
import selectors
import subprocess
import time


def wait_for_started(process: subprocess.Popen[bytes], *, timeout: float = 5.0) -> bytes:
    """最多等待 timeout 秒观察两个 Task started.；返回已消费输出，调用方须拼回原断言。

    默认启动宽限 5 秒，不延长原测试的完成/清理上限，不代替候选取消逻辑。失败时只
    回收传入的测试子进程；成功后由原测试发送 SIGINT 并验收 cleanup。使用 os.read
    避免 BufferedReader 缓存第二行后 selectors 永远等不到新事件的竞态。
    """
    if process.stdout is None:
        raise ValueError("测试子进程必须提供 stdout PIPE")
    output = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            _ = selector.register(process.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + timeout
            while output.count(b"Task started.") < 2:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(timeout=remaining):
                    raise TimeoutError("未在启动宽限内观察到两个异步任务开始")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    raise AssertionError("子进程在任务开始前已退出")
                output.extend(chunk)
        return bytes(output)
    except BaseException:
        if process.poll() is None:
            process.kill()
        _ = process.communicate(timeout=1)
        raise
