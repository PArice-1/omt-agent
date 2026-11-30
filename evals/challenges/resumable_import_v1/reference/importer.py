"""可恢复导入的离线参考；逐行事务提交，公开 CLI 提供稳定导出。"""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys


def record(raw):
    """解析并规范化一条事件；只返回公开定义的拒绝原因。"""
    try:
        item = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None, "invalid_json"
    if not isinstance(item, dict):
        return None, "invalid_record"
    user, revision = item.get("user_id"), item.get("revision")
    event, name, email = item.get("event_id"), item.get("name"), item.get("email")
    if (type(user) is not int or user <= 0 or type(revision) is not int or revision < 0
            or not isinstance(event, str) or not event.strip()
            or not isinstance(name, str) or not name.strip()
            or not isinstance(email, str)):
        return None, "invalid_record"
    email = email.strip().lower()
    if email.count("@") != 1 or not all(email.split("@")) or any(c.isspace() for c in email):
        return None, "invalid_record"
    return {"user_id": user, "revision": revision, "event_id": event,
            "name": name.strip(), "email": email}, None


def database(path):
    """建立持久化表；调用方负责在命令结束时关闭连接。"""
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS cursors(source TEXT PRIMARY KEY, line INTEGER, digest TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, payload TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, revision INTEGER, event TEXT, payload TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS rejected(source TEXT, line INTEGER, reason TEXT, PRIMARY KEY(source,line))")
    db.commit()
    return db


def ingest(db, args):
    """验证已提交前缀后原子推进一行；故障注入只发生在提交完成之后。"""
    lines = Path(args.file).read_bytes().splitlines(keepends=True)
    row = db.execute("SELECT line,digest FROM cursors WHERE source=?", (args.source,)).fetchone()
    count, digest = row if row else (0, hashlib.sha256(b"").hexdigest())
    prefix = b"".join(lines[:count])
    if len(lines) < count or hashlib.sha256(prefix).hexdigest() != digest:
        return 2
    hasher = hashlib.sha256(prefix)
    for processed, raw in enumerate(lines[count:], 1):
        line = count + processed
        item, reason = record(raw)
        hasher.update(raw)
        with db:
            if item is not None:
                payload = json.dumps(item, sort_keys=True, ensure_ascii=False)
                previous = db.execute("SELECT payload FROM events WHERE id=?", (item["event_id"],)).fetchone()
                if previous:
                    if previous[0] != payload:
                        reason = "event_conflict"
                else:
                    db.execute("INSERT INTO events VALUES (?,?)", (item["event_id"], payload))
                    current = db.execute("SELECT revision,event FROM users WHERE id=?", (item["user_id"],)).fetchone()
                    if current is None or (item["revision"], item["event_id"]) > current:
                        db.execute("INSERT OR REPLACE INTO users VALUES (?,?,?,?)",
                                   (item["user_id"], item["revision"], item["event_id"], payload))
            if reason:
                db.execute("INSERT INTO rejected VALUES (?,?,?)", (args.source, line, reason))
            db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?)", (args.source, line, hasher.hexdigest()))
        if args.fail_after == processed:
            return 75
    return 0


def export(db, output):
    """只通过稳定公开格式导出状态，不让验收依赖内部表结构。"""
    result = {
        "users": [json.loads(row[0]) for row in db.execute("SELECT payload FROM users ORDER BY id")],
        "rejected": [{"source": source, "line": line, "reason": reason} for source, line, reason in
                     db.execute("SELECT source,line,reason FROM rejected ORDER BY source,line")],
        "checkpoints": dict(db.execute("SELECT source,line FROM cursors ORDER BY source")),
    }
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def positive(value):
    """故障注入参数的单位为新提交物理行，必须大于零。"""
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def main():
    """两个子命令共享持久化数据库，退出码区分正常、拒绝和故障注入。"""
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    imp = sub.add_parser("import")
    imp.add_argument("--db", required=True)
    imp.add_argument("--source", required=True)
    imp.add_argument("--file", required=True)
    imp.add_argument("--fail-after", type=positive)
    exp = sub.add_parser("export")
    exp.add_argument("--db", required=True)
    exp.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.action == "import" and not args.source.strip():
        return 2
    db = database(args.db)
    try:
        if args.action == "export":
            export(db, args.output)
            return 0
        return ingest(db, args)
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
