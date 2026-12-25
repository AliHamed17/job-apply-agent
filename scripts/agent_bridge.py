"""Shared claim board so several AI tools never send the same application twice.

The board is a private folder that every tool can reach, for example a synced Drive
folder. It is never part of this repository. Each job has one JSON file in ``claims/``.

    python -m scripts.agent_bridge --board DIR claim --company X --job-id 123 --agent codex
    python -m scripts.agent_bridge --board DIR done  --company X --job-id 123 --receipt "..."
    python -m scripts.agent_bridge --board DIR block --company X --job-id 123 --reason sign_in
    python -m scripts.agent_bridge --board DIR report
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

BLOCK_REASONS = (
    "sign_in",
    "code",
    "captcha",
    "new_account",
    "unknown_answer",
    "missing_cv",
    "upload",
    "closed",
    "other",
)
STALE_AFTER = timedelta(hours=2)
DAILY_LIMIT = 35


class BridgeError(Exception):
    """A claim or update that must not happen."""


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def job_key(company: str, job_id: str) -> str:
    if not _squash(company) or not job_id.strip():
        raise BridgeError("Company and job ID are both required.")
    raw = f"{_squash(company)}|{job_id.strip().casefold()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _path(board: Path, company: str, job_id: str) -> Path:
    return board / "claims" / f"{job_key(company, job_id)}.json"


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        # A half-synced claim must stop the run, not count as free.
        raise BridgeError(f"claims/{path.name} is not readable. Check it first.") from None


@contextlib.contextmanager
def locked(folder: Path, name: str, *, wait: float = 10.0, stale: float = 60.0):
    """One writer at a time on this computer, so two tools cannot lose each other's change."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f".{name}.lock"
    deadline = time.monotonic() + wait
    while True:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except (FileExistsError, PermissionError):
            with contextlib.suppress(OSError):
                if time.time() - path.stat().st_mtime > stale:
                    path.unlink()
                    continue
            if time.monotonic() > deadline:
                raise BridgeError(f"Another tool is writing {name}. Try again.") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(handle)
        with contextlib.suppress(OSError):
            path.unlink()


def _write(path: Path, record: dict, *, new: bool = False) -> None:
    with path.open("x" if new else "w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=2)


def _claims(board: Path) -> list[dict]:
    return [_read(path) for path in sorted((board / "claims").glob("*.json"))]


def _check_excluded(board: Path, company: str) -> None:
    """Fail closed: without the private exclusion list nothing may be claimed."""
    source = board / "excluded_employers.txt"
    if not source.is_file():
        raise BridgeError(f"Missing {source.name} in the board folder.")
    name = _squash(company)
    for line in source.read_text(encoding="utf-8-sig").splitlines():
        excluded = _squash(line)
        if excluded and excluded in name:
            raise BridgeError("This employer is excluded.")


def claim(
    board: Path,
    company: str,
    job_id: str,
    agent: str,
    *,
    limit: int = DAILY_LIMIT,
    now: datetime | None = None,
) -> dict:
    now = now or datetime.now(UTC)
    path = _path(board, company, job_id)
    _check_excluded(board, company)
    # Counting and writing happen together, so two tools cannot both take the last place.
    with locked(path.parent, "claim"):
        return _claim(board, path, company, job_id, agent, limit, now)


def _claim(board, path, company, job_id, agent, limit, now) -> dict:
    used = sum(
        1
        for item in _claims(board)
        if item["state"] in {"in_progress", "submitted"} and item["day"] == now.date().isoformat()
    )
    if used >= limit:
        raise BridgeError(f"Daily limit of {limit} reached.")
    record = {
        "company": company,
        "job_id": job_id,
        "agent": agent,
        "state": "in_progress",
        "day": now.date().isoformat(),
        "updated_at": now.isoformat(),
    }
    if not path.exists():
        try:
            _write(path, record, new=True)
        except FileExistsError:
            raise BridgeError("Another tool claimed it just now.") from None
        return record
    current = _read(path)
    if current["state"] != "blocked":
        raise BridgeError(f"Already {current['state']} by {current['agent']}.")
    _write(path, record)
    return record


def record_sent(board: Path, company: str, job_id: str, agent: str, receipt: str) -> dict:
    """Mark an application that has already gone out, whether it was claimed or not."""
    now = datetime.now(UTC)
    path = _path(board, company, job_id)
    with locked(path.parent, "claim"):
        old = _read(path) if path.exists() else {}
        if old.get("state") == "submitted":
            return old
        record = {
            "company": company,
            "job_id": job_id,
            "agent": agent,
            "state": "submitted",
            "receipt": receipt,
            "day": now.date().isoformat(),
            "updated_at": now.isoformat(),
        }
        _write(path, record)
    return record


def finish(
    board: Path,
    company: str,
    job_id: str,
    state: str,
    detail: str,
    *,
    now: datetime | None = None,
) -> dict:
    now = now or datetime.now(UTC)
    path = _path(board, company, job_id)
    if not path.exists():
        raise BridgeError("Claim the job first.")
    record = _read(path)
    if record["state"] == "submitted":
        raise BridgeError("Already submitted.")
    if state == "submitted":
        if not detail.strip():
            raise BridgeError("A submitted application needs a receipt.")
        record["receipt"] = detail.strip()
    elif state == "blocked":
        if detail not in BLOCK_REASONS:
            raise BridgeError(f"Reason must be one of: {', '.join(BLOCK_REASONS)}.")
        record["reason"] = detail
    else:
        raise BridgeError(f"Unknown state: {state}")
    record.update(state=state, day=now.date().isoformat(), updated_at=now.isoformat())
    _write(path, record)
    return record


def report(board: Path, *, now: datetime | None = None) -> dict:
    """Totals, what blocks applications most, and claims that need checking."""
    now = now or datetime.now(UTC)
    claims = _claims(board)
    stale = [
        {"company": item["company"], "job_id": item["job_id"], "agent": item["agent"]}
        for item in claims
        if item["state"] == "in_progress"
        and now - datetime.fromisoformat(item["updated_at"]) > STALE_AFTER
    ]
    blockers = Counter(
        (item["company"], item["reason"]) for item in claims if item["state"] == "blocked"
    )
    return {
        "states": dict(Counter(item["state"] for item in claims)),
        "blockers": [
            {"company": company, "reason": reason, "jobs": count}
            for (company, reason), count in blockers.most_common()
        ],
        # Submit may have happened, so these are checked by hand or mailbox, never retried.
        "check_before_retry": stale,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shared application claim board.")
    parser.add_argument("--board", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("claim", "done", "block"):
        sub = commands.add_parser(name)
        sub.add_argument("--company", required=True)
        sub.add_argument("--job-id", required=True)
        if name == "claim":
            sub.add_argument("--agent", required=True)
            sub.add_argument("--limit", type=int, default=DAILY_LIMIT)
        elif name == "done":
            sub.add_argument("--receipt", required=True)
        else:
            sub.add_argument("--reason", required=True, choices=BLOCK_REASONS)
    commands.add_parser("report")
    args = parser.parse_args(argv)
    try:
        if args.command == "claim":
            result = claim(args.board, args.company, args.job_id, args.agent, limit=args.limit)
        elif args.command == "done":
            result = finish(args.board, args.company, args.job_id, "submitted", args.receipt)
        elif args.command == "block":
            result = finish(args.board, args.company, args.job_id, "blocked", args.reason)
        else:
            result = report(args.board)
    except BridgeError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
