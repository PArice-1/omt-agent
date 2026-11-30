"""SQLite 账本存储；现有实现未保证事件和余额的一致性。"""

import sqlite3


def connect(path):
    """打开文件并建立所需表。"""
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("CREATE TABLE IF NOT EXISTS balances(account TEXT PRIMARY KEY, amount REAL)")
    connection.execute("CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, amount REAL)")
    return connection
