"""A task board so different tools and models can hand work to each other.

Every change is one line in the writer's own file, so tools on different computers
never overwrite each other. The first tool to take a task holds it for two hours.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path

from scripts import job_hub
from scripts.agent_bridge import STALE_AFTER, BridgeError

CAPABILITIES = ("search", "browser", "upload", "gmail", "drive", "code", "write", "review")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _words(values) -> list[str]:
    items = values.split(",") if isinstance(values, str) else values or []
    found = sorted({str(v).strip().casefold() for v in items if str(v).strip()})
    unknown = [v for v in found if v not in CAPABILITIES]
    if unknown:
        raise BridgeError(f"Abilities are: {', '.join(CAPABILITIES)}.")
    return found


def register(board: Path, agent: str, model: str = "", can=()) -> dict:
    """Say which model a tool runs and what it is able to do."""
    record = {"agent": job_hub._agent(agent), "model": model.strip(), "can": _words(can)}
    record["ts"] = _now()
    old = registry(board).get(agent, {})
    record["model"] = record["model"] or old.get("model", "")
    record["can"] = record["can"] or old.get("can", [])
    job_hub.check_safe(record["model"])
    job_hub.save(board, f"agent-{agent}.json", record)
    return record


def registry(board: Path) -> dict[str, dict]:
    found = {}
    for path in sorted((board / "hub").glob("agent-*.json")):
        name = path.stem.removeprefix("agent-")
        if re.fullmatch(r"[a-z0-9][a-z0-9-]{1,30}", name):
            found[name] = job_hub.load(board, path.name, {})
    return found


def _events(board: Path) -> list[dict]:
    found = [
        event
        for path in (board / "hub" / "tasks").glob("*.jsonl")
        for event in job_hub.read_lines(path)
        if all(event.get(k) for k in ("ts", "task", "action", "by"))
    ]
    return sorted(found, key=lambda e: (str(e["ts"]), str(e["by"])))


def _age(start: str, end: str):
    try:
        begin, finish = datetime.fromisoformat(start), datetime.fromisoformat(end)
        return finish.astimezone(UTC) - begin.astimezone(UTC)
    except ValueError:
        return STALE_AFTER * 2


def state(board: Path, now: str = "") -> dict[str, dict]:
    """Replay every change. A change that is not allowed at that moment is ignored."""
    tasks: dict[str, dict] = {}
    for event in _events(board):
        key, action, by = str(event["task"]), event["action"], str(event["by"])
        task = tasks.get(key)
        if action == "add" and task is None:
            tasks[key] = {
                "id": key,
                "title": str(event.get("title", "")),
                "detail": str(event.get("detail", "")),
                "needs": [str(n) for n in event.get("needs", [])],
                "company": str(event.get("company", "")),
                "job_id": str(event.get("job_id", "")),
                "priority": event.get("priority") if event.get("priority") in (1, 2, 3) else 2,
                "created": str(event["ts"]),
                "by": by,
                "state": "open",
                "owner": "",
                "since": "",
                "result": "",
            }
        elif task is None or task["state"] == "done":
            continue
        elif action == "take":
            expired = task["state"] == "taken" and _age(task["since"], event["ts"]) > STALE_AFTER
            if task["state"] == "open" or expired:
                task.update(state="taken", owner=by, since=str(event["ts"]))
        elif action in {"done", "block", "release"} and task["owner"] == by:
            result = str(event.get("result", ""))
            if action == "release":
                task.update(state="open", owner="", since="")
            else:
                task.update(state="done" if action == "done" else "blocked", result=result)
        elif action == "reopen" and task["state"] == "blocked":
            task.update(state="open", owner="", since="")
    for task in tasks.values():
        if task["state"] == "taken" and _age(task["since"], now or _now()) > STALE_AFTER:
            task["state"] = "open"
            task["result"] = f"{task['owner']} did not finish; check before repeating"
    return tasks


def _write(board: Path, agent: str, task: str, action: str, **extra) -> None:
    record = {"ts": _now(), "by": job_hub._agent(agent), "task": task, "action": action, **extra}
    job_hub._append(job_hub._hub(board) / "tasks" / f"{agent}.jsonl", [record])


def add(
    board: Path,
    agent: str,
    title: str,
    detail: str = "",
    needs=(),
    company: str = "",
    job_id: str = "",
    priority: int = 2,
) -> dict:
    if not title.strip():
        raise BridgeError("A task needs a title.")
    job_hub.check_safe(title, detail)
    same = (title.strip().casefold(), company.casefold(), job_id.casefold())
    for task in state(board).values():
        if task["state"] != "done" and same == (
            task["title"].casefold(),
            task["company"].casefold(),
            task["job_id"].casefold(),
        ):
            return task
    key = hashlib.sha256(f"{_now()}|{agent}|{title}".encode()).hexdigest()[:10]
    _write(
        board,
        agent,
        key,
        "add",
        title=title.strip(),
        detail=detail.strip(),
        needs=_words(needs),
        company=company.strip(),
        job_id=job_id.strip(),
        priority=priority,
    )
    return state(board)[key]


def _able(board: Path, agent: str, task: dict) -> bool:
    return set(task["needs"]) <= set(registry(board).get(agent, {}).get("can", []))


def mine(board: Path, agent: str) -> list[dict]:
    """Tasks this tool holds, then open ones it is able to do, most urgent first."""
    found = [
        task
        for task in state(board).values()
        if (task["state"] == "taken" and task["owner"] == agent)
        or (task["state"] == "open" and _able(board, agent, task))
    ]
    return sorted(found, key=lambda t: (t["state"] != "taken", t["priority"], t["created"]))


def take(board: Path, agent: str, task_id: str = "") -> dict:
    with job_hub.locked(board, "tasks"):
        tasks = state(board)
        if not task_id:
            open_tasks = [t for t in mine(board, agent) if t["state"] == "open"]
            if not open_tasks:
                raise BridgeError("No open task that you are able to do.")
            task_id = open_tasks[0]["id"]
        task = tasks.get(task_id)
        if task is None:
            raise BridgeError(f"No task {task_id}.")
        if task["state"] != "open":
            raise BridgeError(f"Task is {task['state']} ({task['owner']}).")
        if not _able(board, agent, task):
            raise BridgeError(f"Needs {', '.join(task['needs'])}. Register your abilities first.")
        _write(board, agent, task_id, "take")
    return state(board)[task_id]


def finish(board: Path, agent: str, task_id: str, action: str, result: str = "") -> dict:
    """``done`` and ``block`` need a word on what happened; ``release`` and ``reopen`` do not."""
    if action not in {"done", "block", "release", "reopen"}:
        raise BridgeError(f"Unknown change: {action}")
    task = state(board).get(task_id)
    if task is None:
        raise BridgeError(f"No task {task_id}.")
    if action in {"done", "block"} and not result.strip():
        raise BridgeError("Say what happened.")
    if action == "reopen":
        if task["state"] != "blocked":
            raise BridgeError("Only a blocked task can be reopened.")
    elif task["owner"] != agent or task["state"] == "done":
        raise BridgeError("Take the task first.")
    job_hub.check_safe(result)
    _write(board, agent, task_id, action, result=result.strip())
    return state(board)[task_id]
