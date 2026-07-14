from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  requested_date TEXT NOT NULL,
  requested_title TEXT NOT NULL,
  normalized_title TEXT NOT NULL,
  version INTEGER NOT NULL,
  status TEXT NOT NULL,
  stage TEXT NOT NULL,
  progress INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  summary TEXT,
  markdown_path TEXT,
  json_path TEXT,
  candidates_json TEXT NOT NULL DEFAULT '[]',
  workflow_stage TEXT NOT NULL DEFAULT 'research',
  video_status TEXT NOT NULL DEFAULT 'not_started',
  video_progress INTEGER NOT NULL DEFAULT 0,
  video_error TEXT,
  video_plan_path TEXT,
  video_script_mode TEXT,
  video_path TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_lookup
ON tasks(requested_date, normalized_title, status, version);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as con:
            con.executescript(SCHEMA)
            self._migrate(con)

    @staticmethod
    def _migrate(con: sqlite3.Connection) -> None:
        """Add workflow columns to databases created by earlier versions."""
        existing = {row[1] for row in con.execute("PRAGMA table_info(tasks)")}
        columns = {
            "workflow_stage": "TEXT NOT NULL DEFAULT 'research'",
            "video_status": "TEXT NOT NULL DEFAULT 'not_started'",
            "video_progress": "INTEGER NOT NULL DEFAULT 0",
            "video_error": "TEXT",
            "video_plan_path": "TEXT",
            "video_script_mode": "TEXT",
            "video_path": "TEXT",
        }
        for name, definition in columns.items():
            if name not in existing:
                con.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    def create(self, task_id: str, requested_date: str, title: str, normalized: str) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as con:
            row = con.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM tasks WHERE requested_date=? AND normalized_title=?",
                (requested_date, normalized),
            ).fetchone()
            version = int(row["v"]) + 1
            con.execute(
                "INSERT INTO tasks(id,requested_date,requested_title,normalized_title,version,status,stage,progress,created_at,updated_at) VALUES(?,?,?,?,?,'queued','queued',0,?,?)",
                (task_id, requested_date, title, normalized, version, now, now),
            )
        return version

    def update(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "status", "stage", "progress", "error", "summary", "markdown_path", "json_path", "candidates_json",
            "workflow_stage", "video_status", "video_progress", "video_error", "video_plan_path",
            "video_script_mode", "video_path",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Unsupported task fields: {unknown}")
        fields["updated_at"] = datetime.now(timezone.utc).isoformat()
        sql = ",".join(f"{key}=?" for key in fields)
        with self.connect() as con:
            con.execute(f"UPDATE tasks SET {sql} WHERE id=?", (*fields.values(), task_id))

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self._row(row)

    def reusable(self, requested_date: str, normalized: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute(
                "SELECT * FROM tasks WHERE requested_date=? AND normalized_title=? AND status='completed' ORDER BY version DESC LIMIT 1",
                (requested_date, normalized),
            ).fetchone()
        return self._row(row)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = min(100, max(1, int(limit)))
        with self.connect() as con:
            rows = con.execute(
                "SELECT * FROM tasks WHERE status!='cleaned' ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row(row) for row in rows if row is not None]

    def all_tasks(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = con.execute("SELECT * FROM tasks").fetchall()
        return [self._row(row) for row in rows if row is not None]

    def mark_cleaned(self, task_ids: set[str]) -> None:
        for task_id in task_ids:
            self.update(
                task_id,
                status="cleaned",
                stage="cleaned",
                progress=100,
                error=None,
                markdown_path=None,
                json_path=None,
                workflow_stage="cleaned",
                video_status="not_started",
                video_progress=0,
                video_error=None,
                video_plan_path=None,
                video_script_mode=None,
                video_path=None,
            )

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        result["candidates"] = json.loads(result.pop("candidates_json", "[]"))
        return result
