"""Per-visitor AI usage quota for the public Trip Agent deployment.

Every expensive AI action (generate / revise) reserves one unit atomically before
the model is called. Units are counted both against the browser's persistent
client id (``X-Trip-Client``) and against a privacy-preserving network fingerprint
(IP + User-Agent), so clearing localStorage or opening a private window does not
reset the allowance. A global circuit breaker protects the owner's API balance
when many different visitors arrive at once.

Windows (Asia/Shanghai):
  * day   – resets every day at ``QUOTA_RESET_HOUR`` (default 12:00 noon)
  * week  – rolling 7 × 24 hours
  * month – rolling 30 × 24 hours

State lives in SQLite outside the repository (``~/.trip-agent/public-quota.sqlite3``
or ``TRIP_AGENT_QUOTA_DB``); no raw IP addresses are stored.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
WEEK_SECONDS = 7 * 24 * 3600
MONTH_SECONDS = 30 * 24 * 3600
RETENTION_SECONDS = 45 * 24 * 3600
COUNTED_ACTIONS = ("generate", "revise")


def _env_int(name: str, default: int, minimum: int = 0, maximum: int = 1_000_000) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


class QuotaManager:
    def __init__(self) -> None:
        default = Path.home() / ".trip-agent" / "public-quota.sqlite3"
        path = Path(os.getenv("TRIP_AGENT_QUOTA_DB") or default).expanduser().resolve()
        if path.suffix.lower() not in (".sqlite", ".sqlite3", ".db"):
            raise ValueError("TRIP_AGENT_QUOTA_DB 必须指向 .sqlite3/.db 文件")
        self.path = path
        self.limits = {
            "day": _env_int("TRIP_AGENT_QUOTA_DAY", 2, 0, 100),
            "week": _env_int("TRIP_AGENT_QUOTA_WEEK", 3, 0, 100),
            "month": _env_int("TRIP_AGENT_QUOTA_MONTH", 5, 0, 100),
        }
        self.global_limits = {
            "day": _env_int("TRIP_AGENT_GLOBAL_DAY", 120, 0, 100_000),
            "week": _env_int("TRIP_AGENT_GLOBAL_WEEK", 350, 0, 100_000),
            "month": _env_int("TRIP_AGENT_GLOBAL_MONTH", 800, 0, 100_000),
        }
        self.reset_hour = _env_int("TRIP_AGENT_QUOTA_RESET_HOUR", 12, 0, 23)
        self.lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    # ---------------- database helpers ----------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _init_db(self) -> None:
        with self.lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS events (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      ts REAL NOT NULL,
                      device TEXT,
                      net TEXT NOT NULL,
                      action TEXT NOT NULL,
                      status TEXT NOT NULL DEFAULT 'pending'
                    );
                    CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
                    CREATE INDEX IF NOT EXISTS idx_events_device ON events(device, ts);
                    CREATE INDEX IF NOT EXISTS idx_events_net ON events(net, ts);
                    CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                    """
                )
                if not conn.execute("SELECT 1 FROM meta WHERE k='salt'").fetchone():
                    conn.execute(
                        "INSERT INTO meta(k, v) VALUES('salt', ?)",
                        (os.getenv("TRIP_AGENT_QUOTA_SALT") or secrets.token_hex(24),),
                    )
                self.salt = conn.execute("SELECT v FROM meta WHERE k='salt'").fetchone()[0]
                conn.commit()
            finally:
                conn.close()

    def net_id(self, ip: str, user_agent: str) -> str:
        """Stable privacy-preserving fingerprint of IP + User-Agent (HMAC-SHA256)."""
        raw = f"trip-net-v1|{ip}|{user_agent}".encode("utf-8", "replace")
        return hmac.new(self.salt.encode(), raw, hashlib.sha256).hexdigest()[:32]

    # ---------------- time windows ----------------
    def _day_reset(self, now: float) -> datetime:
        local = datetime.fromtimestamp(now, TZ)
        reset = local.replace(hour=self.reset_hour, minute=0, second=0, microsecond=0)
        if local >= reset:
            reset += timedelta(days=1)
        return reset

    def _counts(self, rows, device: str | None, net: str, now: float) -> dict:
        reset = self._day_reset(now)
        day_start = (reset - timedelta(days=1)).timestamp()
        week_start = now - WEEK_SECONDS
        month_start = now - MONTH_SECONDS
        personal = {"day": 0, "week": 0, "month": 0}
        global_counts = {"day": 0, "week": 0, "month": 0}
        for ts, row_device, row_net in rows:
            for key, start in (("day", day_start), ("week", week_start), ("month", month_start)):
                if ts >= start:
                    global_counts[key] += 1
                    if (device and row_device == device) or row_net == net:
                        personal[key] += 1
        return personal, global_counts

    def _public(self, personal: dict, global_counts: dict, now: float, device: str | None, net: str) -> dict:
        remaining = {k: max(0, self.limits[k] - personal[k]) for k in self.limits}
        global_remaining = {k: max(0, self.global_limits[k] - global_counts[k]) for k in self.global_limits}
        blocked = None
        for key in ("day", "week", "month"):
            if personal[key] >= self.limits[key]:
                blocked = key
                break
        if blocked is None:
            for key in ("day", "week", "month"):
                if global_counts[key] >= self.global_limits[key]:
                    blocked = "global"
                    break
        reset = self._day_reset(now)
        return {
            "limits": dict(self.limits),
            "used": {k: personal[k] for k in ("day", "week", "month")},
            "remaining": remaining,
            "blocked": blocked,
            "daily_reset_at": reset.isoformat(),
            "daily_reset_in": max(0, int(reset.timestamp() - now)),
            "timezone": "Asia/Shanghai",
            "reset_hour": self.reset_hour,
            "week_window_days": 7,
            "month_window_days": 30,
            "counted_actions": list(COUNTED_ACTIONS),
            "service_open": global_remaining["month"] > 0,
            "identity": {"device": bool(device), "network": bool(net)},
        }

    # ---------------- public API ----------------
    def snapshot(self, device: str | None, net: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self.lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT ts, device, net FROM events WHERE status IN ('pending','used') AND ts >= ?",
                    (now - MONTH_SECONDS,),
                ).fetchall()
            finally:
                conn.close()
        personal, global_counts = self._counts(rows, device, net, now)
        return self._public(personal, global_counts, now, device, net)

    def reserve(self, device: str | None, net: str, action: str, now: float | None = None) -> dict:
        """Atomically check all limits and insert a pending event if allowed."""
        now = time.time() if now is None else now
        with self.lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    "SELECT ts, device, net FROM events WHERE status IN ('pending','used') AND ts >= ?",
                    (now - MONTH_SECONDS,),
                ).fetchall()
                personal, global_counts = self._counts(rows, device, net, now)
                state = self._public(personal, global_counts, now, device, net)
                if state["blocked"] is not None:
                    conn.rollback()
                    return {"ok": False, "reason": state["blocked"], "quota": state}
                cur = conn.execute(
                    "INSERT INTO events(ts, device, net, action, status) VALUES(?,?,?,?, 'pending')",
                    (now, device, net, action),
                )
                event_id = cur.lastrowid
                # opportunistic retention cleanup
                conn.execute("DELETE FROM events WHERE ts < ?", (now - RETENTION_SECONDS,))
                conn.commit()
                personal2, global_counts2 = self._counts(
                    rows + [(now, device, net)], device, net, now
                )
                state2 = self._public(personal2, global_counts2, now, device, net)
                return {"ok": True, "id": event_id, "quota": state2}
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def commit(self, event_id: int | None) -> None:
        if not event_id:
            return
        with self.lock:
            conn = self._connect()
            try:
                conn.execute("UPDATE events SET status='used' WHERE id=? AND status='pending'", (event_id,))
                conn.commit()
            finally:
                conn.close()

    def refund(self, event_id: int | None) -> None:
        if not event_id:
            return
        with self.lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM events WHERE id=? AND status='pending'", (event_id,))
                conn.commit()
            finally:
                conn.close()


def block_message(quota: dict) -> str:
    reason = quota.get("blocked")
    try:
        reset = datetime.fromisoformat(quota.get("daily_reset_at", ""))
        delta = (reset.date() - datetime.now(TZ).date()).days
        when = "今天" if delta == 0 else "明天" if delta == 1 else f"{reset.month} 月 {reset.day} 日"
    except (TypeError, ValueError):
        when = "明天"
    if reason == "day":
        return f"今天的 AI 额度用完了，{when}中午 12:00 之后再来吧。"
    if reason == "week":
        return "这 7 天的 AI 额度用完了，等一周内的早期次数过期后再来。"
    if reason == "month":
        return "这 30 天的 AI 额度用完了，下个月份再来吧。"
    if reason == "global":
        return f"全站的 AI 额度暂时用完了，{when}中午 12:00 后再来。"
    return "AI 额度暂时不可用，请稍后再试。"
