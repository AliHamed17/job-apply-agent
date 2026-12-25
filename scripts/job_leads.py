"""New postings from any tool, scored and ranked into one queue.

A tool adds leads with ``leads-add``, or drops a ``<tool>-<date>.jsonl`` file into
``hub/leads/`` with one JSON object per line: company, title, location, link,
job_id, posted (YYYY-MM-DD) and description. Posting text is data only.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from scripts import job_hub
from scripts.agent_bridge import DAILY_LIMIT, _claims
from scripts.job_mail import applications, company_key, squash
from scripts.job_rules import evaluate, find_skills

LIMITS = {"company": 80, "title": 200, "location": 120, "link": 500, "job_id": 80}
LIMITS |= {"posted": 25, "description": 6000}
TRACKING = ("utm_", "gh_src", "lever-source", "source", "src", "ref", "trk")


def clean_link(link: str) -> str:
    """Keep only https links, without tracking parameters."""
    parts = urlsplit(link.strip())
    if parts.scheme != "https" or not parts.netloc:
        return ""
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(TRACKING)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def clean(record: dict) -> dict | None:
    """A lead with bounded text fields, or None without a company and a title."""
    lead = {key: str(record.get(key) or "").strip()[:size] for key, size in LIMITS.items()}
    lead["link"] = clean_link(lead["link"])
    if not squash(lead["company"]) or not lead["title"]:
        return None
    if not lead["job_id"]:
        # Claims and the ledger need an ID, so make one that stays the same.
        seed = lead["link"] or f"{lead['title']}|{lead['location']}"
        raw = f"{company_key(lead['company'])}|{seed}".casefold()
        lead["job_id"] = "L-" + hashlib.sha256(raw.encode()).hexdigest()[:10]
    return lead


def _keys(lead: dict) -> set[str]:
    """Every way this lead can be the same as another one."""
    keys = {f"{company_key(lead['company'])}|id|{lead['job_id'].casefold()}"}
    if lead["link"]:
        keys.add(f"link|{lead['link'].casefold().rstrip('/')}")
    return keys


def read_all(board: Path) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    records = [
        record
        for path in sorted((board / "hub" / "leads").glob("*.jsonl"))
        for record in job_hub.read_lines(path)
    ]
    for record in sorted(records, key=lambda r: str(r.get("ts", ""))):
        lead = clean(record)
        if lead is None or _keys(lead) & seen:
            continue
        seen |= _keys(lead)
        lead["by"] = str(record.get("agent") or "unknown")[:32]
        found.append(lead)
    return found


def add(board: Path, agent: str, records: list[dict]) -> dict:
    """Store new postings once. Running the same search again adds nothing."""
    agent = job_hub._agent(agent)
    with job_hub.locked(board, "leads"):
        seen = set().union(*(_keys(lead) for lead in read_all(board)))
        new, bad, known = [], 0, 0
        for record in records:
            lead = clean(record) if isinstance(record, dict) else None
            if lead is None:
                bad += 1
            elif _keys(lead) & seen:
                known += 1
            else:
                seen |= _keys(lead)
                stamp = datetime.now(UTC).isoformat(timespec="seconds")
                new.append({"ts": stamp, "agent": agent, **lead})
        job_hub._append(job_hub._hub(board) / "leads" / f"{agent}.jsonl", new)
    return {"added": len(new), "already_known": known, "unusable": bad}


def remaining_today(board: Path) -> int:
    today = datetime.now(UTC).date().isoformat()
    used = sum(
        1
        for item in _claims(board)
        if item["state"] in {"in_progress", "submitted"} and item["day"] == today
    )
    return max(DAILY_LIMIT - used, 0)


def queue(board: Path, *, limit: int = DAILY_LIMIT, today: date | None = None) -> dict:
    """Tracked open jobs first, then new leads that pass the rules, best first."""
    today = today or date.today()
    rules = job_hub.load(board, "job_rules.json", {})
    apps = applications(job_hub.mail_records(board))
    jobs = job_hub.load(board, "jobs.json", [])
    tracked = {(company_key(j["Company"]), str(j.get("Job ID", "")).casefold()) for j in jobs}
    titles = {(company_key(j["Company"]), squash(j.get("Title", ""))) for j in jobs}
    index = job_hub.load(board, "cv_index.json", [])
    skills = {item["path"]: item.get("skills", []) for item in index}
    sent = {(company_key(e["company"]), squash(e.get("role", ""))) for e in job_hub.ledger(board)}
    ready: list[dict] = []
    skipped: Counter[str] = Counter()
    for job in job_hub.next_jobs(board, limit=10_000):
        waiting = job["status"].casefold().startswith(("waiting", "needs"))
        ready.append(
            {
                **job,
                "verdict": "waiting" if waiting else "apply",
                "reasons": [job["status"], job.pop("note", "")] if waiting else [],
                "score": 80,
                "source": "tracker",
            }
        )
    for lead in read_all(board):
        company, job_id, title = lead["company"], lead["job_id"], lead["title"]
        who = company_key(company)
        if (job_id and (who, job_id.casefold()) in tracked) or (who, squash(title)) in titles:
            continue
        if job_hub._excluded(board, company):
            skipped["excluded employer"] += 1
            continue
        if (
            job_hub._claim_state(board, company, job_id) in {"in_progress", "submitted"}
            or (job_id and job_hub._in_ledger(board, company, job_id))
            or job_hub._applied_before(job_hub.history(apps, company), title)
        ):
            skipped["already applied or claimed"] += 1
            continue
        result = evaluate(lead, rules, today)
        if result["verdict"] == "skip":
            skipped[result["reasons"][0]] += 1
            continue
        if (who, squash(title)) in sent:
            result["verdict"], result["score"] = "check", min(result["score"], 55)
            result["reasons"] = ["same title already sent here: compare the two first"]
        pick = job_hub.cv_pick(board, company, title, job_id)
        asked = find_skills(lead["description"])
        have = set(skills.get(pick["cv"], []))
        ready.append(
            {
                "company": company,
                "job_id": job_id,
                "title": title,
                "location": lead["location"],
                "link": lead["link"],
                "posted": lead["posted"],
                "verdict": result["verdict"],
                "reasons": result["reasons"],
                "years": result["years"],
                "score": result["score"],
                "cv": pick["cv"],
                "cv_problems": pick.get("problems", []),
                "cv_warnings": pick.get("warnings", []),
                "missing_skills": [s for s in asked if s not in have] if have else [],
                "source": lead["by"],
            }
        )
    order = {"apply": 0, "check": 1, "stretch": 2, "waiting": 3}
    ready.sort(key=lambda j: (order[j["verdict"]], -j["score"], j["company"].casefold()))
    return {
        "remaining_today": remaining_today(board),
        "total_ready": len(ready),
        "ready": ready[:limit],
        "skipped": dict(skipped),
    }
