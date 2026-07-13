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
        allowed = {"status", "stage", "progress", "error", "summary", "markdown_path", "json_path", "candidates_json"}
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

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        result["candidates"] = json.loads(result.pop("candidates_json", "[]"))
        return result

