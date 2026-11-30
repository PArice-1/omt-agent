"""对外账本接口；修复时必须保留方法约定。"""

from .money import parse_amount
from .storage import connect


class Ledger:
    """在 SQLite 中保存账户余额和事件。"""

    def __init__(self, path):
        self.path = path

    def apply(self, event_id, account, amount):
        value = parse_amount(amount)
        with connect(self.path) as db:
            if db.execute("SELECT 1 FROM events WHERE id=?", (event_id,)).fetchone():
                return False
            row = db.execute("SELECT amount FROM balances WHERE account=?", (account,)).fetchone()
            balance = (row[0] if row else 0) + value
            db.execute("INSERT OR REPLACE INTO balances VALUES (?, ?)", (account, balance))
            db.execute("INSERT INTO events VALUES (?, ?)", (event_id, value))
        return True

    def balance(self, account):
        with connect(self.path) as db:
            row = db.execute("SELECT amount FROM balances WHERE account=?", (account,)).fetchone()
        return f"{row[0] if row else 0:.2f}"

    def transfer(self, event_id, source, destination, amount):
        self.apply(event_id + ":debit", source, str(-parse_amount(amount)))
        self.apply(event_id + ":credit", destination, amount)
        return True
