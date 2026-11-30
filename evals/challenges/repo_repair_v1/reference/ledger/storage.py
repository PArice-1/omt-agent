"""参考存储使用整数分；由服务在显式写事务中完成状态变更。"""

import sqlite3


def connect(path):
    """打开独立连接，每次操作结束由调用者关闭。"""
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS balances(account TEXT PRIMARY KEY, amount INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    return db
