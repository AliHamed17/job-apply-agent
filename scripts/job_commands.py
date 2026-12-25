"""The ``job_hub`` commands for finding, filling, teamwork and daily runs."""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path

from scripts import job_cvupdate, job_find, job_forms, job_hub, job_insights, job_leads, job_tasks
from scripts.agent_bridge import BridgeError, report
from scripts.job_mail import applications

COMMANDS = (
    "daily", "queue", "leads-add", "find", "profile-set", "fill", "match", "followups",
    "insights", "register", "tasks", "task-add", "task-take", "task-done", "task-block",
    "task-release", "task-reopen", "doctor", "cv-update", "monitor",
)  # fmt: skip


def register(commands) -> None:
    def add(name: str, help_text: str, *required: str, optional: tuple[str, ...] = ()):
        sub = commands.add_parser(name, help=help_text)
        for flag in required:
            sub.add_argument(f"--{flag}", required=True)
        for flag in optional:
            sub.add_argument(f"--{flag}", default="")
        return sub

    daily_args = ("model", "can", "library", "dashboard")
    add("daily", "everything to do in this run", "agent", optional=daily_args)
    add("queue", "jobs to apply to, best first").add_argument("--limit", type=int, default=35)
    add("leads-add", "store new postings from a .jsonl or .json file", "agent", "file")
    add("find", "read the public job boards in hub/boards.json", "agent")
    add("profile-set", "save a form fact", "agent", "key", "value")
    add(
        "fill",
        "what to do with each form field",
        "file",
        optional=("company", "job-id", "location"),
    )
    add("match", "compare a posting with the CV", "company", "file", optional=("role", "job-id"))
    add("followups", "follow-up drafts that are due")
    add("insights", "reply times and monthly numbers")
    add("register", "say your model and abilities", "agent", optional=("model", "can"))
    add("tasks", "tasks you hold or can take", "agent")
    task_add = add(
        "task-add", "hand work to another tool", "agent", "title",
        optional=("detail", "needs", "company", "job-id"),
    )  # fmt: skip
    task_add.add_argument("--priority", type=int, choices=(1, 2, 3), default=2)
    add("task-take", "take a task", "agent", optional=("id",))
    add("task-done", "finish your task", "agent", "id", "result")
    add("task-block", "say why your task cannot be done", "agent", "id", "result")
    add("task-release", "give a task back", "agent", "id")
    add("task-reopen", "open a blocked task again", "agent", "id")
    add("doctor", "check the board for problems")
    add("monitor", "how every stage is doing and when it last worked")
    add(
        "cv-update", "move the tenure sentence to the current month", "agent", "library",
        optional=("apply",),
    )  # fmt: skip


ID_PROBLEM = "contains an ID number"


def _records(path: Path) -> list:
    """A JSON list, or one JSON object per line."""
    text = job_hub.read_text_any(path).strip()
    if text.startswith("["):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def doctor(board: Path) -> dict:
    """Problems that would make a run fail or lose data."""
    found = []
    if not (board / "excluded_employers.txt").is_file():
        found.append("excluded_employers.txt is missing: nothing can be claimed")
    hub = board / "hub"
    for path in sorted(hub.rglob("*")) if hub.is_dir() else []:
        name = path.relative_to(board).as_posix()
        if re.search(r" \(\d+\)\.|conflict", path.name, re.IGNORECASE):
            found.append(f"{name}: looks like a sync conflict copy; merge it by hand")
        elif path.suffix == ".json" and path.is_file():
            try:
                json.loads(job_hub.read_text_any(path))
            except ValueError:
                found.append(f"{name}: not readable; restore it before any tool saves over it")
        elif path.suffix == ".jsonl" and path.is_file():
            lines = [line for line in job_hub.read_text_any(path).splitlines() if line.strip()]
            bad = len(lines) - len(job_hub.read_lines(path))
            if bad:
                found.append(f"{name}: {bad} unreadable lines are ignored")
    if not found:
        index = job_hub.load(board, "cv_index.json", [])
        # Files with the ID number are never picked, so they matter only with no clean copy.
        other = sum(1 for i in index if set(i.get("problems", [])) - {ID_PROBLEM})
        if other:
            found.append(f"{other} CV files have problems; fix them before they are uploaded")
        jobs: dict[tuple[str, str], bool] = {}
        for item in index:
            if item.get("job_id"):
                key = (item.get("company", ""), item["job_id"])
                jobs[key] = jobs.get(key, False) or ID_PROBLEM not in item.get("problems", [])
        for (company, job_id), clean in sorted(jobs.items()):
            if not clean:
                found.append(f"{company} {job_id}: every CV for this job shows your ID number")
        aged = sum(1 for item in index if job_hub.cv_warnings(board, item))
        if aged:
            found.append(f"{aged} CV files have a tenure line from an earlier month")
        profile = job_hub.load(board, "profile.json", {})
        missing = [k for k in ("first_name", "last_name", "email", "phone") if not profile.get(k)]
        if missing:
            found.append(f"profile is missing: {', '.join(missing)}")
        for item in report(board)["check_before_retry"]:
            found.append(f"unfinished claim: {item['company']} {item['job_id']} ({item['agent']})")
    return {"ok": not found, "problems": found}


