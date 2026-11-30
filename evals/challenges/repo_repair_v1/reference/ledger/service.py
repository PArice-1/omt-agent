"""跨实例精确记账及全局幂等事件的参考实现。"""

from contextlib import closing
import json

from .money import parse_amount
from .storage import connect


def identifier(value):
    """在任何写入之前验证标识符；保留合法标识符原始内容。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid identifier")
    return value


class Ledger:
    """通过 SQLite 写事务原子提交事件与账户变化。"""

    def __init__(self, path):
        self.path = path

    def _change(self, event_id, payload, changes, minimum=None):
        """串行化去重、余额检查和全部更新；失败不消耗事件 ID。"""
        identifier(event_id)
        payload = json.dumps(payload, ensure_ascii=False)
        with closing(connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT payload FROM events WHERE id=?", (event_id,)).fetchone()
            if previous:
                if previous[0] != payload:
                    raise ValueError("event conflict")
                return False
            if minimum is not None:
                account, amount = minimum
                row = db.execute("SELECT amount FROM balances WHERE account=?", (account,)).fetchone()
                if (row[0] if row else 0) < amount:
                    raise ValueError("insufficient balance")
            for account, amount in changes:
                db.execute("INSERT INTO balances VALUES (?, ?) ON CONFLICT(account) DO UPDATE SET amount=amount+excluded.amount",
                           (account, amount))
            db.execute("INSERT INTO events VALUES (?, ?)", (event_id, payload))
        return True

    def apply(self, event_id, account, amount):
        """精确入账；操作类型、账户和整数分共同构成幂等内容。"""
        identifier(account)
        cents = parse_amount(amount)
        return self._change(event_id, ["apply", account, cents], [(account, cents)])

    def balance(self, account):
        """公开查询返回规范化字符串，不暴露存储结构。"""
        identifier(account)
        with closing(connect(self.path)) as db:
            row = db.execute("SELECT amount FROM balances WHERE account=?", (account,)).fetchone()
        cents = row[0] if row else 0
        return ("-" if cents < 0 else "") + f"{abs(cents) // 100}.{abs(cents) % 100:02}"

    def transfer(self, event_id, source, destination, amount):
        """单事务双向记账，余额不足和非法参数均无副作用。"""
        identifier(source)
        identifier(destination)
        cents = parse_amount(amount)
        if source == destination or cents <= 0:
            raise ValueError("invalid transfer")
        return self._change(event_id, ["transfer", source, destination, cents],
                            [(source, -cents), (destination, cents)], (source, cents))
