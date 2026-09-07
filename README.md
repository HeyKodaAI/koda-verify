# koda-verify

The Honesty Engine — independent post-action verification for AI agents. Never report success you can't prove.

## What & why

`koda_verify` is the task-verification system extracted from [Koda AI](https://github.com/HeyKodaAI) — "the AI agent that never lies" — part of the Koda project by Mike Wandzilak / Wandzilak Web Design. Koda exists because its author watched another agent claim tasks were done when they had silently failed. This package is the structural fix: after an agent performs an action, the verifier independently checks the actual result — the file on disk, the ID in the API response — instead of trusting the agent's (or the tool's) claim of success. Only a verified outcome gets reported as "done"; everything else is reported honestly as failed, partial, or unverifiable.

It is framework-agnostic: a plain Python library plus an optional FastAPI router. It pairs well with agent frameworks and MCP-capable agents (OpenClaw/Clawdbot, Claude Code, and similar) as an honesty layer between tool execution and the user-facing response.

## Features

- **Independent checks, not trust** — built-in filesystem strategies `os.stat` the real disk: a result that says `success: True` for a file that does not exist is reported as FAILED, with evidence.
- **Six verification statuses** — `VERIFIED`, `PARTIALLY_COMPLETE`, `FAILED`, `UNVERIFIABLE`, `PENDING`, `SKIPPED` — so "I couldn't confirm it" is distinct from "it worked".
- **Evidence on every result** — each `VerificationResult` carries the method used (`file_check`, `api_query`, `response_code`, `content_match`, `manual`, ...), a human-readable message, and an evidence dict.
- **Built-in strategies** — `filesystem:write_files`, `filesystem:mkdir`, `filesystem:read_file`, `filesystem:delete` (real disk checks, including a staleness check on modification time), plus result-shape checks for `gmail:send_email`, `calendar:create_event`, `slack:post_message`, and `singing:produce_audio` (validates actual WAV bytes).
- **Extensible registry** — `register_strategy(action_id, strategy, verify_fn)` adds a custom check for any action your agent performs.
- **Sane fallback** — unregistered actions get response-code/`success`-flag heuristics; when nothing can be checked, the result is `UNVERIFIABLE` ("result is unconfirmed"), never a silent pass.
- **Suggested next steps** — failed verifications generate remediation hints (expired token, missing permission, retry).
- **SQLite audit trail** — `VerificationStorage` persists every task and verification result, with stats for a dashboard.
- **FastAPI routes** — a ready-made read/inspect API plus manual user confirmation.

## Review fixes (0.1.1)

See [CHANGELOG.md](CHANGELOG.md) for fixes, compatibility changes and upgrade guidance.

## Install

Not yet on PyPI. Requires Python 3.11+.

```bash
pip install git+https://github.com/HeyKodaAI/koda-verify.git
```

Dependencies: `pydantic`, `fastapi`.

## Quickstart

```python
from pathlib import Path

from koda_verify.models import VerificationStatus
from koda_verify.verifier import TaskVerifier

verifier = TaskVerifier()

# Case 1: the agent wrote a file and claims success — verify against the disk.
report = Path("/tmp/quarterly-report.txt")
report.write_text("Q3 numbers\n")

task = verifier.create_task(
    "filesystem:write_files", service="filesystem", description="Write Q3 report"
)
outcome = verifier.verify(task, raw_result={"path": str(report)})
print(outcome.verification.status.value, "-", outcome.verification.message)

# Case 2: the agent CLAIMS success, but the file was never written.
task = verifier.create_task("filesystem:write_files", service="filesystem")
outcome = verifier.verify(
    task, raw_result={"path": "/tmp/never-written.txt", "success": True}
)
print(outcome.verification.status.value, "-", outcome.verification.message)
assert outcome.verification.status == VerificationStatus.FAILED
print("next steps:", outcome.next_steps)
```

Output:

```
verified - File verified on disk: /tmp/quarterly-report.txt (11 bytes, written 0s ago)
failed - File does NOT exist at /tmp/never-written.txt despite reported success
next steps: ['Try the action again', 'Check the audit log for more details']
```

## API overview

### `koda_verify.verifier`
- **`TaskVerifier`** — the engine.
  - `create_task(action_id, service, description, input_summary) -> TaskRecord`
  - `verify(task, raw_result) -> TaskOutcome` — main entry point; runs the registered strategy or the fallback heuristics.
  - `complete_task(task, success)` — stamps completion time and status.
  - `register_strategy(action_id, strategy, verify_fn)` / `get_strategy(action_id)` / `has_strategy(action_id)` — custom verification. A `verify_fn` is `(TaskRecord, dict) -> VerificationResult`.

### `koda_verify.models`
- **`TaskRecord`** — what the agent attempted (inputs are a sanitized summary — no credentials).
- **`VerificationResult`** — status + method + evidence + message.
- **`TaskOutcome`** — task + verification + suggested next steps; the structure handed to whatever generates the user-facing reply.
- **`VerificationStrategy`** — metadata for a registered check (method, timeout, retries).
- Enums: `VerificationStatus`, `VerificationMethod`.

### `koda_verify.storage`
- **`VerificationStorage(db_path)`** — SQLite persistence: `save_task`, `get_task`, `save_verification`, `get_task_with_verification`, `get_recent_tasks`, `get_recent_outcomes`, `get_stats`.

### `koda_verify.routes`
FastAPI router (prefix `/api/v1/tasks`): list recent tasks, `/stats`, `/outcomes`, `/{task_id}`, and `POST /verify` for manual user confirmation. Mount it like this:

```python
from fastapi import FastAPI

from koda_verify.routes import init_verification_routes, router
from koda_verify.storage import VerificationStorage
from koda_verify.verifier import TaskVerifier

app = FastAPI()
app.include_router(router)
init_verification_routes(TaskVerifier(), VerificationStorage("/tmp/verify.db"))
```

## Testing

```bash
pip install -e . pytest pytest-asyncio
pytest
```

54 tests.

## License

MIT — see [LICENSE](LICENSE).
