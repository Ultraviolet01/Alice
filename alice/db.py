"""SQLite storage: users, their profile (memory), chat history and seen jobs."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_key TEXT PRIMARY KEY,          -- e.g. "telegram:12345" or "whatsapp:23480..."
    channel TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'new',  -- new | onboarding | ready | practice
    onboarding_step INTEGER NOT NULL DEFAULT 0,
    profile TEXT NOT NULL DEFAULT '{}', -- JSON: everything Alice remembers about the user
    generated_profile TEXT NOT NULL DEFAULT '', -- the tailored profile text
    daily_time TEXT,                    -- "HH:MM" in the user's timezone, NULL = off
    timezone TEXT,
    last_daily_date TEXT,               -- YYYY-MM-DD (user's timezone) of the last digest
    last_inbound_at REAL,               -- unix time of the user's last message (WhatsApp 24h window)
    last_results TEXT NOT NULL DEFAULT '[]', -- JSON list of the last jobs shown, for "proposal 2"
    practice TEXT NOT NULL DEFAULT '{}',     -- JSON: current practice session
    followups TEXT NOT NULL DEFAULT '{}',    -- JSON: what Alice will check in about, and what it asked
    last_checkin_date TEXT,             -- YYYY-MM-DD (user's timezone) of the last check-in question
    pending TEXT NOT NULL DEFAULT '{}',      -- JSON: a cold email waiting on the startup's website or a portfolio link
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_key TEXT NOT NULL,
    role TEXT NOT NULL,       -- user | assistant
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_key, id);
CREATE TABLE IF NOT EXISTS seen_jobs (
    user_key TEXT NOT NULL,
    job_id TEXT NOT NULL,
    seen_at REAL NOT NULL,
    PRIMARY KEY (user_key, job_id)
);
-- Incoming WhatsApp message ids, so a webhook Meta delivers again (even after a
-- restart) is answered once. Pruned after a week, when Meta stops retrying.
-- Jobs the user told Alice they applied to.
CREATE TABLE IF NOT EXISTS applications (
    user_key TEXT NOT NULL,
    job_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    applied_at REAL NOT NULL,
    PRIMARY KEY (user_key, job_id)
);
CREATE TABLE IF NOT EXISTS processed_messages (
    message_id TEXT PRIMARY KEY,
    seen_at REAL NOT NULL
);
"""

JSON_FIELDS = {"profile", "last_results", "practice", "followups", "pending"}

# Columns added after the first release: added to an existing database on start-up.
NEW_USER_COLUMNS = {
    "followups": "TEXT NOT NULL DEFAULT '{}'",
    "last_checkin_date": "TEXT",
    "pending": "TEXT NOT NULL DEFAULT '{}'",
}


class DB:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            have = {row[1] for row in self._conn.execute("PRAGMA table_info(users)")}
            for name, ddl in NEW_USER_COLUMNS.items():
                if name not in have:
                    self._conn.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- users -------------------------------------------------------------
    def get_or_create_user(self, channel: str, chat_id: str) -> dict[str, Any]:
        key = f"{channel}:{chat_id}"
        user = self.get_user(key)
        if user:
            return user
        with self._lock:
            self._conn.execute(
                "INSERT INTO users (user_key, channel, chat_id, created_at) VALUES (?, ?, ?, ?)",
                (key, channel, str(chat_id), time.time()),
            )
            self._conn.commit()
        return self.get_user(key)  # type: ignore[return-value]

    def get_user(self, user_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE user_key = ?", (user_key,)).fetchone()
        return self._decode(row) if row else None

    def all_users_with_daily(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM users WHERE daily_time IS NOT NULL").fetchall()
        return [self._decode(r) for r in rows]

    def users_with_followups(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM users WHERE followups NOT IN ('{}', '')").fetchall()
        return [self._decode(r) for r in rows]

    def update_user(self, user_key: str, **fields: Any) -> None:
        if not fields:
            return
        cols, vals = [], []
        for k, v in fields.items():
            cols.append(f"{k} = ?")
            vals.append(json.dumps(v) if k in JSON_FIELDS else v)
        vals.append(user_key)
        with self._lock:
            self._conn.execute(f"UPDATE users SET {', '.join(cols)} WHERE user_key = ?", vals)
            self._conn.commit()

    def delete_user(self, user_key: str) -> None:
        with self._lock:
            for table in ("users", "messages", "seen_jobs", "applications"):
                self._conn.execute(f"DELETE FROM {table} WHERE user_key = ?", (user_key,))
            self._conn.commit()

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for k in JSON_FIELDS:
            try:
                d[k] = json.loads(d[k]) if d.get(k) else ({} if k != "last_results" else [])
            except json.JSONDecodeError:
                d[k] = {} if k != "last_results" else []
        return d

    # ---- chat history -----------------------------------------------------
    def add_message(self, user_key: str, role: str, content: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO messages (user_key, role, content, created_at) VALUES (?, ?, ?, ?)",
                (user_key, role, content[:4000], time.time()),
            )
            self._conn.commit()

    def recent_messages(self, user_key: str, limit: int = 12) -> list[dict[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content FROM messages WHERE user_key = ? ORDER BY id DESC LIMIT ?",
                (user_key, limit),
            ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def prune_messages(self, older_than_days: int, now: float | None = None) -> int:
        cutoff = (now or time.time()) - older_than_days * 86400
        with self._lock:
            cur = self._conn.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
            self._conn.commit()
        return cur.rowcount

    def message_count(self, user_key: str) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM messages WHERE user_key = ?", (user_key,)).fetchone()[0]

    # ---- incoming message ids ------------------------------------------------
    def claim_message(self, message_id: str, now: float | None = None) -> bool:
        """Record an incoming message id. True the first time, False if it was already handled."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO processed_messages (message_id, seen_at) VALUES (?, ?)",
                (message_id, now if now is not None else time.time()),
            )
            self._conn.commit()
        return cur.rowcount == 1

    def prune_processed(self, older_than_days: int = 7, now: float | None = None) -> int:
        cutoff = (now if now is not None else time.time()) - older_than_days * 86400
        with self._lock:
            cur = self._conn.execute("DELETE FROM processed_messages WHERE seen_at < ?", (cutoff,))
            self._conn.commit()
        return cur.rowcount

    # ---- seen jobs ----------------------------------------------------------
    def seen_job_ids(self, user_key: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT job_id FROM seen_jobs WHERE user_key = ?", (user_key,)).fetchall()
        return {r["job_id"] for r in rows}

    def mark_jobs_seen(self, user_key: str, job_ids: list[str]) -> None:
        now = time.time()
        with self._lock:
            self._conn.executemany(
                "INSERT OR IGNORE INTO seen_jobs (user_key, job_id, seen_at) VALUES (?, ?, ?)",
                [(user_key, j, now) for j in job_ids],
            )
            self._conn.commit()

    # ---- applications -----------------------------------------------------
    def add_application(self, user_key: str, job: dict[str, Any], now: float | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO applications (user_key, job_id, title, company, url, applied_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_key, str(job.get("id") or job.get("url") or job.get("title")), job.get("title") or "",
                 job.get("company") or "", job.get("url") or "", now if now is not None else time.time()),
            )
            self._conn.commit()

    def applications(self, user_key: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT job_id, title, company, url, applied_at FROM applications WHERE user_key = ? "
                "ORDER BY applied_at DESC", (user_key,)).fetchall()
        return [dict(r) for r in rows]
