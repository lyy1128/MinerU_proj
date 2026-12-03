from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    batch_id        TEXT,
    remote_task_id  TEXT,
    provider        TEXT NOT NULL,
    file_name       TEXT NOT NULL,
    stored_path     TEXT,
    size            INTEGER NOT NULL DEFAULT 0,
    data_id         TEXT,
    model_version   TEXT,
    state           TEXT NOT NULL,
    full_zip_url    TEXT,
    markdown_url    TEXT,
    err_msg         TEXT,
    extracted_pages INTEGER,
    total_pages     INTEGER,
    group_id        TEXT,
    part            INTEGER,
    parts_total     INTEGER,
    page_start      INTEGER,
    page_end        INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ragflow_pushes (
    id          TEXT PRIMARY KEY,
    task_id     TEXT,
    group_id    TEXT,
    dataset_id  TEXT NOT NULL,
    document_id TEXT,
    file_name   TEXT NOT NULL,
    state       TEXT NOT NULL,
    message     TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_tasks_batch ON tasks(batch_id);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
CREATE INDEX IF NOT EXISTS idx_tasks_group ON tasks(group_id);
CREATE INDEX IF NOT EXISTS idx_pushes_group ON ragflow_pushes(group_id);
CREATE INDEX IF NOT EXISTS idx_pushes_task ON ragflow_pushes(task_id);
"""

EXTRA_COLUMNS = {
    "group_id": "TEXT",
    "part": "INTEGER",
    "parts_total": "INTEGER",
    "page_start": "INTEGER",
    "page_end": "INTEGER",
}

TERMINAL_STATES = {"done", "failed"}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Tiny SQLite repository. All access is serialized by a lock."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    def init(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA)
            # Migrate databases created before the PDF-splitting columns existed.
            existing = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(tasks)").fetchall()
            }
            for name, column_type in EXTRA_COLUMNS.items():
                if name not in existing:
                    self._conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {column_type}")
            self._conn.executescript(INDEXES)
            self._conn.commit()

    # ---- writes ---------------------------------------------------------
    def insert_task(self, task: dict[str, Any]) -> dict[str, Any]:
        fields = {
            "batch_id": None,
            "remote_task_id": None,
            "stored_path": None,
            "size": 0,
            "data_id": None,
            "model_version": None,
            "state": "submitted",
            "full_zip_url": None,
            "markdown_url": None,
            "err_msg": None,
            "extracted_pages": None,
            "total_pages": None,
            "group_id": None,
            "part": None,
            "parts_total": None,
            "page_start": None,
            "page_end": None,
        }
        fields.update(task)
        fields.setdefault("created_at", utcnow())
        fields.setdefault("updated_at", fields["created_at"])
        columns = [
            "id", "batch_id", "remote_task_id", "provider", "file_name", "stored_path",
            "size", "data_id", "model_version", "state", "full_zip_url", "markdown_url",
            "err_msg", "extracted_pages", "total_pages", "group_id", "part", "parts_total",
            "page_start", "page_end", "created_at", "updated_at",
        ]
        values = [fields.get(column) for column in columns]
        placeholders = ", ".join("?" for _ in columns)
        with self._lock:
            self._conn.execute(
                f"INSERT INTO tasks ({', '.join(columns)}) VALUES ({placeholders})", values
            )
            self._conn.commit()
        return self.get_task(fields["id"])  # type: ignore[return-value]

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = utcnow()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values()) + [task_id]
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", values)
            self._conn.commit()

    def delete_task(self, task_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            self._conn.commit()

    # ---- reads ----------------------------------------------------------
    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list_tasks(self, limit: int = 50, state: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM tasks"
        params: list[Any] = []
        if state:
            query += " WHERE state = ?"
            params.append(state)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def active_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE state NOT IN (?, ?)", tuple(TERMINAL_STATES)
            ).fetchall()
        return [dict(row) for row in rows]

    def tasks_by_group(self, group_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE group_id = ? ORDER BY part ASC", (group_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    # ---- RAGFlow pushes -------------------------------------------------
    def insert_push(self, push: dict[str, Any]) -> dict[str, Any]:
        fields = {
            "id": uuid.uuid4().hex,
            "task_id": None,
            "group_id": None,
            "document_id": None,
            "state": "uploaded",
            "message": None,
        }
        fields.update(push)
        now = utcnow()
        fields.setdefault("created_at", now)
        fields.setdefault("updated_at", fields["created_at"])
        columns = [
            "id", "task_id", "group_id", "dataset_id", "document_id",
            "file_name", "state", "message", "created_at", "updated_at",
        ]
        with self._lock:
            self._conn.execute(
                f"INSERT INTO ragflow_pushes ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                [fields.get(column) for column in columns],
            )
            self._conn.commit()
        return self.get_push(fields["id"])  # type: ignore[return-value]

    def update_push(self, push_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = utcnow()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE ragflow_pushes SET {assignments} WHERE id = ?",
                list(fields.values()) + [push_id],
            )
            self._conn.commit()

    def get_push(self, push_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ragflow_pushes WHERE id = ?", (push_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_pushes(
        self, group_id: str | None = None, task_id: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM ragflow_pushes"
        clauses: list[str] = []
        params: list[Any] = []
        if group_id:
            clauses.append("group_id = ?")
            params.append(group_id)
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
