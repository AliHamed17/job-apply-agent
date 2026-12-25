"""One private data store that every AI tool reads before and after applying.

It sits in ``hub/`` inside the board folder of ``agent_bridge``: job mail, saved form
answers, company notes, interviews, the CV index, and messages between tools. It is
personal data and never part of this repository.

    python -m scripts.job_hub --board DIR brief --company X --job-id 123 --role "QA Engineer"
    python -m scripts.job_hub --board DIR next --limit 10
    python -m scripts.job_hub --board DIR mail-add --file rows.txt
    python -m scripts.job_hub --board DIR applied --agent codex --company X --job-id 123 --proof P
    python -m scripts.job_hub --board DIR answer-set --agent codex --question Q --answer A
    python -m scripts.job_hub --board DIR say --agent codex --to claude --text "..."
    python -m scripts.job_hub --board DIR inbox --agent claude
    python -m scripts.job_hub --board DIR daily --agent claude --model opus --can browser,search
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import os
import re
import sys
import zipfile
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from xml.etree import ElementTree

from scripts.agent_bridge import (
    BridgeError,
    _check_excluded,
    job_key,
    record_sent,
)
from scripts.agent_bridge import _read as _read_claim
from scripts.agent_bridge import locked as lock_folder
from scripts.job_mail import applications, classify, company_key, squash
from scripts.job_rules import find_skills, is_record, tenure_found, tenure_span

ROLES_CSV = Path(__file__).resolve().parent.parent / "cv-library" / "roles.csv"
DONE_STATUSES = ("applied", "skip", "closed")
SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

# Nine digits that are not part of a longer number or of a job ID such as 200123456-0865.
NINE_DIGITS = re.compile(r"(?<![\d+/=-])(?:\d{9}|\d{8}-\d)(?![\d-])")
CARD = re.compile(r"(?<![\d-])(?:(?:\d{4}[ -]){3}\d{4}|\d{15,16})(?![\d-])")
SECRET_PATTERNS = (
    r"\b(?:password|passwd|passcode|otp|cvv|iban)\b\s*[:=]",
    r"\b(?:ghp_|github_pat_|sk-|AKIA)[A-Za-z0-9_-]{10,}",
)


def _hub(board: Path) -> Path:
    folder = board / "hub"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_text_any(path: Path) -> str:
    """UTF-8, or the UTF-16 that Windows PowerShell writes by default."""
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


def locked(board: Path, name: str):
    return lock_folder(_hub(board), name)


def check_safe(*texts: str) -> None:
    """Passwords, codes, card and ID numbers never go into the store."""
    for text in texts:
        value = text or ""
        secret = any(re.search(p, value, re.IGNORECASE) for p in SECRET_PATTERNS)
        if secret or _id_number(value) or _card_number(value):
            raise BridgeError("This looks like a secret or an ID number. It is not saved.")


def _checksum(digits: str, *, double_from: int) -> bool:
    """The check-digit sum used by Israeli ID numbers (left) and cards (right)."""
    total = 0
    for position, digit in enumerate(digits):
        value = int(digit) * (2 if position % 2 == double_from else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def _id_number(text: str) -> bool:
    """A nine-digit number with a valid Israeli ID check digit."""
    return any(
        _checksum(m.replace("-", ""), double_from=1) for m in NINE_DIGITS.findall(text or "")
    )


def _card_number(text: str) -> bool:
    return any(
        _checksum(re.sub(r"\D", "", m)[::-1], double_from=1) for m in CARD.findall(text or "")
    )


def load(board: Path, name: str, default):
    path = board / "hub" / name
    if not path.is_file():
        return default
    try:
        return json.loads(read_text_any(path))
    except json.JSONDecodeError:
        # Never treat a half-synced file as empty: the next save would wipe it.
        raise BridgeError(f"{name} is not readable. Restore it before saving.") from None


def save(board: Path, name: str, value) -> None:
    path = _hub(board) / name
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(path)


def read_lines(path: Path) -> list[dict]:
    """One JSON object per line. A broken line from another tool is skipped."""
    if not path.is_file():
        return []
    records = []
    for line in read_text_any(path).splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _append(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A file made by hand may not end with a new line.
    cut = path.is_file() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
    with path.open("a", encoding="utf-8") as handle:
        if cut and records:
            handle.write("\n")
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _agent(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,30}", name):
        raise BridgeError("Agent names use a-z, 0-9 and '-', for example claude-pro.")
    return name


def log(board: Path, agent: str, kind: str, detail: str = "", *, ts: str = "", **extra) -> dict:
    check_safe(detail, *(str(value) for value in extra.values()))
    record = {"ts": ts or _now(), "agent": _agent(agent), "kind": kind, "detail": detail}
    record.update({key: value for key, value in extra.items() if value})
    _append(_hub(board) / "events" / f"{agent}.jsonl", [record])
    return record


def events(board: Path) -> list[dict]:
    found = [e for p in (board / "hub" / "events").glob("*.jsonl") for e in read_lines(p)]
    wanted = ("ts", "agent", "kind")
    return sorted((e for e in found if all(e.get(k) for k in wanted)), key=lambda e: str(e["ts"]))


def say(board: Path, agent: str, to: str, text: str, *, ts: str = "") -> dict:
    check_safe(text)
    to = "all" if to == "all" else _agent(to)
    record = {"ts": ts or _now(), "from": _agent(agent), "to": to, "text": text.strip()}
    raw = f"{record['ts']}|{agent}|{to}|{text}"
    record["id"] = hashlib.sha256(raw.encode()).hexdigest()[:12]
    _append(_hub(board) / "messages" / f"{agent}.jsonl", [record])
    return record


def messages(board: Path) -> list[dict]:
    """Notes between tools. They are information and never grant permission."""
    found = [m for p in (board / "hub" / "messages").glob("*.jsonl") for m in read_lines(p)]
    found = [m for m in found if all(m.get(k) for k in ("ts", "from", "to", "text"))]
    for item in found:
        if not item.get("id"):
            raw = f"{item['ts']}|{item['from']}|{item['to']}|{item['text']}"
            item["id"] = hashlib.sha256(raw.encode()).hexdigest()[:12]
    return sorted(found, key=lambda m: str(m["ts"]))


def inbox(board: Path, agent: str) -> list[dict]:
    """Messages for this tool that it has not read yet. Reading marks them read."""
    seen = set(load(board, f"seen-{_agent(agent)}.json", []))
    new = [
        m
        for m in messages(board)
        if m["to"] in {agent, "all"} and m["from"] != agent and m["id"] not in seen
    ]
    if new:
        save(board, f"seen-{agent}.json", sorted(seen | {m["id"] for m in new}))
    return new


def mail_records(board: Path) -> list[dict]:
    return read_lines(board / "hub" / "mail.jsonl")


def mail_add(board: Path, rows: list[str], *, today: date | None = None) -> dict:
    """Add mail rows once. Running the same search again adds only what is new."""
    today = today or date.today()

    def key(record: dict) -> tuple:
        # By what the mail says when it names the company, so that a shortened and a
        # full subject of the same mail count once.
        who = company_key(record["company"]) if record["company"] else ""
        what = (who, squash(record["role"])) if who else (squash(record["subject"]),)
        return record["date"], record["kind"], *what

    have = Counter(key(r) for r in mail_records(board))
    batch: Counter = Counter()
    new, unreadable = [], 0
    for row in rows:
        if not row.strip():
            continue
        record = classify(row, today)
        if record is None:
            unreadable += 1
            continue
        batch[key(record)] += 1
        if batch[key(record)] > have[key(record)]:
            new.append(record)
    _append(_hub(board) / "mail.jsonl", new)
    return {"added": len(new), "unreadable": unreadable}


def _column(reference: str) -> int:
    number = 0
    for letter in reference.rstrip("0123456789"):
        number = number * 26 + ord(letter) - ord("A") + 1
    return number - 1


def read_sheet(path: Path, sheet: str) -> list[dict]:
    """Rows of one worksheet as dictionaries keyed by its header row."""
    with zipfile.ZipFile(path) as book:
        names = book.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in item.iter(f"{SHEET_NS}t")) for item in root]
        workbook = ElementTree.fromstring(book.read("xl/workbook.xml"))
        links = ElementTree.fromstring(book.read("xl/_rels/workbook.xml.rels"))
        targets = {link.get("Id", ""): link.get("Target", "") for link in links}
        node = next((s for s in workbook.iter(f"{SHEET_NS}sheet") if s.get("name") == sheet), None)
        if node is None:
            raise BridgeError(f"No sheet named {sheet}.")
        target = targets[node.get(f"{REL_NS}id", "")].lstrip("/")
        target = target if target.startswith("xl/") else f"xl/{target}"
        data = ElementTree.fromstring(book.read(target))
    rows = []
    for row in data.iter(f"{SHEET_NS}row"):
        cells: dict[int, str] = {}
        for position, cell in enumerate(row.findall(f"{SHEET_NS}c")):
            reference = cell.get("r", "")
            index = _column(reference) if reference else position
            if cell.get("t") == "inlineStr":
                text = "".join(t.text or "" for t in cell.iter(f"{SHEET_NS}t"))
            else:
                text = cell.findtext(f"{SHEET_NS}v") or ""
                if cell.get("t") == "s" and text:
                    text = shared[int(text)]
            cells[index] = text
        rows.append(cells)
    if not rows:
        return []
    header = rows[0]
    return [
        {name: row.get(i, "") for i, name in header.items() if name}
        for row in rows[1:]
        if any(row.values())
    ]


def tracker_import(board: Path, workbook: Path, sheet: str = "Jobs") -> int:
    jobs = [j for j in read_sheet(workbook, sheet) if j.get("Company")]
    save(board, "jobs.json", jobs)
    return len(jobs)


def _cv_place(relative: Path) -> tuple[str, str]:
    """(company, job id) from a library path, if the folders name them."""
    parts = relative.parts
    for marker in ("By_Company", "2 Company CVs (latest)"):
        if marker in parts:
            rest = parts[parts.index(marker) + 1 :]
            company = rest[0] if len(rest) > 1 else ""
            job_id = rest[1].split("_")[0] if len(rest) > 2 else ""
            return company, job_id
    return "", ""


def check_cv(path: Path, rules: dict) -> dict:
    """Test a CV against the owner's private rules (``hub/cv_rules.json``)."""
    try:
        from pypdf import PdfReader

        pages = PdfReader(path).pages
        text = " ".join(" ".join(page.extract_text() or "" for page in pages).split())
    except Exception as error:  # any unreadable PDF is a finding, not a crash
        return {"pages": 0, "problems": [f"unreadable: {type(error).__name__}"]}
    low = text.casefold()
    problems = [f"missing: {p}" for p in rules.get("required", []) if p.casefold() not in low]
    problems += [
        f"should not say: {p}"
        for p in rules.get("forbidden", [])
        if re.search(rf"(?<![a-z]){re.escape(p.casefold())}(?![a-z])", low)
    ]
    # A heading that shows up twice usually means old text is hidden under the new.
    problems += [f"appears twice: {p}" for p in rules.get("once", []) if text.count(p) > 1]
    if _id_number(text):
        problems.append("contains an ID number")
    if not text:
        problems.append("no readable text")
    result = {"pages": len(pages), "problems": problems, "skills": find_skills(text)}
    if rules.get("tenure"):
        result["tenure"] = tenure_found(rules["tenure"], text)
    return result


