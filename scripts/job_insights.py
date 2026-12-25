"""What the history says: reply times, follow-ups due and how a CV fits a posting."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from statistics import median

from scripts import job_hub
from scripts.job_mail import applications, company_key
from scripts.job_rules import find_skills

NO_REPLY_DAYS = 45


def _days(start: str, end: date) -> int | None:
    try:
        return (end - date.fromisoformat(start[:10])).days
    except ValueError:
        return None


def _met(apps: list[dict], interviews: list[dict]) -> set[int]:
    """Which applications led to a test or an interview.

    Interview mails often come from a person, so the mail alone misses most of them. The
    saved interview list fills that in: each dated entry counts for the last application
    to that company before it.
    """
    met = {i for i, app in enumerate(apps) if app["status"] in {"interview", "assessment"}}
    for item in interviews:
        who, when = company_key(item.get("company", "")), item.get("date", "")
        earlier = [
            i
            for i, app in enumerate(apps)
            if company_key(app["company"]) == who and app["applied"] <= when
        ]
        if earlier and not met.intersection(earlier):
            met.add(max(earlier, key=lambda i: apps[i]["applied"]))
    return met


def stats(
    apps: list[dict], today: date | None = None, interviews: list[dict] | None = None
) -> dict:
    today = today or date.today()
    met = _met(apps, interviews or [])
    waits = []
    months: dict[str, dict] = {}
    for number, app in enumerate(apps):
        empty = {"applied": 0, "rejected": 0, "positive": 0, "both": 0}
        month = months.setdefault(app["applied"][:7], empty)
        month["applied"] += 1
        month["positive"] += number in met
        # Rejected after a test or interview: counted in both columns above.
        month["both"] += number in met and app["status"] == "rejected"
        if app["status"] == "rejected":
            month["rejected"] += 1
            try:
                waited = _days(app["applied"], date.fromisoformat(app["updated"][:10]))
            except ValueError:
                waited = None
            # Zero days usually means only the rejection mail was found.
            if waited:
                waits.append(waited)
    quiet = [
        a
        for a in apps
        if a["status"] == "applied" and (_days(a["applied"], today) or 0) > NO_REPLY_DAYS
    ]
    ordered = sorted(waits)
    return {
        "applications": len(apps),
        "rejected": sum(1 for a in apps if a["status"] == "rejected"),
        "median_days_to_rejection": int(median(ordered)) if ordered else None,
        "nine_in_ten_rejections_within": ordered[int(0.9 * (len(ordered) - 1))]
        if ordered
        else None,
        "quiet_after_days": NO_REPLY_DAYS,
        "quiet": len(quiet),
        "months": [{"month": key, **value} for key, value in sorted(months.items())],
    }


def _draft(item: dict, name: str) -> str:
    role = item.get("role") or "open"
    stage = str(item.get("stage", "")).casefold()
    if "invit" in stage:
        opening = f"I replied to your invitation about the {role} position and would like "
        opening += "to confirm a time."
    elif "assignment" in stage or "assessment" in stage:
        opening = f"I completed the assessment for the {role} position and would like "
        opening += "to ask about the next steps."
    else:
        opening = f"I interviewed for the {role} position and would like to ask about the "
        opening += "next steps. I am still interested in the role."
    return f"Hello,\n\n{opening}\n\nThank you,\n{name}".rstrip()


def followups(board: Path, today: date | None = None) -> list[dict]:
    """Interviews with no news for a week, and sent applications quiet for two weeks.

    The drafts are for the owner to read and send. No tool sends them.
    """
    today = today or date.today()
    profile = job_hub.load(board, "profile.json", {})
    name = " ".join(v for v in (profile.get("first_name"), profile.get("last_name")) if v)
    due = []
    for item in job_hub.load(board, "interviews.json", []):
        # Count from the last mail either way, so a fresh reply is not chased.
        last = max(str(item.get("date", "")), str(item.get("last_contact", "")))
        waited = _days(last, today)
        if "wait" not in item.get("status", "").casefold() or waited is None or waited < 7:
            continue
        due.append(
            {
                "company": item["company"],
                "role": item.get("role", ""),
                "why": f"{waited} days without news ({item.get('stage', 'interview')})",
                "draft": _draft(item, name),
            }
        )
    apps = applications(job_hub.mail_records(board))
    answered = {company_key(a["company"]) for a in apps if a["status"] != "applied"}
    for entry in job_hub.ledger(board):
        waited = _days(str(entry.get("ts", "")), today)
        if waited is None or not 14 <= waited <= NO_REPLY_DAYS:
            continue
        if company_key(entry["company"]) in answered:
            continue
        role = entry.get("role") or entry["job_id"]
        due.append(
            {
                "company": entry["company"],
                "role": role,
                "why": f"no reply {waited} days after applying",
                "draft": f"Hello,\n\nI applied for the {role} position (job {entry['job_id']}) "
                f"and remain interested. Is there anything else you need from me?\n\n"
                f"Thank you,\n{name}".rstrip(),
            }
        )
    return due


def match(board: Path, company: str, role: str, job_id: str, description: str) -> dict:
    """The CV that would be sent, and which skills in the posting it does not name.

    A missing skill goes into a CV only if it is true. This never edits a CV.
    """
    index = {item["path"]: item for item in job_hub.load(board, "cv_index.json", [])}
    pick = job_hub.cv_pick(board, company, role, job_id)
    asked = find_skills(description)
    have = set(index.get(pick["cv"], {}).get("skills", []))
    others = []
    for path, item in index.items():
        if item.get("company") or item.get("problems") or path == pick["cv"]:
            continue
        hits = len(set(asked) & set(item.get("skills", [])))
        if hits > len(set(asked) & have):
            others.append({"cv": path, "matched": hits})
    others.sort(key=lambda o: (-o["matched"], o["cv"]))
    return {
        "cv": pick["cv"],
        "why": pick["why"],
        "problems": pick.get("problems", []),
        "warnings": pick.get("warnings", []),
        "asked": asked,
        "in_cv": [s for s in asked if s in have],
        "not_in_cv": [s for s in asked if s not in have],
        "other_cvs_naming_more": others[:3],
    }
