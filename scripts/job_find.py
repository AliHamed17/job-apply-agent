"""Read public job boards (no sign-in) and add matching postings as leads.

``hub/boards.json`` lists the boards: ``[{"ats": "greenhouse", "token": "acme",
"company": "Acme"}]``. Supported: greenhouse, lever, lever-eu, ashby and
smartrecruiters. Only those providers' own API hosts are ever contacted.
"""

from __future__ import annotations

import html
import json
import re
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from scripts import job_hub, job_leads
from scripts.agent_bridge import BridgeError
from scripts.job_rules import in_scope, location_verdict

URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "lever-eu": "https://api.eu.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{}/postings?limit=100",
}
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}")
MAX_BYTES = 20_000_000


def board_url(ats: str, token: str) -> str:
    if ats not in URLS or not TOKEN.fullmatch(token or ""):
        raise BridgeError(f"Unknown board: {ats} {token}")
    return URLS[ats].format(token)


def fetch(url: str):
    host = urlsplit(url).netloc
    request = urllib.request.Request(url, headers={"User-Agent": "job-apply-agent/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310 - fixed https hosts
        final = urlsplit(response.geturl())
        if final.scheme != "https" or final.netloc != host:
            raise BridgeError("The board redirected to another site.")
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise BridgeError("The board reply is too large.")
    return json.loads(data)


def plain(text: str) -> str:
    """HTML to lines of text. Some boards send the HTML itself escaped."""
    value = html.unescape(str(text or ""))
    value = re.sub(r"(?i)<(?:br|/p|/li|/h\d|/div|/ul)\s*/?>", "\n", value)
    value = html.unescape(re.sub(r"<[^>]+>", " ", value))
    return re.sub(r"[ \t\xa0]+", " ", value).strip()


def _greenhouse(payload, token) -> list[dict]:
    return [
        {
            "job_id": str(row.get("id") or ""),
            "title": row.get("title"),
            "location": (row.get("location") or {}).get("name"),
            "link": row.get("absolute_url"),
            "posted": str(row.get("first_published") or row.get("updated_at") or "")[:10],
            "description": plain(row.get("content")),
        }
        for row in payload.get("jobs", [])
    ]


def _lever(payload, token) -> list[dict]:
    found = []
    for row in payload:
        lists = "\n".join(
            f"{part.get('text', '')}\n{plain(part.get('content'))}" for part in row.get("lists", [])
        )
        created = row.get("createdAt")
        posted = datetime.fromtimestamp(created / 1000, UTC).date().isoformat() if created else ""
        found.append(
            {
                "job_id": str(row.get("id") or ""),
                "title": row.get("text"),
                "location": (row.get("categories") or {}).get("location"),
                "link": row.get("hostedUrl"),
                "posted": posted,
                "description": f"{row.get('descriptionPlain', '')}\n{lists}",
            }
        )
    return found


def _ashby(payload, token) -> list[dict]:
    return [
        {
            "job_id": str(row.get("id") or ""),
            "title": row.get("title"),
            "location": row.get("location"),
            "link": row.get("jobUrl") or row.get("applyUrl"),
            "posted": str(row.get("publishedAt") or "")[:10],
            "description": row.get("descriptionPlain") or plain(row.get("descriptionHtml")),
        }
        for row in payload.get("jobs", [])
        if row.get("isListed") is not False
    ]


def _smartrecruiters(payload, token) -> list[dict]:
    found = []
    for row in payload.get("content", []):
        place = row.get("location") or {}
        country = (
            "Israel" if str(place.get("country", "")).lower() == "il" else place.get("country")
        )
        found.append(
            {
                "job_id": str(row.get("id") or ""),
                "title": row.get("name"),
                "location": ", ".join(str(p) for p in (place.get("city"), country) if p),
                "link": f"https://jobs.smartrecruiters.com/{token}/{row.get('id')}",
                "posted": str(row.get("releasedDate") or "")[:10],
                "description": "",
            }
        )
    return found


PARSERS = {"greenhouse": _greenhouse, "lever": _lever, "lever-eu": _lever}
PARSERS |= {"ashby": _ashby, "smartrecruiters": _smartrecruiters}


def parse(ats: str, payload, token: str, company: str) -> list[dict]:
    return [{**job, "company": company} for job in PARSERS[ats](payload, token)]


def find(board: Path, agent: str, *, fetcher=fetch) -> dict:
    """Read every listed board. One broken board never stops the others."""
    entries = job_hub.load(board, "boards.json", [])
    if not entries:
        raise BridgeError("List job boards in hub/boards.json first.")
    matching, total, errors = [], 0, []
    for entry in entries:
        ats, token = str(entry.get("ats", "")), str(entry.get("token", ""))
        company = str(entry.get("company") or token)
        try:
            jobs = parse(ats, fetcher(board_url(ats, token)), token, company)
        except (BridgeError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            errors.append({"company": company, "error": f"{type(error).__name__}: {error}"[:200]})
            continue
        total += len(jobs)
        matching += [
            job
            for job in jobs
            if in_scope(str(job.get("title") or ""))
            and location_verdict(str(job.get("location") or "")) == "ok"
        ]
    result = job_leads.add(board, agent, matching)
    return {"boards": len(entries), "open_jobs": total, **result, "errors": errors}
