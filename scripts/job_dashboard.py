"""Build a one-file dashboard from the private job database.

    python -m scripts.job_dashboard --board DIR --out DIR/dashboard.html

The page holds personal data. Keep it out of this repository and do not publish it.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from scripts import job_commands, job_hub, job_insights, job_leads, job_tasks
from scripts.agent_bridge import BridgeError
from scripts.job_mail import applications, company_key

TEMPLATE = Path(__file__).with_name("job_dashboard.html")
# Tools shown even before they record anything, so a silent one is easy to spot.
KNOWN_AGENTS = ("claude-cowork", "claude-pc", "claude-pro", "chatgpt", "codex", "perplexity")


def _monday(day: str) -> date:
    value = date.fromisoformat(day)
    return value - timedelta(days=value.weekday())


def weekly(apps: list[dict], records: list[dict]) -> list[dict]:
    """Applications and rejection mails per week, with empty weeks kept."""
    applied = Counter(_monday(a["applied"]) for a in apps)
    rejected = Counter(
        _monday(r["date"]) for r in records if r["kind"] == "rejected" and r["category"] == "job"
    )
    seen = [*applied, *rejected]
    if not seen:
        return []
    week, rows = min(seen), []
    while week <= max(seen):
        rows.append(
            {"week": week.isoformat(), "applied": applied[week], "rejected": rejected[week]}
        )
        week += timedelta(days=7)
    return rows


def top_companies(apps: list[dict], limit: int = 12) -> list[dict]:
    names: dict[str, str] = {}
    counts: Counter = Counter()
    for app in apps:
        key = company_key(app["company"])
        names.setdefault(key, app["company"])
        counts[key] += 1
    return [{"company": names[key], "count": n} for key, n in counts.most_common(limit)]


def agents(events: list[dict], messages: list[dict], known: dict | None = None) -> list[dict]:
    known = known or {}
    names = [*KNOWN_AGENTS]
    names += sorted(({e["agent"] for e in events} | {m["from"] for m in messages}) - set(names))
    names += sorted(set(known) - set(names))
    rows = []
    for name in dict.fromkeys(names):
        own = [e for e in events if e["agent"] == name]
        sent = [m for m in messages if m["from"] == name]
        times = [str(e["ts"]) for e in own] + [str(m["ts"]) for m in sent]
        declared = known.get(name, {})
        models = {str(e["model"]) for e in own if e.get("model")}
        models |= {declared["model"]} if declared.get("model") else set()
        rows.append(
            {
                "name": name,
                "events": len(own),
                "messages": len(sent),
                "last": max(times, default=""),
                "models": sorted(models),
                "can": declared.get("can", []),
            }
        )
    return rows


def cv_history(board: Path) -> list[dict]:
    days: dict[str, Counter] = {}
    for change in job_hub.read_lines(board / "hub" / "cv_history.jsonl"):
        days.setdefault(str(change.get("ts", ""))[:10], Counter())[change.get("change", "")] += 1
    return [
        {"day": day, "added": c["added"], "changed": c["changed"], "removed": c["removed"]}
        for day, c in sorted(days.items(), reverse=True)
    ]


def _queue(board: Path, today: date) -> dict:
    try:
        return job_leads.queue(board, limit=200, today=today)
    except BridgeError as error:
        # The page must still open, and say why the queue is empty.
        return {"ready": [], "total_ready": 0, "remaining_today": 0, "error": str(error)}


def collect(board: Path, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    records = job_hub.mail_records(board)
    apps = applications(records)
    events = job_hub.events(board)
    messages = job_hub.messages(board)
    rejections = sum(1 for r in records if r["kind"] == "rejected" and r["category"] == "job")
    return {
        "built": now.isoformat(timespec="minutes"),
        "mail_until": max((r["date"] for r in records), default=""),
        "mail_from": min((r["date"] for r in records), default=""),
        "totals": {
            "applications": len(apps),
            "companies": len({company_key(a["company"]) for a in apps}),
            "rejection_mails": rejections,
            "viewed": sum(1 for a in apps if a["status"] == "viewed"),
        },
        "status": dict(Counter(a["status"] for a in apps)),
        "weekly": weekly(apps, records),
        "top": top_companies(apps),
        "applications": apps,
        "jobs": job_hub.load(board, "jobs.json", []),
        "sent": job_hub.ledger(board),
        "interviews": job_hub.load(board, "interviews.json", []),
        "needs": [n for n in job_hub.load(board, "needs.json", []) if not n["done"]],
        "cvs": [
            {**item, "warnings": job_hub.cv_warnings(board, item, now.date())}
            for item in job_hub.load(board, "cv_index.json", [])
        ],
        "cv_history": cv_history(board),
        "agents": agents(events, messages, job_tasks.registry(board)),
        "queue": _queue(board, now.date()),
        "tasks": list(job_tasks.state(board).values()),
        "followups": job_insights.followups(board, now.date()),
        "insights": job_insights.stats(
            apps, now.date(), job_hub.load(board, "interviews.json", [])
        ),
        "health": job_commands.doctor(board)["problems"],
        "events": events[::-1][:200],
        "messages": messages[::-1][:100],
        "answers": job_hub.load(board, "answers.json", []),
        "notes": job_hub.load(board, "notes.json", []),
    }


def render(data: dict, template: Path = TEMPLATE) -> str:
    """Put the data in the page. It is read as JSON and shown as plain text only."""
    payload = json.dumps(data, ensure_ascii=False)
    for raw, safe in (("<", "\\u003c"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        payload = payload.replace(raw, safe)
    return template.read_text(encoding="utf-8").replace("__DATA__", payload)


def build(board: Path, out: Path) -> Path:
    """Write the page. It holds personal data, so never inside this repository."""
    if not (board / "hub").is_dir():
        raise BridgeError(f"No database in {board}.")
    if out.resolve().is_relative_to(Path(__file__).resolve().parent.parent):
        raise BridgeError("The dashboard holds personal data. Write it outside the repository.")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(collect(board)), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the private job dashboard.")
    parser.add_argument("--board", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(build(args.board, args.out))
    except BridgeError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
