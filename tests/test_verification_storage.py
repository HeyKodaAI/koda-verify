"""Tests for the verification storage backend."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from koda_verify.storage import VerificationStorage


@pytest.fixture
def storage(tmp_path) -> VerificationStorage:
    return VerificationStorage(str(tmp_path / "verification.db"))


def _make_task(task_id: str = "task-1", action_id: str = "gmail:send_email") -> dict:
    return {
        "id": task_id,
        "action_id": action_id,
        "service": "gmail",
        "description": "Test task",
        "input_summary": {"to": "sarah@example.com"},
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "completed",
    }


def _make_verification(task_id: str = "task-1") -> dict:
    return {
        "task_id": task_id,
        "status": "verified",
        "method": "api_query",
        "evidence": {"message_id": "msg123"},
        "message": "Email sent successfully",
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }


class TestTaskStorage:
    """Test task CRUD."""

    def test_save_and_get(self, storage: VerificationStorage) -> None:
        task = _make_task()
        storage.save_task(task)
        result = storage.get_task("task-1")
        assert result is not None
        assert result["action_id"] == "gmail:send_email"

    def test_get_nonexistent(self, storage: VerificationStorage) -> None:
        assert storage.get_task("nonexistent") is None

    def test_update_task(self, storage: VerificationStorage) -> None:
        task = _make_task()
        task["status"] = "running"
        storage.save_task(task)

        task["status"] = "completed"
        task["completed_at"] = datetime.now(timezone.utc).isoformat()
        storage.save_task(task)

        result = storage.get_task("task-1")
        assert result["status"] == "completed"

    def test_recent_tasks(self, storage: VerificationStorage) -> None:
        for i in range(5):
            storage.save_task(_make_task(f"task-{i}", "gmail:send_email"))
        tasks = storage.get_recent_tasks(limit=3)
        assert len(tasks) == 3

    def test_tasks_by_status(self, storage: VerificationStorage) -> None:
        t1 = _make_task("t1")
        t1["status"] = "completed"
        t2 = _make_task("t2")
        t2["status"] = "failed"
        t3 = _make_task("t3")
        t3["status"] = "completed"
        storage.save_task(t1)
        storage.save_task(t2)
        storage.save_task(t3)

        completed = storage.get_tasks_by_status("completed")
        assert len(completed) == 2
        failed = storage.get_tasks_by_status("failed")
        assert len(failed) == 1


class TestVerificationStorage:
    """Test verification result persistence."""

    def test_save_and_get(self, storage: VerificationStorage) -> None:
        storage.save_task(_make_task())
        storage.save_verification(_make_verification())
        result = storage.get_verification("task-1")
        assert result is not None
        assert result["status"] == "verified"
        assert result["evidence"]["message_id"] == "msg123"

    def test_get_nonexistent(self, storage: VerificationStorage) -> None:
        assert storage.get_verification("nonexistent") is None

    def test_upsert_verification(self, storage: VerificationStorage) -> None:
        storage.save_task(_make_task())
        v = _make_verification()
        v["status"] = "pending"
        storage.save_verification(v)

        v["status"] = "verified"
        storage.save_verification(v)

        result = storage.get_verification("task-1")
        assert result["status"] == "verified"


class TestCombinedQueries:
    """Test the audit-log style combined queries."""

    def test_task_with_verification(self, storage: VerificationStorage) -> None:
        storage.save_task(_make_task())
        storage.save_verification(_make_verification())
        result = storage.get_task_with_verification("task-1")
        assert result["task"]["action_id"] == "gmail:send_email"
        assert result["verification"]["status"] == "verified"

    def test_task_without_verification(self, storage: VerificationStorage) -> None:
        storage.save_task(_make_task())
        result = storage.get_task_with_verification("task-1")
        assert result["task"] is not None
        assert result["verification"] is None

    def test_recent_outcomes(self, storage: VerificationStorage) -> None:
        for i in range(3):
            storage.save_task(_make_task(f"task-{i}"))
            storage.save_verification(_make_verification(f"task-{i}"))

        # One task without verification
        storage.save_task(_make_task("task-no-verify"))

        outcomes = storage.get_recent_outcomes()
        assert len(outcomes) == 4
        verified_count = sum(1 for o in outcomes if o["verification"] is not None)
        assert verified_count == 3

    def test_stats(self, storage: VerificationStorage) -> None:
        # 2 completed+verified, 1 failed
        t1 = _make_task("t1")
        t1["status"] = "completed"
        storage.save_task(t1)
        storage.save_verification({
            **_make_verification("t1"),
            "status": "verified",
        })

        t2 = _make_task("t2")
        t2["status"] = "completed"
        storage.save_task(t2)
        storage.save_verification({
            **_make_verification("t2"),
            "status": "verified",
        })

        t3 = _make_task("t3")
        t3["status"] = "failed"
        storage.save_task(t3)
        storage.save_verification({
            **_make_verification("t3"),
            "status": "failed",
        })

        stats = storage.get_stats()
        assert stats["total_tasks"] == 3
        assert stats["completed"] == 2
        assert stats["failed"] == 1
        assert stats["verified"] == 2
        assert stats["success_rate"] == pytest.approx(66.7, abs=0.1)
