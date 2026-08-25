"""SQLite persistence for task records and verification results.

Stores the complete audit trail of what the agent did and whether
the outcome was verified.  This feeds the Audit Log screen in the UI.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

logger = logging.getLogger("koda_verify.storage")


class VerificationStorage:
    """SQLite backend for task records and verification results."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id              TEXT PRIMARY KEY,
                action_id       TEXT NOT NULL,
                service         TEXT NOT NULL DEFAULT '',
                description     TEXT NOT NULL DEFAULT '',
                input_summary   TEXT NOT NULL DEFAULT '{}',
                started_at      TEXT NOT NULL,
                completed_at    TEXT,
                status          TEXT NOT NULL DEFAULT 'running'
            );

            CREATE TABLE IF NOT EXISTS verification_results (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id         TEXT NOT NULL REFERENCES tasks(id),
                status          TEXT NOT NULL,
                method          TEXT NOT NULL DEFAULT 'none',
                evidence_json   TEXT NOT NULL DEFAULT '{}',
                message         TEXT NOT NULL DEFAULT '',
                details         TEXT,
                verified_at     TEXT NOT NULL,
                UNIQUE(task_id)
            );

            CREATE INDEX IF NOT EXISTS idx_tasks_status
                ON tasks(status);
            CREATE INDEX IF NOT EXISTS idx_tasks_started
                ON tasks(started_at DESC);
            CREATE INDEX IF NOT EXISTS idx_tasks_action
                ON tasks(action_id);
            """
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Task Records
    # ------------------------------------------------------------------

    def save_task(self, task: dict[str, Any]) -> None:
        """Save a task record."""
        self._conn.execute(
            """
            INSERT INTO tasks (id, action_id, service, description, input_summary, started_at, completed_at, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                completed_at = excluded.completed_at,
                status = excluded.status
            """,
            (
                task["id"],
                task["action_id"],
                task.get("service", ""),
                task.get("description", ""),
                json.dumps(task.get("input_summary", {})),
                task["started_at"],
                task.get("completed_at"),
                task.get("status", "running"),
            ),
        )
        self._conn.commit()

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        """Get a task by ID."""
        cursor = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
        row = cursor.fetchone()
        if row is None:
            return None
        result = dict(row)
        result["input_summary"] = json.loads(result.get("input_summary", "{}"))
        return result

    def get_recent_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        """Get recent tasks ordered by start time."""
        cursor = self._conn.execute(
            "SELECT * FROM tasks ORDER BY started_at DESC LIMIT ?", (limit,)
        )
        rows = [dict(row) for row in cursor.fetchall()]
        for row in rows:
            row["input_summary"] = json.loads(row.get("input_summary", "{}"))
        return rows

    def get_tasks_by_status(self, status: str) -> list[dict[str, Any]]:
        """Get tasks by status."""
        cursor = self._conn.execute(
            "SELECT * FROM tasks WHERE status = ? ORDER BY started_at DESC",
            (status,),
        )
        rows = [dict(row) for row in cursor.fetchall()]
        for row in rows:
            row["input_summary"] = json.loads(row.get("input_summary", "{}"))
        return rows

    # ------------------------------------------------------------------
    # Verification Results
    # ------------------------------------------------------------------

    def save_verification(self, result: dict[str, Any]) -> None:
        """Save a verification result."""
        self._conn.execute(
            """
            INSERT INTO verification_results (task_id, status, method, evidence_json, message, details, verified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                status = excluded.status,
                method = excluded.method,
                evidence_json = excluded.evidence_json,
                message = excluded.message,
                details = excluded.details,
                verified_at = excluded.verified_at
            """,
            (
                result["task_id"],
                result["status"],
                result.get("method", "none"),
                json.dumps(result.get("evidence", {})),
                result.get("message", ""),
                result.get("details"),
                result["verified_at"],
            ),
        )
        self._conn.commit()

    def get_verification(self, task_id: str) -> dict[str, Any] | None:
        """Get the verification result for a task."""
        cursor = self._conn.execute(
            "SELECT * FROM verification_results WHERE task_id = ?", (task_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        result = dict(row)
        result["evidence"] = json.loads(result.pop("evidence_json", "{}"))
        return result

    # ------------------------------------------------------------------
    # Combined Queries (for the Audit Log UI)
    # ------------------------------------------------------------------

    def get_task_with_verification(self, task_id: str) -> dict[str, Any] | None:
        """Get a task with its verification result."""
        task = self.get_task(task_id)
        if task is None:
            return None
        verification = self.get_verification(task_id)
        return {"task": task, "verification": verification}

    def get_recent_outcomes(self, limit: int = 50) -> list[dict[str, Any]]:
        """Get recent task outcomes (task + verification) for the audit log."""
        cursor = self._conn.execute(
            """
            SELECT
                t.*,
                v.status AS v_status,
                v.method AS v_method,
                v.evidence_json AS v_evidence_json,
                v.message AS v_message,
                v.details AS v_details,
                v.verified_at AS v_verified_at
            FROM tasks t
            LEFT JOIN verification_results v ON t.id = v.task_id
            ORDER BY t.started_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        results = []
        for row in cursor.fetchall():
            row_dict = dict(row)
            task = {
                "id": row_dict["id"],
                "action_id": row_dict["action_id"],
                "service": row_dict["service"],
                "description": row_dict["description"],
                "input_summary": json.loads(row_dict.get("input_summary", "{}")),
                "started_at": row_dict["started_at"],
                "completed_at": row_dict["completed_at"],
                "status": row_dict["status"],
            }
            verification = None
            if row_dict.get("v_status"):
                verification = {
                    "task_id": row_dict["id"],
                    "status": row_dict["v_status"],
                    "method": row_dict["v_method"],
                    "evidence": json.loads(row_dict.get("v_evidence_json", "{}")),
                    "message": row_dict["v_message"],
                    "details": row_dict["v_details"],
                    "verified_at": row_dict["v_verified_at"],
                }
            results.append({"task": task, "verification": verification})
        return results

    def get_stats(self) -> dict[str, Any]:
        """Get verification statistics for the dashboard."""
        cursor = self._conn.execute(
            """
            SELECT
                COALESCE(COUNT(*), 0) as total_tasks,
                COALESCE(SUM(CASE WHEN t.status = 'completed' THEN 1 ELSE 0 END), 0) as completed,
                COALESCE(SUM(CASE WHEN t.status = 'failed' THEN 1 ELSE 0 END), 0) as failed,
                COALESCE(SUM(CASE WHEN v.status = 'verified' THEN 1 ELSE 0 END), 0) as verified,
                COALESCE(SUM(CASE WHEN v.status = 'partial' THEN 1 ELSE 0 END), 0) as partial,
                COALESCE(SUM(CASE WHEN v.status = 'failed' THEN 1 ELSE 0 END), 0) as v_failed,
                COALESCE(SUM(CASE WHEN v.status = 'unverifiable' THEN 1 ELSE 0 END), 0) as unverifiable
            FROM tasks t
            LEFT JOIN verification_results v ON t.id = v.task_id
            """
        )
        row = cursor.fetchone()
        stats = dict(row) if row else {}
        total = stats.get("total_tasks", 0) or 0
        verified = stats.get("verified", 0) or 0
        stats["success_rate"] = round(verified / total * 100, 1) if total > 0 else 0.0
        return stats