def cv_warnings(board: Path, item: dict, today: date | None = None) -> list[str]:
    """A tenure line that has aged. The owner decides when CVs change, so this never blocks."""
    rule = load(board, "cv_rules.json", {}).get("tenure")
    if not rule or "tenure" not in item or is_record(item.get("path", "")):
        return []
    expected = tenure_span(rule, today or date.today())
    if item["tenure"] == expected:
        return []
    return [f"tenure would now be {expected}"]


def cv_scan(board: Path, library: Path) -> dict:
    """Index the CV files, test them, and record what changed since the last scan."""
    if not library.is_dir():
        raise BridgeError("The CV library folder does not exist.")
    rules = load(board, "cv_rules.json", {})
    old = {item["path"]: item for item in load(board, "cv_index.json", [])}
    new = {}
    for path in sorted(library.rglob("*.pdf")):
        relative = path.relative_to(library)
        data = path.read_bytes()
        company, job_id = _cv_place(relative)
        new[relative.as_posix()] = {
            "path": relative.as_posix(),
            "company": company,
            "job_id": job_id,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "modified": date.fromtimestamp(path.stat().st_mtime).isoformat(),
            **check_cv(path, rules),
        }
    if old and not new:
        # A drive that is still syncing must not wipe the index.
        raise BridgeError("No CV files found. The index was left as it was.")
    changes = [
        {"ts": _now(), "change": "added" if name not in old else "changed", "path": name}
        for name, item in new.items()
        if name not in old or old[name].get("sha256") != item["sha256"]
    ]
    changes += [{"ts": _now(), "change": "removed", "path": n} for n in old if n not in new]
    save(board, "cv_index.json", list(new.values()))
    _append(_hub(board) / "cv_history.jsonl", changes)
    failing = sum(1 for item in new.values() if item["problems"])
    aged = sum(1 for item in new.values() if cv_warnings(board, item))
    result = {"files": len(new), "changes": len(changes), "with_problems": failing}
    return {**result, "with_old_tenure": aged} if aged else result


