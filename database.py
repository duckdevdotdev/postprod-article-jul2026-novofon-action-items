from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        # WAL уменьшает взаимные блокировки между вебхуком и фоновой retry-задачей.
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def init(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT NOT NULL UNIQUE,
                    client_phone TEXT NOT NULL,
                    manager_extension TEXT NOT NULL,
                    manager_id INTEGER,
                    call_datetime TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    transcript TEXT NOT NULL,
                    contact_id INTEGER,
                    deal_id INTEGER,
                    deal_title TEXT,
                    summary TEXT,
                    extraction_json TEXT,
                    evaluation_json TEXT,
                    severity TEXT,
                    no_action_items INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    manual_check_reason TEXT,
                    timeline_id TEXT,
                    signal_sent INTEGER NOT NULL DEFAULT 0,
                    signal_method TEXT,
                    signal_task_id TEXT,
                    last_error TEXT,
                    analysis_completed_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS action_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT NOT NULL,
                    item_index INTEGER NOT NULL,
                    action_type TEXT NOT NULL,
                    original_title TEXT NOT NULL,
                    crm_title TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    deadline_text TEXT NOT NULL,
                    deadline_at TEXT,
                    deadline_source TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    responsible_id INTEGER NOT NULL,
                    manual_check_reason TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    crm_task_id TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    -- Защита от повторного создания одной и той же задачи при дубле вебхука.
                    UNIQUE(call_id, item_index),
                    FOREIGN KEY(call_id) REFERENCES calls(call_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_calls_status ON calls(status);
                CREATE INDEX IF NOT EXISTS idx_tasks_call_status
                    ON action_tasks(call_id, status);
                """
            )

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with closing(self._connect()) as conn:
            return list(conn.execute(sql, tuple(params)).fetchall())

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with closing(self._connect()) as conn:
            return conn.execute(sql, tuple(params)).fetchone()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        with closing(self._connect()) as conn:
            cursor = conn.execute(sql, tuple(params))
            conn.commit()
            return cursor.rowcount
