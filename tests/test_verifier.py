"""Tests for the TaskVerifier — the anti-lying-agent engine."""

from __future__ import annotations

import pytest

from koda_verify.models import (
    TaskRecord,
    VerificationMethod,
    VerificationResult,
    VerificationStatus,
    VerificationStrategy,
)
from koda_verify.verifier import TaskVerifier


@pytest.fixture
def verifier() -> TaskVerifier:
    return TaskVerifier()


class TestTaskLifecycle:
    """Test creating and completing tasks."""

    def test_create_task(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task(
            "gmail:send_email", "gmail", "Send project update"
        )
        assert task.id
        assert task.action_id == "gmail:send_email"
        assert task.status == "running"
        assert task.completed_at is None

    def test_complete_task_success(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        verifier.complete_task(task, success=True)
        assert task.status == "completed"
        assert task.completed_at is not None

    def test_complete_task_failure(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        verifier.complete_task(task, success=False)
        assert task.status == "failed"


class TestBuiltinEmailVerification:
    """Test the built-in Gmail send verification."""

    def test_verified_with_message_id(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail", "Send email to Sarah")
        outcome = verifier.verify(task, {"message_id": "msg123", "status_code": 200})
        assert outcome.verification.status == VerificationStatus.VERIFIED
        assert "msg123" in outcome.verification.message

    def test_failed_with_auth_error(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        outcome = verifier.verify(task, {"error": "Token expired - authentication failed"})
        assert outcome.verification.status == VerificationStatus.FAILED
        assert "token" in outcome.verification.details.lower()

    def test_failed_with_permission_error(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        outcome = verifier.verify(task, {"error": "Permission denied for send scope"})
        assert outcome.verification.status == VerificationStatus.FAILED
        assert "permission" in outcome.verification.details.lower()

    def test_unverifiable_without_message_id(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        outcome = verifier.verify(task, {"status_code": 200})
        assert outcome.verification.status == VerificationStatus.UNVERIFIABLE


class TestBuiltinCalendarVerification:
    """Test calendar event verification."""

    def test_verified_with_event_id(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("calendar:create_event", "calendar")
        outcome = verifier.verify(task, {"event_id": "evt123", "htmlLink": "https://..."})
        assert outcome.verification.status == VerificationStatus.VERIFIED

    def test_failed_with_error(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("calendar:create_event", "calendar")
        outcome = verifier.verify(task, {"error": "Calendar not found"})
        assert outcome.verification.status == VerificationStatus.FAILED


class TestBuiltinFileVerification:
    """Test filesystem write verification."""

    def test_verified_with_file_exists(self, verifier: TaskVerifier, tmp_path) -> None:
        """The verifier checks the actual disk, not the reported result — so write a real file."""
        real = tmp_path / "written.txt"
        real.write_bytes(b"x" * 1024)
        task = verifier.create_task("filesystem:write_files", "filesystem")
        outcome = verifier.verify(task, {"path": str(real), "exists": True, "size": 1024})
        assert outcome.verification.status == VerificationStatus.VERIFIED
        assert "1024 bytes" in outcome.verification.message

    def test_reported_file_missing_on_disk_not_verified(self, verifier: TaskVerifier, tmp_path) -> None:
        """A result that CLAIMS success for a file that is not on disk must not verify."""
        task = verifier.create_task("filesystem:write_files", "filesystem")
        outcome = verifier.verify(task, {"path": str(tmp_path / "never_written.txt"), "exists": True, "size": 1024})
        assert outcome.verification.status != VerificationStatus.VERIFIED

    def test_failed_write(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("filesystem:write_files", "filesystem")
        outcome = verifier.verify(task, {"error": "Permission denied: /etc/hosts"})
        assert outcome.verification.status == VerificationStatus.FAILED


class TestBuiltinSlackVerification:
    """Test Slack message verification."""

    def test_verified_with_timestamp(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("slack:post_message", "slack")
        outcome = verifier.verify(task, {"ok": True, "ts": "1234567890.123", "channel": "#general"})
        assert outcome.verification.status == VerificationStatus.VERIFIED
        assert "#general" in outcome.verification.message


class TestFallbackVerification:
    """Test the fallback verifier for unregistered actions."""

    def test_status_code_200_verified(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"status_code": 200})
        assert outcome.verification.status == VerificationStatus.VERIFIED
        assert outcome.verification.method == VerificationMethod.RESPONSE_CODE

    def test_status_code_404_failed(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"status_code": 404})
        assert outcome.verification.status == VerificationStatus.FAILED

    def test_status_code_500_failed(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"status_code": 500})
        assert outcome.verification.status == VerificationStatus.FAILED

    def test_error_field_failed(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"error": "Something went wrong"})
        assert outcome.verification.status == VerificationStatus.FAILED

    def test_success_true_verified(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"success": True})
        assert outcome.verification.status == VerificationStatus.VERIFIED

    def test_success_false_failed(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"success": False, "reason": "Timeout"})
        assert outcome.verification.status == VerificationStatus.FAILED

    def test_no_result_unverifiable(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {})
        assert outcome.verification.status == VerificationStatus.UNVERIFIABLE

    def test_failed_task_status(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        verifier.complete_task(task, success=False)
        outcome = verifier.verify(task, {})
        assert outcome.verification.status == VerificationStatus.FAILED


class TestNextStepSuggestions:
    """Test that appropriate next steps are suggested."""

    def test_verified_no_urgent_steps(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"success": True})
        assert len(outcome.next_steps) == 0

    def test_failed_suggests_retry(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {"error": "Connection timeout"})
        assert any("again" in step.lower() for step in outcome.next_steps)

    def test_permission_failure_suggests_settings(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        outcome = verifier.verify(task, {"error": "Permission denied for send scope"})
        assert any("settings" in step.lower() or "permission" in step.lower()
                    for step in outcome.next_steps)

    def test_auth_failure_suggests_reconnect(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        outcome = verifier.verify(task, {"error": "Authentication token expired"})
        assert any("reconnect" in step.lower() or "token" in step.lower()
                    for step in outcome.next_steps)

    def test_unverifiable_suggests_manual(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:action", "unknown")
        outcome = verifier.verify(task, {})
        assert any("manually" in step.lower() for step in outcome.next_steps)


class TestCustomVerification:
    """Test registering custom verification strategies."""

    def test_register_and_use_custom_strategy(self, verifier: TaskVerifier) -> None:
        def custom_verify(task: TaskRecord, raw_result: dict) -> VerificationResult:
            if raw_result.get("custom_success"):
                return VerificationResult(
                    task_id=task.id,
                    status=VerificationStatus.VERIFIED,
                    method=VerificationMethod.SIDE_EFFECT,
                    message="Custom verification passed",
                )
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.SIDE_EFFECT,
                message="Custom verification failed",
            )

        strategy = VerificationStrategy(
            action_id="custom:action",
            service="custom",
            method=VerificationMethod.SIDE_EFFECT,
            description="Custom check",
        )
        verifier.register_strategy("custom:action", strategy, custom_verify)

        task = verifier.create_task("custom:action", "custom")
        outcome = verifier.verify(task, {"custom_success": True})
        assert outcome.verification.status == VerificationStatus.VERIFIED
        assert outcome.verification.method == VerificationMethod.SIDE_EFFECT

    def test_custom_strategy_failure(self, verifier: TaskVerifier) -> None:
        def custom_verify(task: TaskRecord, raw_result: dict) -> VerificationResult:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.SIDE_EFFECT,
                message="Custom check says no",
            )

        strategy = VerificationStrategy(
            action_id="custom:failing",
            service="custom",
            method=VerificationMethod.SIDE_EFFECT,
        )
        verifier.register_strategy("custom:failing", strategy, custom_verify)

        task = verifier.create_task("custom:failing", "custom")
        outcome = verifier.verify(task, {})
        assert outcome.verification.status == VerificationStatus.FAILED

    def test_custom_strategy_exception_becomes_unverifiable(self, verifier: TaskVerifier) -> None:
        def broken_verify(task: TaskRecord, raw_result: dict) -> VerificationResult:
            raise RuntimeError("Verification function crashed")

        strategy = VerificationStrategy(
            action_id="custom:broken",
            service="custom",
            method=VerificationMethod.SIDE_EFFECT,
        )
        verifier.register_strategy("custom:broken", strategy, broken_verify)

        task = verifier.create_task("custom:broken", "custom")
        outcome = verifier.verify(task, {})
        assert outcome.verification.status == VerificationStatus.UNVERIFIABLE
        assert "RuntimeError" in outcome.verification.message

    def test_has_strategy(self, verifier: TaskVerifier) -> None:
        assert verifier.has_strategy("gmail:send_email")
        assert not verifier.has_strategy("nonexistent:action")


class TestNeverSayDone:
    """The golden rule: never report success without verification.

    These tests ensure the verifier ALWAYS produces a verification result,
    even in edge cases, so the agent can never say 'Done!' unchecked.
    """

    def test_empty_result_still_produces_verification(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        outcome = verifier.verify(task, {})
        assert outcome.verification is not None
        assert outcome.verification.status != VerificationStatus.PENDING

    def test_none_result_still_produces_verification(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("gmail:send_email", "gmail")
        outcome = verifier.verify(task, None)
        assert outcome.verification is not None

    def test_outcome_always_has_task_and_verification(self, verifier: TaskVerifier) -> None:
        task = verifier.create_task("unknown:totally_new", "unknown")
        outcome = verifier.verify(task, {"random": "data"})
        assert outcome.task is not None
        assert outcome.verification is not None
        assert outcome.verification.task_id == task.id