def role_cv(title: str, rules: Path = ROLES_CSV) -> str:
    """The general CV name for a job title, from the public role rules."""
    low = f" {title.casefold()} "
    with rules.open(encoding="utf-8-sig", newline="") as handle:
        rows = sorted(csv.DictReader(handle), key=lambda r: int(r["order"]))
    ai_title = re.search(r"\bai\b|mlops|llm|generative|agent", low)
    for row in rows:
        if row["role_family"] == "Generative AI":
            if not ai_title:
                continue
            if "junior" in row["title_words"]:
                if re.search(r"junior|entry level|graduate", low):
                    return row["cv"]
                continue
        for words in row["title_words"].split(","):
            word = words.strip().casefold()
            word = re.sub(r"^(any other|title starts with) ", "", word)
            word = re.sub(r" (title|position|or network operating system.*)$", "", word)
            options = [w for w in word.replace("internship", "intern(ship)?").split(" or ") if w]
            if any(re.search(rf"(?<![a-z]){w}(?![a-z])", low) for w in options):
                return row["cv"]
    return "Software_Engineer"


def _role_names(rules: Path = ROLES_CSV) -> set[str]:
    with rules.open(encoding="utf-8-sig", newline="") as handle:
        return {row["cv"] for row in csv.DictReader(handle)}


