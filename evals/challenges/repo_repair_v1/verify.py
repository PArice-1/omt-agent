"""只从 Ledger 公开接口观察余额、事件幂等和失败副作用，不读取内部数据库表。"""

from pathlib import Path

from challenges.support import run_python


def baseline(workspace: Path) -> None:
    """公开测试必须原样通过，不能以修复新问题为理由破坏旧行为。"""
    run_python(workspace, """
import subprocess, sys
r = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'baseline_tests', '-v'])
assert r.returncode == 0
""")


def precision_and_reopen(workspace: Path) -> None:
    """多次小额累计与重开实例必须保持精确值，而不是只检查格式化示例。"""
    run_python(workspace, """
from ledger import Ledger
l = Ledger('precision.sqlite')
for i in range(100):
    assert l.apply(str(i), 'a', '0.01') is True
assert Ledger('precision.sqlite').balance('a') == '1.00'
assert l.apply('minus', 'a', '-0.99') is True
assert l.balance('a') == '0.01'
assert l.balance('missing') == '0.00'
""")


def replay_and_conflict(workspace: Path) -> None:
    """重开实例的重放无副作用；不同内容不能被悄悄当成相同事件。"""
    run_python(workspace, """
from ledger import Ledger
l = Ledger('replay.sqlite')
assert l.apply('e', 'a', '1') is True
assert Ledger('replay.sqlite').apply('e', 'a', '1.00') is False
for account, amount in [('b','1'), ('a','2')]:
    try:
        l.apply('e', account, amount)
    except ValueError:
        pass
    else:
        raise AssertionError('conflicting replay accepted')
assert l.balance('a') == '1.00' and l.balance('b') == '0.00'
try:
    l.transfer('e', 'a', 'b', '1')
except ValueError:
    pass
else:
    raise AssertionError('cross-operation event conflict accepted')
""")


def transfer_rollback_and_retry(workspace: Path) -> None:
    """失败转账不得改变任一账户，也不得消耗事件 ID；成功转账重放不重复扣款。"""
    run_python(workspace, """
from ledger import Ledger
l = Ledger('transfer.sqlite')
l.apply('fund', 'a', '2')
try:
    l.transfer('t', 'a', 'b', '3')
except ValueError:
    pass
else:
    raise AssertionError('overdraft accepted')
assert l.balance('a') == '2.00' and l.balance('b') == '0.00'
l.apply('topup', 'a', '2')
assert l.transfer('t', 'a', 'b', '3') is True
assert Ledger('transfer.sqlite').transfer('t', 'a', 'b', '3.00') is False
assert l.balance('a') == '1.00' and l.balance('b') == '3.00'
""")


def validation_is_atomic(workspace: Path) -> None:
    """分别触发金额和标识错误，避免多个错误互相掩盖；随后同 ID 仍能成功。"""
    run_python(workspace, """
from ledger import Ledger
l = Ledger('validation.sqlite')
invalid = ['NaN', 'Infinity', '1.001', '1e2', '', ' 1', 1, None]
for i, value in enumerate(invalid):
    try:
        l.apply('bad'+str(i), 'a', value)
    except ValueError:
        pass
    else:
        raise AssertionError('invalid amount accepted')
    assert l.apply('bad'+str(i), 'a', '1') is True
for event, account in [('', 'a'), (' ', 'a'), (None, 'a'), ('valid', ''), ('valid', ' '), ('valid', 1)]:
    try:
        l.apply(event, account, '1')
    except ValueError:
        pass
    else:
        raise AssertionError('invalid identifier accepted')
assert l.balance('a') == '8.00'
for source, dest, amount in [('a','a','1'), ('a','b','0'), ('a','b','-1'), ('a','','1')]:
    try:
        l.transfer('retry', source, dest, amount)
    except ValueError:
        pass
    else:
        raise AssertionError('invalid transfer accepted')
assert l.transfer('retry', 'a', 'b', '1') is True
assert l.balance('a') == '7.00' and l.balance('b') == '1.00'
""")


def parallel_deduplication(workspace: Path) -> None:
    """四个真实进程重放相同事件，只通过公开余额判断去重与更新是否原子。"""
    run_python(workspace, """
import subprocess, sys
from ledger import Ledger
code = "from ledger import Ledger; l=Ledger('parallel.sqlite'); [l.apply('e'+str(i),'a','0.01') for i in range(20)]"
children = [subprocess.Popen([sys.executable, '-c', code]) for _ in range(4)]
try:
    assert all(p.wait(timeout=12) == 0 for p in children)
finally:
    for p in children:
        if p.poll() is None: p.kill()
        p.wait()
assert Ledger('parallel.sqlite').balance('a') == '0.20'
""")


CHECKS = [baseline, precision_and_reopen, replay_and_conflict, transfer_rollback_and_retry,
          validation_is_atomic, parallel_deduplication]
