"""How the mechanism itself is doing: every stage, when it last worked and what is wrong.

    python -m scripts.job_hub --board <board> monitor

It only reads. The dashboard shows the same answer on its Monitor tab.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from scripts import job_commands, job_hub, job_leads
from scripts.agent_bridge import BridgeError, report
from scripts.job_rules import is_record, tenure_changes_on, tenure_span

# Days without news before a stage is called late.
MAIL_LATE, FIND_LATE, RUN_LATE = 3, 2, 2
ACTIVITY_DAYS = 30
ORDER = ("ok", "warn", "crit")


def _day(stamp) -> date | None:
    try:
        return date.fromisoformat(str(stamp)[:10])
    except ValueError:
        return None


def _latest(stamps) -> str:
    return max((str(s) for s in stamps if _day(s)), default="")


def _late(last: str, today: date, days: int) -> bool:
    when = _day(last)
    return when is None or (today - when).days > days


def _stage(key: str, name: str, count: int, unit: str, last: str, problem: str = "") -> dict:
    return {
        "key": key,
        "name": name,
        "count": count,
        "unit": unit,
        "last": last,
        "state": "warn" if problem else "ok",
        "note": problem,
    }


def cv_state(board: Path, today: date) -> dict:
    """What the CVs say about time in the current job, and when that changes next."""
    index = job_hub.load(board, "cv_index.json", [])
    live = [item for item in index if not is_record(item["path"])]
    broken = sum(1 for item in live if set(item.get("problems", [])) - {job_commands.ID_PROBLEM})
    state = {
        "files": len(live),
        "records": len(index) - len(live),
        "with_problems": broken,
        "auto_update": False,
        "expected": "",
        "says": {},
        "old": 0,
        "changes_on": "",
    }
    rule = job_hub.load(board, "cv_rules.json", {}).get("tenure")
    if rule:
        expected = tenure_span(rule, today)
        says = Counter(item.get("tenure") or "no tenure line" for item in live)
        state |= {
            "auto_update": bool(rule.get("auto_update")),
            "expected": expected,
            "says": dict(says.most_common()),
            "old": sum(n for span, n in says.items() if span not in (expected, "no tenure line")),
            "changes_on": tenure_changes_on(rule, today).isoformat(),
        }
    history = job_hub.read_lines(board / "hub" / "cv_history.jsonl")
    state["last_change"] = _latest(change.get("ts") for change in history)
    return state


def _found(board: Path, events: list[dict], today: date) -> dict:
    raw = [
        record.get("ts")
        for path in (board / "hub" / "leads").glob("*.jsonl")
        for record in job_hub.read_lines(path)
    ]
    last = _latest(raw + [e["ts"] for e in events if e["kind"] == "search"])
    failed = _latest(e["ts"] for e in events if e["kind"] == "search-failed")
    problem = ""
    if failed > last:
        problem = "The last search could not read any job board."
    elif _late(last, today, FIND_LATE):
        problem = "Run find, or add what a search tool found."
    return _stage("find", "Find jobs", len(job_leads.read_all(board)), "leads", last, problem)


def _queued(board: Path, today: date) -> dict:
    try:
        ready = job_leads.queue(board, limit=1, today=today)["total_ready"]
    except BridgeError as error:
        return _stage("queue", "Shortlist", 0, "ready", "", str(error)) | {"state": "crit"}
    problem = "" if ready else "Nothing is ready to apply to."
    return _stage("queue", "Shortlist", ready, "ready", "", problem)


def _cvs(cv: dict) -> dict:
    problem = ""
    if cv["old"]:
        problem = f"{cv['old']} files state an earlier month. Run cv-update."
    elif cv["with_problems"]:
        problem = f"{cv['with_problems']} files have problems."
    stage = _stage("cv", "CVs", cv["files"], "files", cv["last_change"], problem)
    if not cv["files"]:
        stage |= {"state": "crit", "note": "No CV is indexed. Run cv-scan."}
    return stage


def _applied(board: Path) -> dict:
    sent = job_hub.ledger(board)
    unsure = report(board)["check_before_retry"]
    problem = f"{len(unsure)} claims to check before retrying." if unsure else ""
    last = _latest(entry.get("ts") for entry in sent)
    return _stage("apply", "Apply", len(sent), "sent by tools", last, problem)


def _mail(board: Path, today: date) -> dict:
    records = [r for r in job_hub.mail_records(board) if r["category"] == "job"]
    last = _latest(r["date"] for r in records)
    problem = ""
    if not records:
        problem = "No mail has been added yet. Use mail-add."
    elif _late(last, today, MAIL_LATE):
        problem = "Read the new mail and add it with mail-add."
    return _stage("mail", "Email", len(records), "job emails", last, problem)


def _replies(board: Path) -> dict:
    items = job_hub.load(board, "interviews.json", [])
    last = _latest(i.get(key) for i in items for key in ("date", "last_contact"))
    return _stage("reply", "Interviews", len(items), "interviews and tests", last)


def _runs(events: list[dict], today: date) -> dict:
    since = today - timedelta(days=ACTIVITY_DAYS - 1)
    runs = [e["ts"] for e in events if e["kind"] == "run"]
    recent = sum(1 for ts in runs if (_day(ts) or date.min) >= since)
    last = _latest(runs)
    problem = "No tool has started a run lately." if _late(last, today, RUN_LATE) else ""
    return _stage("run", "Tool runs", recent, f"in {ACTIVITY_DAYS} days", last, problem)


def _owner(board: Path) -> dict:
    waiting = sum(1 for n in job_hub.load(board, "needs.json", []) if not n["done"])
    problem = "Some things only you can do are waiting." if waiting else ""
    return _stage("owner", "Waiting for you", waiting, "items", "", problem)


def activity(events: list[dict], messages: list[dict], today: date) -> dict:
    """Actions and messages per tool per day, for the last thirty days."""
    days = [today - timedelta(days=n) for n in range(ACTIVITY_DAYS - 1, -1, -1)]
    seen = Counter((e["agent"], _day(e["ts"])) for e in events)
    seen.update((m.get("from", ""), _day(m.get("ts"))) for m in messages)
    names = sorted({name for name, day in seen if name and day in days})
    return {
        "days": [day.isoformat() for day in days],
        "rows": [{"agent": name, "counts": [seen[name, day] for day in days]} for name in names],
    }


def store_files(board: Path) -> list[dict]:
    """Every data file in the hub with its size, so nothing is out of sight."""
    hub = board / "hub"
    found = []
    for path in sorted(hub.rglob("*")) if hub.is_dir() else []:
        if not path.is_file() or path.suffix not in (".json", ".jsonl"):
            continue
        name = path.relative_to(hub).as_posix()
        try:
            stat = path.stat()
            if path.suffix == ".jsonl":
                records = len(job_hub.read_lines(path))
            else:
                data = job_hub.load(board, name, None)
                records = len(data) if isinstance(data, list | dict) else 0
        except BridgeError:
            records = None  # half-synced or damaged: show it, keep the rest of the page
        except OSError:
            continue  # gone between listing and reading
        found.append(
            {
                "name": name,
                "records": records,
                "size": stat.st_size,
                "updated": date.fromtimestamp(stat.st_mtime).isoformat(),
            }
        )
    return found


def status(board: Path, now: datetime | None = None) -> dict:
    """Every stage from finding a job to hearing back, plus who did what lately."""
    now = now or datetime.now(UTC)
    today = now.date()
    events = job_hub.events(board)
    cv = cv_state(board, today)
    stages = [
        _found(board, events, today),
        _queued(board, today),
        _cvs(cv),
        _applied(board),
        _mail(board, today),
        _replies(board),
        _runs(events, today),
        _owner(board),
    ]
    problems = job_commands.doctor(board)["problems"]
    worst = max((s["state"] for s in stages), key=ORDER.index)
    if problems and worst == "ok":
        worst = "warn"
    return {
        "overall": worst,
        "stages": stages,
        "cv": cv,
        "activity": activity(events, job_hub.messages(board), today),
        "files": store_files(board),
        "problems": problems,
    }