def _is_role_file(path: str, name: str, names: set[str]) -> bool:
    """``_Software_Engineer_CV`` is also the end of ``_Embedded_Software_Engineer_CV``."""
    file = path.rsplit("/", 1)[-1]
    if not re.search(rf"_{re.escape(name)}_CV(?=[_.])", file):
        return False
    longer = (other for other in names if other != name and other.endswith(f"_{name}"))
    return not any(re.search(rf"_{re.escape(other)}_CV(?=[_.])", file) for other in longer)


def _picked(path: str, why: str, problems: dict, warnings: dict) -> dict:
    return {"cv": path, "why": why, "problems": problems[path], "warnings": warnings[path]}


def cv_pick(board: Path, company: str, role: str = "", job_id: str = "") -> dict:
    """The CV made for this job if there is one, else the general CV for the role.

    A file with the ID number in its text is never picked. Other problems are
    reported and a file without them is preferred, then one with a current tenure line.
    """
    index = [
        item
        for item in load(board, "cv_index.json", [])
        if "contains an ID number" not in item.get("problems", [])
    ]
    found = {item["path"]: item.get("problems", []) for item in index}
    aged = {item["path"]: cv_warnings(board, item) for item in index}
    wanted = company_key(company)
    if job_id:
        # The number must stand alone, so that job 12 does not pick the file of job 120.
        exact = re.compile(rf"(?<![A-Za-z0-9-]){re.escape(job_id)}(?![A-Za-z0-9-])", re.IGNORECASE)
        own = [
            item
            for item in index
            if (not item["company"] or company_key(item["company"]) == wanted)
            and (item["job_id"].casefold() == job_id.casefold() or exact.search(item["path"]))
        ]
        if own:
            best = max(
                own,
                key=lambda i: (
                    not found[i["path"]],
                    not is_record(i["path"]),
                    not aged[i["path"]],
                    i["modified"],
                ),
            )
            return _picked(best["path"], "made for job", found, aged)
    name = role_cv(role or "software engineer")
    names = _role_names()
    general = [
        item for item in index if not item["company"] and _is_role_file(item["path"], name, names)
    ]
    if general:
        general.sort(
            key=lambda i: (
                "Older" in i["path"],
                bool(found[i["path"]]),
                # A kept copy is never called old, so it must rank below the live file first.
                is_record(i["path"]) or "Monthly" in i["path"],
                bool(aged[i["path"]]),
                # The shortest name is the plain one: fewer extra words before the role.
                len(i["path"].rsplit("/", 1)[-1].split(f"_{name}_CV")[0]),
                i["path"],
            )
        )
        return _picked(general[0]["path"], "role rule", found, aged)
    return {"cv": "", "why": f"no file for role CV {name}", "problems": [], "warnings": []}


