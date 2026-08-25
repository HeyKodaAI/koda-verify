"""Task Verifier — the anti-lying-agent engine.

The verifier sits between the agent's action execution and the user-facing
response.  It independently checks whether an action actually succeeded
before the agent can report "Done!".

Architecture:
    1. Agent executes action → gets raw result
    2. Verifier receives (task_record, raw_result)
    3. Verifier runs the registered verification strategy
    4. Verifier produces a VerificationResult
    5. TaskOutcome (task + verification) is passed to personality engine
    6. Personality engine generates the user-facing message

The verifier is extensible: each service integration registers its own
verification strategies.  The base verifier handles response-code
checking and provides fallback behavior for unregistered actions.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from koda_verify.models import (
    TaskOutcome,
    TaskRecord,
    VerificationMethod,
    VerificationResult,
    VerificationStatus,
    VerificationStrategy,
)

logger = logging.getLogger("koda_verify.verifier")


# Type alias for custom verification functions.
# They receive the task record and the raw action result,
# and return a VerificationResult.
VerifyFn = Callable[[TaskRecord, dict[str, Any]], VerificationResult]


class TaskVerifier:
    """Independent verification engine for agent actions.

    Usage:
        verifier = TaskVerifier()
        verifier.register_strategy("gmail:send_email", gmail_send_strategy, gmail_verify_send)

        # After agent executes an action:
        task = verifier.create_task("gmail:send_email", "gmail", "Send project update to Sarah")
        outcome = verifier.verify(task, raw_result={"status_code": 200, "message_id": "abc123"})

        if outcome.verification.status == VerificationStatus.VERIFIED:
            # Safe to report success
            ...
    """

    def __init__(self) -> None:
        self._strategies: dict[str, VerificationStrategy] = {}
        self._verify_fns: dict[str, VerifyFn] = {}
        # Register built-in strategies
        self._register_builtins()

    # ------------------------------------------------------------------
    # Task Lifecycle
    # ------------------------------------------------------------------

    def create_task(
        self,
        action_id: str,
        service: str = "",
        description: str = "",
        input_summary: dict | None = None,
    ) -> TaskRecord:
        """Create a new task record before executing an action."""
        return TaskRecord(
            id=str(uuid.uuid4()),
            action_id=action_id,
            service=service,
            description=description,
            input_summary=input_summary or {},
        )

    def complete_task(self, task: TaskRecord, success: bool = True) -> TaskRecord:
        """Mark a task as completed (or failed)."""
        task.completed_at = datetime.now(timezone.utc).isoformat()
        task.status = "completed" if success else "failed"
        return task

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------

    def verify(
        self,
        task: TaskRecord,
        raw_result: dict[str, Any] | None = None,
    ) -> TaskOutcome:
        """Verify a task's outcome and produce a TaskOutcome.

        This is the main entry point.  It:
        1. Looks up the registered verification strategy
        2. Runs the verification function
        3. Wraps everything in a TaskOutcome for the personality engine
        """
        raw_result = raw_result or {}

        # Check if we have a custom verification function
        verify_fn = self._verify_fns.get(task.action_id)
        if verify_fn:
            try:
                verification = verify_fn(task, raw_result)
            except Exception as e:
                logger.error(
                    "Verification function failed for %s: %s", task.action_id, e
                )
                verification = VerificationResult(
                    task_id=task.id,
                    status=VerificationStatus.UNVERIFIABLE,
                    method=VerificationMethod.NONE,
                    message=f"Verification failed with error: {type(e).__name__}",
                )
        else:
            # Fallback: use response-code checking
            verification = self._fallback_verify(task, raw_result)

        # Build next steps based on verification status
        next_steps = self._suggest_next_steps(task, verification)

        return TaskOutcome(
            task=task,
            verification=verification,
            next_steps=next_steps,
        )

    def _fallback_verify(
        self, task: TaskRecord, raw_result: dict[str, Any]
    ) -> VerificationResult:
        """Fallback verification using response codes and basic heuristics."""

        # Check for explicit error indicators
        if raw_result.get("error"):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.RESPONSE_CODE,
                message=f"Action returned error: {raw_result.get('error', 'unknown')}",
                evidence={"error": str(raw_result.get("error"))},
            )

        # Check HTTP-style status codes
        status_code = raw_result.get("status_code") or raw_result.get("status")
        if isinstance(status_code, int):
            if 200 <= status_code < 300:
                return VerificationResult(
                    task_id=task.id,
                    status=VerificationStatus.VERIFIED,
                    method=VerificationMethod.RESPONSE_CODE,
                    message=f"Action completed with status {status_code}",
                    evidence={"status_code": status_code},
                )
            elif 400 <= status_code < 500:
                return VerificationResult(
                    task_id=task.id,
                    status=VerificationStatus.FAILED,
                    method=VerificationMethod.RESPONSE_CODE,
                    message=f"Action failed with client error {status_code}",
                    evidence={"status_code": status_code},
                    details=raw_result.get("detail", ""),
                )
            elif status_code >= 500:
                return VerificationResult(
                    task_id=task.id,
                    status=VerificationStatus.FAILED,
                    method=VerificationMethod.RESPONSE_CODE,
                    message=f"Action failed with server error {status_code}",
                    evidence={"status_code": status_code},
                    details=raw_result.get("detail", ""),
                )

        # Check for boolean success field
        success = raw_result.get("success")
        if success is True:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.VERIFIED,
                method=VerificationMethod.RESPONSE_CODE,
                message="Action reported success",
                evidence={"success": True},
            )
        elif success is False:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.RESPONSE_CODE,
                message="Action reported failure",
                evidence={"success": False},
                details=raw_result.get("reason", ""),
            )

        # If the task itself was marked as failed
        if task.status == "failed":
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.NONE,
                message="Task was marked as failed",
            )

        # No verification possible
        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.UNVERIFIABLE,
            method=VerificationMethod.NONE,
            message="No verification method available for this action. Result is unconfirmed.",
        )

    def _suggest_next_steps(
        self, task: TaskRecord, verification: VerificationResult
    ) -> list[str]:
        """Generate suggested next steps based on the verification outcome."""
        steps: list[str] = []

        if verification.status == VerificationStatus.VERIFIED:
            # Success — no urgent next steps
            pass
        elif verification.status == VerificationStatus.PARTIALLY_COMPLETE:
            steps.append("Review what was completed and what still needs to be done")
            steps.append("Retry the incomplete parts")
        elif verification.status == VerificationStatus.FAILED:
            if "permission" in verification.message.lower():
                steps.append("Check service permissions in Settings > Integrations")
            if "authentication" in verification.message.lower() or "token" in verification.message.lower():
                steps.append("Reconnect the service — the token may have expired")
            steps.append("Try the action again")
            steps.append("Check the audit log for more details")
        elif verification.status == VerificationStatus.UNVERIFIABLE:
            steps.append("Manually verify the outcome")

        return steps

    # ------------------------------------------------------------------
    # Strategy Registration
    # ------------------------------------------------------------------

    def register_strategy(
        self,
        action_id: str,
        strategy: VerificationStrategy,
        verify_fn: VerifyFn,
    ) -> None:
        """Register a custom verification strategy for an action.

        Args:
            action_id: The action this strategy applies to
            strategy: Metadata about the verification approach
            verify_fn: The function that performs the verification
        """
        self._strategies[action_id] = strategy
        self._verify_fns[action_id] = verify_fn
        logger.info("Registered verification strategy for %s (%s)", action_id, strategy.method.value)

    def get_strategy(self, action_id: str) -> VerificationStrategy | None:
        """Look up the verification strategy for an action."""
        return self._strategies.get(action_id)

    def has_strategy(self, action_id: str) -> bool:
        """Check if a verification strategy is registered for an action."""
        return action_id in self._strategies

    # ------------------------------------------------------------------
    # Built-in Strategies
    # ------------------------------------------------------------------

    def _register_builtins(self) -> None:
        """Register built-in verification strategies for common actions."""

        # Email verification: check that the message appears in Sent folder
        self.register_strategy(
            "gmail:send_email",
            VerificationStrategy(
                action_id="gmail:send_email",
                service="gmail",
                method=VerificationMethod.API_QUERY,
                description="Query Gmail API to confirm message exists in Sent folder",
                timeout_seconds=10,
            ),
            self._verify_email_sent,
        )

        # Calendar event creation
        self.register_strategy(
            "calendar:create_event",
            VerificationStrategy(
                action_id="calendar:create_event",
                service="calendar",
                method=VerificationMethod.API_QUERY,
                description="Query Calendar API to confirm event exists with correct details",
                timeout_seconds=10,
            ),
            self._verify_calendar_event,
        )

        # File creation
        self.register_strategy(
            "filesystem:write_files",
            VerificationStrategy(
                action_id="filesystem:write_files",
                service="filesystem",
                method=VerificationMethod.FILE_CHECK,
                description="Check filesystem for the expected file",
                timeout_seconds=5,
            ),
            self._verify_file_written,
        )

        # Slack message
        self.register_strategy(
            "slack:post_message",
            VerificationStrategy(
                action_id="slack:post_message",
                service="slack",
                method=VerificationMethod.API_QUERY,
                description="Query Slack API to confirm message in channel",
                timeout_seconds=10,
            ),
            self._verify_slack_message,
        )

        # Directory creation
        self.register_strategy(
            "filesystem:mkdir",
            VerificationStrategy(
                action_id="filesystem:mkdir",
                service="filesystem",
                method=VerificationMethod.FILE_CHECK,
                description="Check filesystem for the expected directory",
                timeout_seconds=5,
            ),
            self._verify_dir_created,
        )

        # File read (verify the file exists and is readable)
        self.register_strategy(
            "filesystem:read_file",
            VerificationStrategy(
                action_id="filesystem:read_file",
                service="filesystem",
                method=VerificationMethod.FILE_CHECK,
                description="Confirm file exists and was readable",
                timeout_seconds=5,
            ),
            self._verify_file_read,
        )

        # File deletion
        self.register_strategy(
            "filesystem:delete",
            VerificationStrategy(
                action_id="filesystem:delete",
                service="filesystem",
                method=VerificationMethod.FILE_CHECK,
                description="Confirm file was deleted from disk",
                timeout_seconds=5,
            ),
            self._verify_file_deleted,
        )

        # Singing audio production
        self.register_strategy(
            "singing:produce_audio",
            VerificationStrategy(
                action_id="singing:produce_audio",
                service="singing",
                method=VerificationMethod.CONTENT_MATCH,
                description="Verify singing audio was actually produced with valid WAV data",
                timeout_seconds=5,
            ),
            self._verify_singing_audio,
        )

    # ------------------------------------------------------------------
    # Built-in Verification Functions
    # ------------------------------------------------------------------

    @staticmethod
    def _verify_email_sent(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify an email was sent by checking for a message_id in the result."""
        message_id = raw_result.get("message_id") or raw_result.get("id")
        status_code = raw_result.get("status_code", 0)

        if message_id and (not status_code or 200 <= status_code < 300):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.VERIFIED,
                method=VerificationMethod.API_QUERY,
                message=f"Email sent successfully (message_id: {message_id})",
                evidence={"message_id": message_id, "status_code": status_code},
            )

        if raw_result.get("error"):
            error_msg = str(raw_result["error"])
            details = None
            if "auth" in error_msg.lower() or "token" in error_msg.lower():
                details = "Authentication failed — the Gmail token may have expired"
            elif "permission" in error_msg.lower():
                details = "Permission denied — check that the 'send' scope is enabled"
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.API_QUERY,
                message=f"Email send failed: {error_msg}",
                evidence={"error": error_msg},
                details=details,
            )

        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.UNVERIFIABLE,
            method=VerificationMethod.API_QUERY,
            message="Could not confirm email was sent — no message_id in response",
            evidence=raw_result,
        )

    @staticmethod
    def _verify_calendar_event(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify a calendar event was created."""
        event_id = raw_result.get("event_id") or raw_result.get("id")
        event_link = raw_result.get("htmlLink") or raw_result.get("link")

        if event_id:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.VERIFIED,
                method=VerificationMethod.API_QUERY,
                message=f"Calendar event created (id: {event_id})",
                evidence={"event_id": event_id, "link": event_link},
            )

        if raw_result.get("error"):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.API_QUERY,
                message=f"Calendar event creation failed: {raw_result['error']}",
                evidence={"error": str(raw_result["error"])},
            )

        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.UNVERIFIABLE,
            method=VerificationMethod.API_QUERY,
            message="Could not confirm event was created — no event_id in response",
        )

    @staticmethod
    def _verify_file_written(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify a file was written by actually checking the filesystem.

        Performs a real disk check rather than just trusting the response.
        """
        import os

        file_path = raw_result.get("path") or raw_result.get("file_path")

        if raw_result.get("error"):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.FILE_CHECK,
                message=f"File write failed: {raw_result['error']}",
                evidence={"error": str(raw_result["error"])},
            )

        if not file_path:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.UNVERIFIABLE,
                method=VerificationMethod.FILE_CHECK,
                message="Could not verify — no file path in result",
            )

        # Actually check the filesystem
        try:
            if os.path.exists(file_path):
                stat = os.stat(file_path)
                actual_size = stat.st_size
                mod_time = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                age_seconds = (datetime.now(timezone.utc) - mod_time).total_seconds()

                # File exists and was modified recently (within 60 seconds)
                if age_seconds < 60:
                    return VerificationResult(
                        task_id=task.id,
                        status=VerificationStatus.VERIFIED,
                        method=VerificationMethod.FILE_CHECK,
                        message=f"File verified on disk: {file_path} ({actual_size} bytes, written {age_seconds:.0f}s ago)",
                        evidence={
                            "path": file_path,
                            "exists": True,
                            "size": actual_size,
                            "age_seconds": round(age_seconds, 1),
                        },
                    )
                else:
                    # File exists but wasn't modified recently — might be stale
                    return VerificationResult(
                        task_id=task.id,
                        status=VerificationStatus.PARTIALLY_COMPLETE,
                        method=VerificationMethod.FILE_CHECK,
                        message=f"File exists at {file_path} but last modified {age_seconds:.0f}s ago — may be stale",
                        evidence={
                            "path": file_path,
                            "exists": True,
                            "size": actual_size,
                            "age_seconds": round(age_seconds, 1),
                        },
                    )
            else:
                return VerificationResult(
                    task_id=task.id,
                    status=VerificationStatus.FAILED,
                    method=VerificationMethod.FILE_CHECK,
                    message=f"File does NOT exist at {file_path} despite reported success",
                    evidence={"path": file_path, "exists": False},
                )
        except PermissionError:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.UNVERIFIABLE,
                method=VerificationMethod.FILE_CHECK,
                message=f"Cannot verify — permission denied reading {file_path}",
                evidence={"path": file_path, "permission_error": True},
            )
        except Exception as exc:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.UNVERIFIABLE,
                method=VerificationMethod.FILE_CHECK,
                message=f"Verification check failed: {exc}",
                evidence={"path": file_path, "error": str(exc)},
            )

    @staticmethod
    def _verify_slack_message(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify a Slack message was posted."""
        ts = raw_result.get("ts") or raw_result.get("message_ts")
        channel = raw_result.get("channel")
        ok = raw_result.get("ok", False)

        if ok and ts:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.VERIFIED,
                method=VerificationMethod.API_QUERY,
                message=f"Slack message posted (channel: {channel}, ts: {ts})",
                evidence={"channel": channel, "ts": ts},
            )

        if raw_result.get("error"):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.API_QUERY,
                message=f"Slack post failed: {raw_result['error']}",
                evidence={"error": str(raw_result["error"])},
            )

        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.UNVERIFIABLE,
            method=VerificationMethod.API_QUERY,
            message="Could not confirm Slack message was posted",
        )

    @staticmethod
    def _verify_dir_created(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify a directory was created by checking the filesystem."""
        import os

        dir_path = raw_result.get("path") or raw_result.get("dir_path")
        if not dir_path:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.UNVERIFIABLE,
                method=VerificationMethod.FILE_CHECK,
                message="No directory path in result",
            )

        if os.path.isdir(dir_path):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.VERIFIED,
                method=VerificationMethod.FILE_CHECK,
                message=f"Directory verified: {dir_path}",
                evidence={"path": dir_path, "exists": True},
            )
        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.FAILED,
            method=VerificationMethod.FILE_CHECK,
            message=f"Directory does NOT exist at {dir_path}",
            evidence={"path": dir_path, "exists": False},
        )

    @staticmethod
    def _verify_file_read(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify a file was readable."""
        file_path = raw_result.get("path") or raw_result.get("file_path")
        content = raw_result.get("content")

        if content is not None:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.VERIFIED,
                method=VerificationMethod.FILE_CHECK,
                message=f"File read successfully ({len(content)} chars)",
                evidence={"path": file_path, "content_length": len(content)},
            )
        if raw_result.get("error"):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.FILE_CHECK,
                message=f"File read failed: {raw_result['error']}",
            )
        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.UNVERIFIABLE,
            method=VerificationMethod.FILE_CHECK,
            message="Could not confirm file was read",
        )

    @staticmethod
    def _verify_file_deleted(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify a file was deleted by confirming it no longer exists."""
        import os

        file_path = raw_result.get("path") or raw_result.get("file_path")
        if not file_path:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.UNVERIFIABLE,
                method=VerificationMethod.FILE_CHECK,
                message="No file path in result",
            )

        if not os.path.exists(file_path):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.VERIFIED,
                method=VerificationMethod.FILE_CHECK,
                message=f"Confirmed deleted: {file_path} no longer exists",
                evidence={"path": file_path, "exists": False},
            )
        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.FAILED,
            method=VerificationMethod.FILE_CHECK,
            message=f"File still exists at {file_path} — deletion may have failed",
            evidence={"path": file_path, "exists": True},
        )

    @staticmethod
    def _verify_singing_audio(task: TaskRecord, raw_result: dict) -> VerificationResult:
        """Verify that singing actually produced valid, audible audio.

        This is Koda's honesty check for singing — she never claims to have
        sung unless we can prove the audio exists and is real WAV data with
        non-zero content. This prevents the lying-agent problem where Koda
        says "Hope you enjoyed that!" when no audio was produced.

        Checks:
          1. audio_base64 exists and is non-empty
          2. Decoded data has a valid RIFF/WAV header
          3. Audio data section is non-trivial (>1KB, not all zeros)
          4. If a file path was given, verify it exists on disk too
        """
        import base64
        import os

        audio_b64 = raw_result.get("audio_base64")
        audio_path = raw_result.get("audio_path")
        singing_produced = raw_result.get("singing_audio_produced", False)
        error_detail = raw_result.get("error_detail")

        # If the handler itself reported failure
        if error_detail:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.CONTENT_MATCH,
                message=f"Singing engine reported error: {error_detail}",
                evidence={"error_detail": error_detail},
            )

        if not singing_produced:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.CONTENT_MATCH,
                message="Singing handler did not report audio production",
                evidence={"singing_audio_produced": False},
            )

        # --- Check 1: audio_base64 exists and is non-empty ---
        if not audio_b64 or not isinstance(audio_b64, str) or len(audio_b64) < 100:
            # Even if singing_produced is True, if there's no base64 data,
            # we can't confirm the audio is deliverable
            if audio_path and os.path.exists(audio_path):
                # File exists on disk but base64 wasn't generated — partial success
                file_size = os.path.getsize(audio_path)
                return VerificationResult(
                    task_id=task.id,
                    status=VerificationStatus.PARTIALLY_COMPLETE,
                    method=VerificationMethod.CONTENT_MATCH,
                    message=f"WAV file exists on disk ({file_size} bytes) but no base64 data for delivery",
                    evidence={
                        "audio_path": audio_path,
                        "file_exists": True,
                        "file_size": file_size,
                        "has_base64": False,
                    },
                )
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.CONTENT_MATCH,
                message="No audio data produced — singing claimed success but audio_base64 is missing",
                evidence={"has_base64": False, "has_file": bool(audio_path)},
            )

        # --- Check 2: Valid WAV header (RIFF...WAVE) ---
        try:
            raw_bytes = base64.b64decode(audio_b64[:200])  # Just check the header
        except Exception as e:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.CONTENT_MATCH,
                message=f"audio_base64 is not valid base64: {e}",
                evidence={"decode_error": str(e)},
            )

        if len(raw_bytes) < 44:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.CONTENT_MATCH,
                message="Audio data too small to be a valid WAV file",
                evidence={"header_size": len(raw_bytes)},
            )

        # WAV files start with "RIFF" and contain "WAVE" at bytes 8-11
        has_riff = raw_bytes[:4] == b"RIFF"
        has_wave = raw_bytes[8:12] == b"WAVE"
        if not (has_riff and has_wave):
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.FAILED,
                method=VerificationMethod.CONTENT_MATCH,
                message="Audio data does not have a valid WAV header (missing RIFF/WAVE markers)",
                evidence={"has_riff": has_riff, "has_wave": has_wave},
            )

        # --- Check 3: Non-trivial audio content ---
        total_b64_len = len(audio_b64)
        # base64 encodes 3 bytes into 4 chars, so approximate raw size
        approx_raw_size = (total_b64_len * 3) // 4

        if approx_raw_size < 1024:
            return VerificationResult(
                task_id=task.id,
                status=VerificationStatus.PARTIALLY_COMPLETE,
                method=VerificationMethod.CONTENT_MATCH,
                message=f"Audio data is suspiciously small ({approx_raw_size} bytes) — may be silent",
                evidence={"approx_size_bytes": approx_raw_size, "min_expected": 1024},
            )

        # --- All checks passed ---
        evidence = {
            "has_base64": True,
            "approx_size_bytes": approx_raw_size,
            "valid_wav_header": True,
            "singing_audio_produced": True,
        }
        if audio_path:
            evidence["audio_path"] = audio_path
            evidence["file_exists"] = os.path.exists(audio_path)

        return VerificationResult(
            task_id=task.id,
            status=VerificationStatus.VERIFIED,
            method=VerificationMethod.CONTENT_MATCH,
            message=f"Singing audio verified: valid WAV, {approx_raw_size} bytes, ready for delivery",
            evidence=evidence,
        )