def _auto_update(board: Path, agent: str, library: Path) -> dict | None:
    """Move the CVs to the new month when the owner's rule asks for it."""
    rule = job_hub.load(board, "cv_rules.json", {}).get("tenure") or {}
    if not rule.get("auto_update"):
        return None
    try:
        return job_cvupdate.run(board, agent, library, apply=True)
    except (BridgeError, OSError, ValueError, KeyError) as error:
        # The rest of the run still matters; the reason shows in the reply.
        return {"error": str(error)}


def daily(board: Path, args: argparse.Namespace) -> dict:
    """One call that tells a tool what happened and what to do now."""
    agent = args.agent
    me = job_tasks.register(board, agent, args.model, args.can)
    updated = _auto_update(board, agent, Path(args.library)) if args.library else None
    scan = job_hub.cv_scan(board, Path(args.library)) if args.library else None
    apps = applications(job_hub.mail_records(board))
    queue = job_leads.queue(board, limit=10)
    plan = {
        "you": me,
        "messages": job_hub.inbox(board, agent),
        "tasks": job_tasks.mine(board, agent),
        "remaining_today": queue["remaining_today"],
        "apply_next": queue["ready"],
        "ready_total": queue["total_ready"],
        "needs_owner": [n for n in job_hub.load(board, "needs.json", []) if not n["done"]],
        "check_before_retry": report(board)["check_before_retry"],
        "followups": job_insights.followups(board),
        "applications_in_mail": len(apps),
        "health": doctor(board)["problems"],
        "cv_update": updated,
        "cv_scan": scan,
    }
    if args.dashboard:
        from scripts import job_dashboard

        job_dashboard.build(board, Path(args.dashboard))
        plan["dashboard"] = args.dashboard
    job_hub.log(board, agent, "run", "Started a run.", model=me["model"])
    return plan


def run(args: argparse.Namespace):
    board, command = args.board, args.command
    if command == "daily":
        return daily(board, args)
    if command == "queue":
        return job_leads.queue(board, limit=args.limit, today=date.today())
    if command == "leads-add":
        added = job_leads.add(board, args.agent, _records(Path(args.file)))
        job_hub.log(board, args.agent, "search", f"Added {added['added']} new jobs from a file.")
        return added
    if command == "find":
        found = job_find.find(board, args.agent)
        read = found["boards"] - len(found["errors"])
        detail = f"Read {read} of {found['boards']} job boards and added {found['added']} new jobs."
        # A run where no board answered is not a search, so the monitor does not count it.
        job_hub.log(board, args.agent, "search" if read else "search-failed", detail)
        return found
    if command == "cv-update":
        apply = args.apply.strip().casefold() == "yes"
        return job_cvupdate.run(board, args.agent, Path(args.library), apply)
    if command == "profile-set":
        return job_forms.profile_set(board, args.agent, args.key, args.value)
    if command == "fill":
        fields = _records(Path(args.file))
        return job_forms.fill(board, fields, args.company, args.job_id, args.location)
    if command == "match":
        text = job_hub.read_text_any(Path(args.file))
        return job_insights.match(board, args.company, args.role, args.job_id, text)
    if command == "followups":
        return job_insights.followups(board)
    if command == "insights":
        apps = applications(job_hub.mail_records(board))
        return job_insights.stats(apps, interviews=job_hub.load(board, "interviews.json", []))
    if command == "register":
        return job_tasks.register(board, args.agent, args.model, args.can)
    if command == "tasks":
        return job_tasks.mine(board, args.agent)
    if command == "task-add":
        return job_tasks.add(
            board, args.agent, args.title, args.detail, args.needs,
            args.company, args.job_id, args.priority,
        )  # fmt: skip
    if command == "task-take":
        return job_tasks.take(board, args.agent, args.id)
    if command in {"task-done", "task-block", "task-release", "task-reopen"}:
        action = command.removeprefix("task-")
        return job_tasks.finish(board, args.agent, args.id, action, getattr(args, "result", ""))
    if command == "doctor":
        return doctor(board)
    if command == "monitor":
        from scripts import job_monitor

        return job_monitor.status(board)
    raise BridgeError(f"Unknown command: {command}")
