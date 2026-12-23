"""Short SQLite transactions. No connection is shared between HTTP threads."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .profile import valid


class Conflict(Exception):
    """A stale client must not replace a newer preference or resurrect a deleted one."""


class Unavailable(Exception):
    """Displayable failure without a local path or database contents."""


class MemoryStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def transaction(self, *, write=False):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=3)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA secure_delete = ON")
                db.execute(
                    """CREATE TABLE IF NOT EXISTS profiles (
                    owner TEXT PRIMARY KEY, version TEXT NOT NULL, undo_json TEXT)"""
                )
                db.execute(
                    """CREATE TABLE IF NOT EXISTS preferences (
                    owner TEXT NOT NULL REFERENCES profiles(owner), key TEXT NOT NULL,
                    value TEXT NOT NULL, source TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner, key))"""
                )
                with db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
            finally:
                db.close()
        except (OSError, sqlite3.Error, json.JSONDecodeError) as exc:
            raise Unavailable("无法访问本地记忆库，请检查文件位置和权限") from exc

    @staticmethod
    def _read(db, owner):
        row = db.execute("SELECT version FROM profiles WHERE owner=?", (owner,)).fetchone()
        items = {}
        for entry in db.execute(
            "SELECT key, value, source, updated_at FROM preferences WHERE owner=? ORDER BY key", (owner,)
        ):
            item = dict(entry)
            key = item.pop("key")
            if valid(key, item["value"]):
                items[key] = item
        return {"version": row["version"] if row else "0", "items": items}

    def read(self, owner):
        with self.transaction() as db:
            return self._read(db, owner)

    def change(self, owner, version, action, changes=None):
        if not isinstance(version, str) or not version:
            raise ValueError("缺少记忆版本，请重新读取画像")
        with self.transaction(write=True) as db:
            current = self._read(db, owner)
            if current["version"] != version:
                raise Conflict("画像已更新，本次未更改记忆。请刷新画像后重试")
            items = current["items"]
            undo = None
            if action == "undo":
                row = db.execute("SELECT undo_json FROM profiles WHERE owner=?", (owner,)).fetchone()
                if not row or not row["undo_json"]:
                    raise Conflict("这次修改没有可撤销的记忆")
                items.update(json.loads(row["undo_json"]))
            elif action == "clear":
                items = {}
            elif action in ("generate", "revision", "manual"):
                changed = {}
                for key, value in changes.items():
                    if items.get(key, {}).get("value") == value:
                        continue
                    changed[key] = items.get(key)
                    items[key] = (
                        None
                        if value is None
                        else {
                            "value": value,
                            "source": action,
                            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        }
                    )
                if not changed:
                    return current
                if action == "revision":
                    undo = json.dumps(changed, ensure_ascii=False)
            else:
                raise ValueError("不支持的记忆操作")

            # Clearing also rotates the version, even for an empty profile. A slow plan
            # or old preview based on the previous version can no longer write to it.
            db.execute(
                """INSERT INTO profiles(owner,version,undo_json) VALUES (?,?,?)
                ON CONFLICT(owner) DO UPDATE SET version=excluded.version, undo_json=excluded.undo_json""",
                (owner, uuid4().hex, undo),
            )
            db.execute("DELETE FROM preferences WHERE owner=?", (owner,))
            db.executemany(
                "INSERT INTO preferences(owner,key,value,source,updated_at) VALUES (?,?,?,?,?)",
                [
                    (owner, key, item["value"], item["source"], item["updated_at"])
                    for key, item in items.items()
                    if item and valid(key, item["value"])
                ],
            )
            return self._read(db, owner)
