"""FastAPI routes for the Task Verification system.

Endpoints:
    GET    /api/v1/tasks                         List recent tasks
    GET    /api/v1/tasks/{id}                    Get task with verification
    GET    /api/v1/tasks/stats                   Dashboard statistics
    GET    /api/v1/tasks/outcomes                 Recent outcomes (audit log)
    POST   /api/v1/tasks/verify                   Manually verify a task
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from koda_verify.storage import VerificationStorage
from koda_verify.verifier import TaskVerifier

logger = logging.getLogger("koda_verify.routes")

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])

_verifier: TaskVerifier | None = None
_storage: VerificationStorage | None = None


def init_verification_routes(
    verifier: TaskVerifier, storage: VerificationStorage
) -> None:
    """Inject dependencies after app startup."""
    global _verifier, _storage
    _verifier = verifier
    _storage = storage


def _get_verifier() -> TaskVerifier:
    if _verifier is None:
        raise RuntimeError("TaskVerifier not initialized")
    return _verifier


def _get_storage() -> VerificationStorage:
    if _storage is None:
        raise RuntimeError("VerificationStorage not initialized")
    return _storage


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------

class ManualVerifyRequest(BaseModel):
    """Request to manually verify a task (user confirms outcome)."""
    task_id: str = Field(...)
    verified: bool = Field(..., description="Whether the user confirms the action succeeded")
    notes: str = Field(default="", description="Optional user notes about the verification")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("")
async def list_recent_tasks(limit: int = 50) -> dict:
    """List recent tasks."""
    storage = _get_storage()
    tasks = storage.get_recent_tasks(limit)
    return {"tasks": tasks, "count": len(tasks)}


@router.get("/stats")
async def task_stats() -> dict:
    """Get task verification statistics for the dashboard."""
    storage = _get_storage()
    return storage.get_stats()


@router.get("/outcomes")
async def recent_outcomes(limit: int = 50) -> dict:
    """Get recent task outcomes (task + verification) for the audit log."""
    storage = _get_storage()
    outcomes = storage.get_recent_outcomes(limit)
    return {"outcomes": outcomes, "count": len(outcomes)}


@router.get("/{task_id}")
async def get_task(task_id: str) -> dict:
    """Get a task with its verification result."""
    storage = _get_storage()
    result = storage.get_task_with_verification(task_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )
    return result


@router.post("/verify")
async def manual_verify(request: ManualVerifyRequest) -> dict:
    """Manually verify a task (user confirms the outcome)."""
    storage = _get_storage()

    task = storage.get_task(request.task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {request.task_id} not found",
        )

    from datetime import datetime, timezone
    from koda_verify.models import VerificationMethod, VerificationStatus

    verification_status = (
        VerificationStatus.VERIFIED if request.verified else VerificationStatus.FAILED
    )

    verification = {
        "task_id": request.task_id,
        "status": verification_status.value,
        "method": VerificationMethod.MANUAL.value,
        "evidence": {"user_confirmed": request.verified, "notes": request.notes},
        "message": f"Manually {'verified' if request.verified else 'rejected'} by user"
            + (f": {request.notes}" if request.notes else ""),
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }

    storage.save_verification(verification)
    logger.info(
        "Manual verification for task %s: %s",
        request.task_id,
        "verified" if request.verified else "rejected",
    )

    return {
        "task_id": request.task_id,
        "status": verification_status.value,
        "message": f"Task manually {'verified' if request.verified else 'rejected'}",
    }
