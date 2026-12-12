from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


class StoreError(Exception):
    pass


class TaskStore:
    """SQLite persistence also protects quotas/idempotency across MCP processes."""

    def __init__(self, output_dir: Path, quota_offset_hours: int = 8):
        self.root = output_dir.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "tasks.sqlite3"
        self.quota_timezone = timezone(timedelta(hours=quota_offset_hours))
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL,
                quota_day TEXT NOT NULL,
                image_count INTEGER NOT NULL,
                body TEXT NOT NULL
            )""")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def reserve(self, request: dict[str, Any], idempotency_key: str,
                daily_limit: int) -> tuple[dict[str, Any], bool]:
        fingerprint = hashlib.sha256(
            json.dumps(request, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        day = datetime.now(self.quota_timezone).date().isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT fingerprint, body FROM tasks WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise StoreError("同一 idempotency_key 不可用于不同的出图参数。")
                return json.loads(row[1]), False
            total = db.execute(
                "SELECT COALESCE(SUM(image_count), 0) FROM tasks WHERE quota_day = ?", (day,)
            ).fetchone()[0]
            if total + request["n"] > daily_limit:
                raise StoreError("达到本地每日出图额度；未调用上游 API。")
            task = {
                "task_id": uuid.uuid4().hex, "status": "submitting", "mode": request["mode"],
                "model": request["model"], "created_at": now, "updated_at": now,
                "provider_task_id": None, "images": [], "message": "正在提交。",
                "request": request,
            }
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)", (
                task["task_id"], idempotency_key, fingerprint, day, request["n"],
                json.dumps(task, ensure_ascii=False),
            ))
            return task, True

    def get(self, task_id: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT body FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise StoreError("找不到任务。请使用本服务返回的 task_id。")
        return json.loads(row[0])

    def save(self, task: dict[str, Any]) -> None:
        task["updated_at"] = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("UPDATE tasks SET body = ? WHERE id = ?", (
                json.dumps(task, ensure_ascii=False), task["task_id"],
            ))

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT body FROM tasks ORDER BY rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(row[0]) for row in rows]


def public_task(task: dict[str, Any]) -> dict[str, Any]:
    # Do not send saved prompts, auth config, provider response bodies or secrets to the model.
    return {key: value for key, value in task.items() if key not in {"request", "pending_artifacts"}}

