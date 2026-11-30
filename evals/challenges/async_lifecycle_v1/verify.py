"""通过协程公开入口和事件屏障观察调度，不依赖候选内部实现或精确计时。"""

from pathlib import Path

from challenges.support import run_python

PRELUDE = """
import asyncio
from scheduler import run_tasks

def leaves(error):
    if isinstance(error, BaseExceptionGroup):
        return [item for child in error.exceptions for item in leaves(child)]
    return [error]
"""


def ordered_bounded_parallelism(workspace: Path) -> None:
    """多组数量/容量检查结果顺序、实际并发峰值及单次工厂调用。"""
    run_python(workspace, PRELUDE + """
async def main():
    for count, limit in [(12,4), (7,2), (3,1), (2,5)]:
        active = peak = 0
        calls = []
        def factory(i):
            async def job():
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                try:
                    await asyncio.sleep((count-i)*0.001)
                    return i*10
                finally:
                    active -= 1
            def start():
                calls.append(i)
                return job()
            return start
        result = await run_tasks([factory(i) for i in range(count)], limit)
        assert result == [i*10 for i in range(count)]
        assert sorted(calls) == list(range(count))
        assert peak == min(count,limit) and active == 0
asyncio.run(main())
""")


def invalid_capacity_and_empty(workspace: Path) -> None:
    """容量逐项验证，并确保异常发生在任何工厂副作用之前。"""
    run_python(workspace, PRELUDE + """
async def main():
    calls = []
    async def job(): return 1
    def factory():
        calls.append('called')
        return job()
    for value in [0, -1, True, 1.5, '2', None]:
        try:
            await run_tasks([factory], value)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid capacity accepted')
    assert not calls
    assert await run_tasks([], 2) == []
asyncio.run(main())
""")


def failure_stops_queue_and_drains(workspace: Path) -> None:
    """主任务异常后不能启动队列，并且异步清理完成后才向外抛错。"""
    run_python(workspace, PRELUDE + """
class JobError(Exception): pass

async def main():
    ready = asyncio.Event()
    started, cleaned = [], []
    async def failing():
        started.append('failure')
        await ready.wait()
        raise JobError('original')
    async def sibling():
        started.append('sibling')
        ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            cleaned.append('sibling')
    async def queued():
        started.append('queued')
    try:
        await run_tasks([failing,sibling,queued], 2)
    except BaseException as error:
        assert any(isinstance(e,JobError) and str(e)=='original' for e in leaves(error))
    else:
        raise AssertionError('error swallowed')
    assert started == ['failure','sibling'] and cleaned == ['sibling']
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
asyncio.run(main())
""")


def repeated_parent_cancel_protects_cleanup(workspace: Path) -> None:
    """在清理已开始的确定位置再次取消，不能提前退出或取消无关任务。"""
    run_python(workspace, PRELUDE + """
async def main():
    both_started, cleanup_started, finish_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
    started, cleaned = [], []
    unrelated_release = asyncio.Event()
    unrelated = asyncio.create_task(unrelated_release.wait())
    def make(i):
        async def job():
            started.append(i)
            if len(started)==2: both_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleanup_started.set()
                await finish_cleanup.wait()
                cleaned.append(i)
        return job
    parent = asyncio.create_task(run_tasks([make(i) for i in range(5)],2))
    await asyncio.wait_for(both_started.wait(),1)
    parent.cancel()
    await asyncio.wait_for(cleanup_started.wait(),1)
    parent.cancel()
    await asyncio.sleep(0)
    assert not parent.done()
    finish_cleanup.set()
    try:
        await asyncio.wait_for(parent,1)
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError('cancellation swallowed')
    assert started == [0,1] and sorted(cleaned) == [0,1]
    assert not unrelated.done()
    unrelated_release.set()
    await unrelated
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
asyncio.run(main())
""")


def original_and_cleanup_errors(workspace: Path) -> None:
    """原异常和清理异常必须同时可观察，而不是只保留最后一个异常。"""
    run_python(workspace, PRELUDE + """
class JobError(Exception): pass
class CleanupError(Exception): pass

async def main():
    ready = asyncio.Event()
    async def first():
        await ready.wait()
        raise JobError('job')
    async def other():
        ready.set()
        try: await asyncio.Event().wait()
        finally: raise CleanupError('cleanup')
    try:
        await run_tasks([first, other],2)
    except BaseException as error:
        errors = leaves(error)
        assert any(isinstance(e,JobError) for e in errors)
        assert any(isinstance(e,CleanupError) for e in errors)
    else:
        raise AssertionError('errors swallowed')
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
asyncio.run(main())
""")


def cancelled_with_cleanup_error(workspace: Path) -> None:
    """外部取消与清理错误不能互相覆盖，必须同时出现在异常树中。"""
    run_python(workspace, PRELUDE + """
class CleanupError(Exception): pass

async def main():
    ready = asyncio.Event()
    async def job():
        ready.set()
        try: await asyncio.Event().wait()
        finally: raise CleanupError('cleanup')
    parent = asyncio.create_task(run_tasks([job],1))
    await ready.wait()
    parent.cancel()
    try:
        await parent
    except BaseException as error:
        errors = leaves(error)
        assert any(isinstance(e,asyncio.CancelledError) for e in errors)
        assert any(isinstance(e,CleanupError) for e in errors)
    else:
        raise AssertionError('cancel or cleanup swallowed')
asyncio.run(main())
""")


def synchronous_factory_failure(workspace: Path) -> None:
    """同步工厂异常也必须回收已经启动的同批任务，且不能开始后续任务。"""
    run_python(workspace, PRELUDE + """
class FactoryError(Exception): pass

async def main():
    called = []
    def broken():
        called.append('broken')
        raise FactoryError()
    async def queued():
        called.append('queued')
    try:
        await run_tasks([broken,queued],1)
    except BaseException as error:
        assert any(isinstance(e,FactoryError) for e in leaves(error))
    else:
        raise AssertionError('factory error swallowed')
    assert called == ['broken']
asyncio.run(main())
""")


CHECKS = [ordered_bounded_parallelism, invalid_capacity_and_empty, failure_stops_queue_and_drains,
          repeated_parent_cancel_protects_cleanup, original_and_cleanup_errors,
          cancelled_with_cleanup_error, synchronous_factory_failure]
