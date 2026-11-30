"""进阶调度题的离线参考：限制实际启动数，并保护取消后的清理。"""

import asyncio


async def _execute(factory):
    """把同步工厂异常也纳入受管理的任务生命周期。"""
    return await factory()


async def _settle(tasks):
    """只发送一次子任务取消；反复父取消不能打断 shield 内的清理收集。"""
    for task in tasks:
        if not task.done():
            task.cancel()
    drain = asyncio.gather(*tasks, return_exceptions=True)
    cancelled = False
    while not drain.done():
        try:
            await asyncio.shield(drain)
        except asyncio.CancelledError:
            cancelled = True
    errors = [value for value in drain.result()
              if isinstance(value, BaseException) and not isinstance(value, asyncio.CancelledError)]
    return errors, cancelled


async def run_tasks(tasks, max_concurrent):
    """有界启动工厂，输入顺序收集结果；失败和取消后都排空本次子任务。"""
    if type(max_concurrent) is not int or max_concurrent <= 0:
        raise ValueError("max_concurrent must be a positive integer")
    results = [None] * len(tasks)
    active = {}
    position = 0
    try:
        while position < len(tasks) or active:
            while position < len(tasks) and len(active) < max_concurrent:
                task = asyncio.create_task(_execute(tasks[position]))
                active[task] = position
                position += 1
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            if any(task.cancelled() for task in done):
                raise asyncio.CancelledError()
            if any(task.exception() is not None for task in done):
                errors, cancelled = await _settle(list(active))
                if cancelled:
                    errors.insert(0, asyncio.CancelledError())
                if len(errors) == 1:
                    raise errors[0]
                raise BaseExceptionGroup("task execution and cleanup failed", errors)
            for task in done:
                results[active.pop(task)] = task.result()
    except asyncio.CancelledError:
        errors, _ = await _settle(list(active))
        if errors:
            raise BaseExceptionGroup("cancelled with cleanup failures", [asyncio.CancelledError(), *errors])
        raise
    return results