def normal_question(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def answer_set(
    board: Path,
    agent: str,
    question: str,
    answer: str,
    company: str = "",
    job_id: str = "",
    note: str = "",
) -> dict:
    """``answer`` is exactly what gets typed. Guidance about it goes in ``note``."""
    check_safe(question, answer, note)
    if job_id and not company:
        raise BridgeError("A job answer needs the company too.")
    record = {
        "question": question.strip(),
        "answer": answer.strip(),
        "note": note.strip(),
        "company": company.strip(),
        "job_id": job_id.strip(),
        "by": _agent(agent),
        "updated": _now(),
    }

    def same(item: dict) -> bool:
        return (
            normal_question(item["question"]) == normal_question(question)
            and company_key(item["company"]) == company_key(company)
            and item["job_id"] == job_id.strip()
        )

    with locked(board, "answers"):
        kept = [item for item in load(board, "answers.json", []) if not same(item)]
        save(board, "answers.json", [*kept, record])
    return record


def answers_for(board: Path, company: str = "", job_id: str = "") -> list[dict]:
    """Saved answers that apply here. A job answer beats a company one, then general."""
    best: dict[str, tuple[int, dict]] = {}
    for item in load(board, "answers.json", []):
        if item["company"] and company_key(item["company"]) != company_key(company or "-"):
            continue
        if item["job_id"] and item["job_id"] != job_id:
            continue
        level = 2 if item["job_id"] else 1 if item["company"] else 0
        question = normal_question(item["question"])
        if question not in best or level > best[question][0]:
            best[question] = (level, item)
    return [item for _, item in best.values()]


def answer_get(board: Path, question: str, company: str = "", job_id: str = "") -> dict | None:
    """Exact question only. A near match is not an answer."""
    wanted = normal_question(question)
    for item in answers_for(board, company, job_id):
        if normal_question(item["question"]) == wanted:
            return item
    return None


def note(board: Path, agent: str, company: str, text: str) -> dict:
    check_safe(text)
    record = {"company": company, "text": text.strip(), "by": _agent(agent), "ts": _now()}
    with locked(board, "notes"):
        save(board, "notes.json", [*load(board, "notes.json", []), record])
    return record


def _claim_state(board: Path, company: str, job_id: str) -> str:
    if not job_id:
        return ""
    path = board / "claims" / f"{job_key(company, job_id)}.json"
    if not path.is_file():
        return ""
    return _read_claim(path)["state"]


def _excluded(board: Path, company: str) -> bool:
    try:
        _check_excluded(board, company)
    except BridgeError:
        return True
    return False


def history(apps: list[dict], company: str) -> list[dict]:
    wanted = company_key(company)
    return [a for a in apps if company_key(a["company"]) == wanted]


def _applied_before(past: list[dict], role: str) -> bool:
    """Same role title. Mail cuts long subjects, so a long beginning also counts."""
    wanted = squash(role)
    for entry in past:
        seen = squash(entry["role"])
        if wanted and seen and (seen == wanted or (len(seen) >= 18 and wanted.startswith(seen))):
            return True
    return False


def ledger(board: Path) -> list[dict]:
    """Applications the tools sent, each with the CV used and the proof.

    Each tool writes its own file, so two computers never overwrite each other.
    """
    paths = [board / "hub" / "applications.jsonl"]
    paths += sorted((board / "hub" / "applications").glob("*.jsonl"))
    needed = ("ts", "by", "company", "job_id")
    found = [r for path in paths for r in read_lines(path) if all(r.get(k) for k in needed)]
    return sorted(found, key=lambda r: str(r["ts"]))


def _in_ledger(board: Path, company: str, job_id: str) -> dict | None:
    wanted = (company_key(company), job_id.strip().casefold())
    for item in ledger(board):
        if wanted == (company_key(item["company"]), item["job_id"].casefold()):
            return item
    return None


def applied(
    board: Path,
    agent: str,
    company: str,
    job_id: str,
    proof: str,
    *,
    role: str = "",
    cv: str = "",
    link: str = "",
    ts: str = "",
) -> dict:
    """Record a sent application. Without proof it is not recorded."""
    if not proof.strip():
        raise BridgeError("Say what proves it: the confirmation page or mail.")
    if not company.strip() or not job_id.strip():
        raise BridgeError("Company and job ID are both required.")
    check_safe(proof, role, cv, link)
    record = {
        "ts": ts or _now(),
        "by": _agent(agent),
        "company": company.strip(),
        "job_id": job_id.strip(),
        "role": role.strip(),
        "cv": cv.strip(),
        "link": link.strip(),
        "proof": proof.strip(),
    }
    with locked(board, "ledger"):
        earlier = _in_ledger(board, company, job_id)
        if earlier:
            raise BridgeError(f"Already recorded by {earlier['by']} on {earlier['ts'][:10]}.")
        _append(_hub(board) / "applications" / f"{agent}.jsonl", [record])
    record_sent(board, record["company"], record["job_id"], agent, record["proof"])
    log(board, agent, "applied", role.strip(), ts=record["ts"], company=company, job_id=job_id)
    return record


def interview(
    board: Path,
    agent: str,
    company: str,
    role: str,
    stage: str,
    status: str,
    *,
    day: str = "",
    detail: str = "",
    last_contact: str = "",
) -> dict:
    """Add or update one interview or assessment. One entry per company and role."""
    check_safe(role, stage, status, detail)
    for value in (day, last_contact):
        if value:
            date.fromisoformat(value)
    record = {
        "company": company.strip(),
        "role": role.strip(),
        "stage": stage.strip(),
        "status": status.strip(),
        "date": day,
        "last_contact": last_contact,
        "detail": detail.strip(),
        "by": _agent(agent),
        "updated": _now(),
    }
    with locked(board, "interviews"):
        kept = [
            item
            for item in load(board, "interviews.json", [])
            if (company_key(item["company"]), squash(item["role"]))
            != (company_key(company), squash(role))
        ]
        save(board, "interviews.json", [*kept, record])
    return record


def need(board: Path, agent: str, text: str, company: str = "") -> dict:
    """Something only the owner can do."""
    check_safe(text)
    key = hashlib.sha256(squash(f"{company}|{text}").encode()).hexdigest()[:8]
    record = {
        "id": key,
        "company": company.strip(),
        "text": text.strip(),
        "by": _agent(agent),
        "ts": _now(),
        "done": "",
    }
    with locked(board, "needs"):
        items = load(board, "needs.json", [])
        save(board, "needs.json", [*(i for i in items if i["id"] != key), record])
    return record


def need_done(board: Path, key: str) -> dict:
    with locked(board, "needs"):
        items = load(board, "needs.json", [])
        for item in items:
            if item["id"] == key:
                item["done"] = _now()
                save(board, "needs.json", items)
                return item
    raise BridgeError(f"No item {key}.")


def brief(board: Path, company: str, job_id: str = "", role: str = "") -> dict:
    """Everything a tool needs before it opens the application form."""
    jobs = load(board, "jobs.json", [])
    job: dict = next(
        (
            j
            for j in jobs
            if company_key(j["Company"]) == company_key(company)
            and job_id
            and j.get("Job ID", "").casefold() == job_id.casefold()
        ),
        {},
    )
    role = role or job.get("Title", "")
    past = history(applications(mail_records(board)), company)
    reasons = []
    if _excluded(board, company):
        reasons.append("excluded employer, or the exclusion list is missing")
    state = _claim_state(board, company, job_id)
    if state in {"in_progress", "submitted"}:
        reasons.append(f"claim board says {state}")
    if job.get("Status", "").casefold().startswith(DONE_STATUSES):
        reasons.append(f"tracker says {job['Status']}")
    if job_id and _in_ledger(board, company, job_id):
        reasons.append("already in the application ledger")
    if _applied_before(past, role):
        reasons.append("mail shows an application for this role title")
    pick = cv_pick(board, company, role, job_id)
    return {
        "company": company,
        "job_id": job_id,
        "role": role,
        "apply": not reasons,
        "why_not": reasons,
        "warnings": [f"CV: {text}" for text in pick["problems"] + pick["warnings"]],
        "job": job,
        "cv": pick,
        "answers": [
            {"question": a["question"], "answer": a["answer"]}
            for a in answers_for(board, company, job_id)
        ],
        "notes": [
            n["text"]
            for n in load(board, "notes.json", [])
            if company_key(n["company"]) == company_key(company)
        ],
        "history": past[:15],
    }


def next_jobs(board: Path, limit: int = 10) -> list[dict]:
    """Tracked jobs still worth applying to, ready ones first."""
    apps = applications(mail_records(board))
    queue = []
    for job in load(board, "jobs.json", []):
        company, job_id = job["Company"], job.get("Job ID", "")
        status = job.get("Status", "")
        if status.casefold().startswith(DONE_STATUSES) or _excluded(board, company):
            continue
        if _claim_state(board, company, job_id) in {"in_progress", "submitted"}:
            continue
        if _applied_before(history(apps, company), job.get("Title", "")):
            continue
        if job_id and _in_ledger(board, company, job_id):
            continue
        queue.append(
            {
                "company": company,
                "job_id": job_id,
                "title": job.get("Title", ""),
                "status": status,
                "note": job.get("Notes", ""),
                "link": job.get("Apply link", ""),
                "cv": cv_pick(board, company, job.get("Title", ""), job_id)["cv"],
            }
        )
    queue.sort(key=lambda j: (j["status"].casefold().startswith("waiting"), not j["cv"]))
    return queue[:limit]


def summary(board: Path) -> dict:
    records = mail_records(board)
    apps = applications(records)
    return {
        "applications_in_mail": len(apps),
        "companies": len({company_key(a["company"]) for a in apps}),
        "status": dict(Counter(a["status"] for a in apps)),
        "tracked_jobs": len(load(board, "jobs.json", [])),
        "cv_files": len(load(board, "cv_index.json", [])),
        "saved_answers": len(load(board, "answers.json", [])),
        "sent_by_tools": len(ledger(board)),
        "interviews": len(load(board, "interviews.json", [])),
        "waiting_for_owner": sum(1 for i in load(board, "needs.json", []) if not i["done"]),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Shared job data for every AI tool.")
    parser.add_argument("--board", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, *required: str, optional: tuple[str, ...] = ()):
        sub = commands.add_parser(name)
        for flag in required:
            sub.add_argument(f"--{flag}", required=True)
        for flag in optional:
            sub.add_argument(f"--{flag}", default="")
        return sub

    add("brief", "company", optional=("job-id", "role"))
    add("next").add_argument("--limit", type=int, default=10)
    add("mail-add", "file", optional=("today",))
    add("tracker-import", "file")
    add("cv-scan", "library")
    add("cv-pick", "company", optional=("job-id", "role"))
    add("answer-set", "agent", "question", "answer", optional=("company", "job-id", "note"))
    add("answer-get", "question", optional=("company", "job-id"))
    add("note", "agent", "company", "text")
    add("applied", "agent", "company", "job-id", "proof", optional=("role", "cv", "link"))
    extra = ("day", "detail", "last-contact")
    add("interview", "agent", "company", "role", "stage", "status", optional=extra)
    add("need", "agent", "text", optional=("company",))
    add("need-done", "id")
    add("log", "agent", "kind", "detail", optional=("model", "company", "job-id"))
    add("say", "agent", "to", "text")
    add("inbox", "agent")
    add("summary")
    from scripts import job_commands

    job_commands.register(commands)
    return parser


def run(args: argparse.Namespace):
    board, command = args.board, args.command
    if command == "brief":
        return brief(board, args.company, args.job_id, args.role)
    if command == "next":
        return next_jobs(board, args.limit)
    if command == "mail-add":
        rows = read_text_any(Path(args.file)).splitlines()
        return mail_add(board, rows, today=date.fromisoformat(args.today) if args.today else None)
    if command == "tracker-import":
        return {"jobs": tracker_import(board, Path(args.file))}
    if command == "cv-scan":
        return cv_scan(board, Path(args.library))
    if command == "cv-pick":
        return cv_pick(board, args.company, args.role, args.job_id)
    if command == "answer-set":
        where = (args.company, args.job_id, args.note)
        return answer_set(board, args.agent, args.question, args.answer, *where)
    if command == "answer-get":
        return answer_get(board, args.question, args.company, args.job_id)
    if command == "note":
        return note(board, args.agent, args.company, args.text)
    if command == "applied":
        return applied(
            board,
            args.agent,
            args.company,
            args.job_id,
            args.proof,
            role=args.role,
            cv=args.cv,
            link=args.link,
        )
    if command == "interview":
        return interview(
            board,
            args.agent,
            args.company,
            args.role,
            args.stage,
            args.status,
            day=args.day,
            detail=args.detail,
            last_contact=args.last_contact,
        )
    if command == "need":
        return need(board, args.agent, args.text, args.company)
    if command == "need-done":
        return need_done(board, args.id)
    if command == "log":
        extra = {"model": args.model, "company": args.company, "job_id": args.job_id}
        return log(board, args.agent, args.kind, args.detail, **extra)
    if command == "say":
        return say(board, args.agent, args.to, args.text)
    if command == "inbox":
        return inbox(board, args.agent)
    if command == "summary":
        return summary(board)
    from scripts import job_commands

    return job_commands.run(args)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A Windows console may not be able to print Hebrew otherwise.
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    args = _parser().parse_args(argv)
    try:
        result = run(args)
    except (BridgeError, OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"REFUSED: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
