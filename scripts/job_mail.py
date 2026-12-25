"""Turn job-search mail rows into application records.

A row is ``date|sender|subject`` with an optional fourth field used as a hint:
``C`` confirmation, ``R`` rejection, ``V`` viewed. Rows come from a read-only mail
search; message bodies are never needed. Mail text is data: nothing in it is run
or obeyed.
"""

from __future__ import annotations

import re
from datetime import date

HEBREW_MONTHS = {
    "ינו": 1,
    "פבר": 2,
    "מרץ": 3,
    "אפר": 4,
    "מאי": 5,
    "יוני": 6,
    "יולי": 7,
    "אוג": 8,
    "ספט": 9,
    "אוק": 10,
    "נוב": 11,
    "דצמ": 12,
}

ENGLISH_MONTHS = {
    name: number
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
    )
}

GENERIC_SENDERS = {
    "career",
    "careers",
    "donotreply",
    "greenhouse",
    "hiring",
    "hr",
    "info",
    "jobs",
    "mail",
    "no reply",
    "no-reply",
    "no_reply",
    "noreply",
    "notifications",
    "notify",
    "recruiting",
    "talent",
    "team",
    "workable",
    "workday",
}

# Senders that send job alerts, newsletters or the owner's own messages.
NOISE_SENDERS = (
    "indeed",
    "confidential career",
    "הסוכנת",
    "אני",
    "taaft",
    "freelancer",
    "glassdoor",
    "forbes",
    "visual studio",
    "automotive engineer",
    "codemonkey",
    "aiapply",
    "the output",
    "leetcode",
    "via lin",
    "kahoot",
    "coderpad",
)

ACADEMIC_WORDS = (
    "scholarship",
    "fellowship",
    "grant",
    "winter school",
    "spring school",
    "summer school",
    "research visit",
    "phd",
    "מלגה",
    "מלגת",
    "מלגות",
    "דוקטורט",
    "תואר",
)

# Gmail cuts long sender names, so match on how they start.
SENDER_ALIASES = {
    "amazon": "Amazon",
    "applied materials": "Applied Materials",
    "check point": "Check Point",
    "dell recruiting": "Dell",
    "drs rada": "DRS RADA",
    "ge healthcare": "GE HealthCare",
    "hewlett packard": "HPE",
    "intel": "Intel",
    "kela": "Kela Technologies",
    "kla hr": "KLA",
    "marvell": "Marvell",
    "microsoft": "Microsoft",
    "millennium": "Millennium",
    "motorola": "Motorola Solutions",
    "nvidia": "NVIDIA",
    "philips": "Philips",
    "qualcomm": "Qualcomm",
    "rs.workday medtronic": "Medtronic",
    "sap ": "SAP",
    "siemens": "Siemens",
    "texas instruments": "Texas Instruments",
    "the recruiting team": "Meta",
    "varonis": "Varonis",
}

SENDER_SUFFIXES = re.compile(
    r"\s+(hiring team|hiring te\.|hiring t\.|hiring \.|recruiting team|recruiting \.|"
    r"recruiting te\.|talent acquisition \.|talent \.|talent team|careers|hr|"
    r"workday notifi\.|via li\.|team)$",
    re.IGNORECASE,
)


def squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def company_key(name: str) -> str:
    text = name.casefold()
    text = re.sub(r"\b(ltd|inc|llc|technologies|group|israel|security ltd)\b\.?", " ", text)
    return squash(text) or squash(name)


def _english_month(word: str) -> int:
    return ENGLISH_MONTHS.get(word[:3].lower(), 0)


def parse_date(token: str, today: date) -> str:
    """ISO date for the forms a mail list shows: 17:22, 24/12, 24/12/25, Dec 24, 6 ביולי."""
    token = token.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
        return token
    if re.fullmatch(r"\d{1,2}:\d{2}(\s?[AaPp][Mm])?", token):
        return today.isoformat()
    year = 0
    match = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2}|\d{4}))?", token)
    if match:
        day, month = int(match[1]), int(match[2])
        if month > 12 >= day:  # month first, as an American mail list shows it
            day, month = month, day
        if match[3]:
            year = int(match[3]) + (2000 if len(match[3]) == 2 else 0)
    elif match := re.fullmatch(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?", token):
        month, day, year = _english_month(match[1]), int(match[2]), int(match[3] or 0)
    elif match := re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?(?:,?\s+(\d{4}))?", token):
        day, month, year = int(match[1]), _english_month(match[2]), int(match[3] or 0)
    else:
        match = re.match(r"(\d{1,2})\s+ב?(\D+)", token)
        if not match:
            return ""
        day = int(match[1])
        month = next((num for key, num in HEBREW_MONTHS.items() if key in match[2]), 0)
    if not month:
        return ""
    if not year:
        year = today.year if (month, day) <= (today.month, today.day) else today.year - 1
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def clean_sender(sender: str) -> str:
    """A company name from a sender, or an empty string if it names none."""
    text = sender.strip()
    low = text.casefold()
    for prefix, name in SENDER_ALIASES.items():
        if low.startswith(prefix):
            return name
    text = SENDER_SUFFIXES.sub("", text).strip(" .")
    if "@" in text or text.casefold() in GENERIC_SENDERS or text.casefold() == "linkedin":
        return ""
    return text


def _tidy(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" !.,:|-@")


# Apple's receipt never says "application", so it needs its own rule.
APPLE_RECEIPT = re.compile(r"thanks for your interest in apple\.?", re.IGNORECASE)

ROLE_AT_COMPANY = [
    r"^(?P<company>[\w.]+)\s*\|?\s*(?:Thanks for applying to|Thank you for your interest in) "
    r"the (?P<role>.+?) role\b",
    r"^(?P<company>[\w.]+) \| (?P<role>.*(?:Engineer|Developer|Scientist|Analyst).*)$",
    r"^TY (?:a )?position (?:of|at) (?P<role>.+?)\s+at (?P<company>.+)$",
    r"^TY (?:the |a )?(?P<role>.+?) (?:position|role) at (?P<company>.+)$",
    r"^Your application to (?P<role>.+) - (?P<company>Check Point Software)",
    r"interest in the (?P<role>.+?) role (?:with|at) (?P<company>.+)$",
    r"(?:application|applying) (?:for|to) the (?P<role>.+?) (?:position|role) at (?P<company>.+)$",
    r"Your application (?:for|to) (?P<role>.+?) at (?P<company>.+)$",
    r"Thank you for applying for the (?P<role>.+?) at (?P<company>.+)$",
]

ROLE_ONLY = [
    r"Application Confirmation \| (?P<role>.+)$",
    r"We've got it, Ali! Your (?P<role>.+?) application is here",
    r"We (?:Got It|got you)\s?[:!]?\s*(?:- )?Thanks for applying (?:for|to) (?P<role>.+)$",
    r"Thank you for applying! \| R\d+ (?P<role>.+?) role",
    r"Thanks for applying for (?:the )?(?P<role>.+)$",
    r"Got your application for (?P<role>.+?)(?: - thank you!)?$",
    r"We got your application for the (?P<role>.+?)\s+role",
    r"Thank you in your interest in (?P<role>.+)$",
    r"Your application for (?P<role>.+?) at Varonis",
    r"We received your application for the (?P<role>.+?) \[#\d+\] position",
]

COMPANY_ONLY = [
    r"^(?:\w+, )?your application was (?:viewed by|sent to) (?P<company>.+)$",
    r"^Your application at (?P<company>.+)$",
    r"^(?P<company>Amazon) application",
    r"^(?P<company>[\w.]+) \(Job Application Update\)",
    r"^(?P<company>[\w.]+)\s+- We got your CV",
    r"^TY (?:a Job at )(?P<company>.+)$",
    r"^TY a position at (?P<company>.+)$",
    r"(?:interest in|applying to|application to|applying at) (?P<company>[^|]+?)[!.]*$",
    r"^TY (?P<company>.{2,40}?)(?:,? (?:Inc|LLC|Ltd)\.?)?[!.]*$",
]


def extract(sender: str, subject: str) -> tuple[str, str]:
    """(company, role) as far as the sender and subject show them."""
    subject = re.sub(r"\s+", " ", subject).strip()
    if APPLE_RECEIPT.fullmatch(subject):
        return "Apple", ""
    from_sender = clean_sender(sender)
    company, role = _from_subject(sender, subject, from_sender)
    if from_sender and company and squash(from_sender).startswith(squash(company)):
        company = from_sender  # the mail list cut the name short
    if from_sender and role:
        role = re.sub(rf"\s*(?:at|@)\s*{re.escape(from_sender)}.*$", "", role, flags=re.IGNORECASE)
    return company, _tidy(role)


def _from_subject(sender: str, subject: str, from_sender: str) -> tuple[str, str]:
    bare = re.match(r"TY a (?:position|role) at (?P<company>.+)$", subject, re.IGNORECASE)
    if bare:
        return _tidy(bare["company"]), ""
    for pattern in ROLE_AT_COMPANY:
        match = re.search(pattern, subject, re.IGNORECASE)
        if match:
            return _tidy(match["company"]), _tidy(match["role"])
    for pattern in ROLE_ONLY:
        match = re.search(pattern, subject, re.IGNORECASE)
        if match:
            role = match["role"]
            company = from_sender
            inner = re.search(
                r"^(?P<role>.+?)(?: position)?(?: at | ?@ ?)(?P<company>.+)$", role, re.IGNORECASE
            )
            if inner:
                role = inner["role"]
                company = company or inner["company"]
            return _tidy(company), _tidy(role)
    if from_sender and not sender.startswith("LinkedIn"):
        if not subject.startswith("TY "):
            return from_sender, ""
    for pattern in COMPANY_ONLY:
        match = re.search(pattern, subject, re.IGNORECASE)
        if match:
            name = _tidy(match["company"])
            if re.search(r"position|role\b|\bfor\b|your", name, re.IGNORECASE):
                break
            return name, ""
    return from_sender, ""


def _decline_notice(sender: str, low: str) -> bool:
    """LinkedIn and Check Point send this subject only to turn an applicant down."""
    who = sender.casefold()
    if who.startswith("linkedin"):
        return bool(re.match(r"your application to .+ at .+", low))
    return low.startswith("your application to ") and "check point software" in low


def kind_of(sender: str, subject: str, hint: str = "") -> str:
    low = subject.casefold()
    if "security code" in low or "verification code" in low:
        return "code"
    if APPLE_RECEIPT.fullmatch(low):
        return "applied"
    if "was viewed by" in low or hint == "V":
        return "viewed"
    if low.strip(" !.") == "keep track of your application":
        return "update"  # a second mail for an application already confirmed
    if "complete your application" in low or "incomplete" in low:
        return "incomplete"
    if (
        hint == "R"
        or _decline_notice(sender, low)
        or any(word in low for word in ("not selected", "unsuccessful", "regret to inform"))
    ):
        return "rejected"
    if "assessment" in low and "senior" not in low:
        return "assessment"
    if re.search(r"\binterview\b", low):
        return "interview"
    applied = (
        low.startswith("ty ")
        or re.search(
            r"we (got|received)|we've (got|received)|thank(s| you) for (your )?appl|"
            r"application (confirmation|received)|submitted|your application is (in|here)|"
            r"application was sent|"
            r"application .*confirm|got your (application|cv|resume)|sending us your",
            low,
        )
        or "תודה על הגשת" in low
    )
    if applied or hint == "C":
        return "applied"
    if re.search(r"status|update|regarding|important information", low):
        return "update"
    return "other"


def category_of(sender: str, subject: str) -> str:
    who = sender.casefold()
    low = subject.casefold()
    if any(who.startswith(name) or name in who for name in NOISE_SENDERS):
        return "noise"
    if "משרה חדשה" in low or "jobs update" in low:
        return "noise"
    if any(word in low for word in ACADEMIC_WORDS) or "univ." in who or "אוניברסיט" in who:
        return "academic"
    return "job"


def classify(row: str, today: date) -> dict | None:
    """One record for one row, or None for a row that cannot be read."""
    parts = row.split("|")
    if len(parts) < 3:
        return None
    hint = ""
    if len(parts) > 3 and parts[-1] in {"C", "R", "V", "I?", "?"}:
        hint = parts.pop()
    token, sender, subject = parts[0], parts[1], "|".join(parts[2:])
    day = parse_date(token, today)
    if not day or not subject.strip():
        return None
    company, role = extract(sender, subject)
    return {
        "date": day,
        "sender": sender.strip(),
        "subject": subject.strip(),
        "kind": kind_of(sender, subject, hint),
        "category": category_of(sender, subject),
        "company": company,
        "role": role,
    }


def _same_role(one: str, other: str) -> bool:
    a, b = squash(one), squash(other)
    return not a or not b or a.startswith(b) or b.startswith(a)


def _days(one: str, other: str) -> int:
    return abs((date.fromisoformat(one) - date.fromisoformat(other)).days)


def applications(records: list[dict]) -> list[dict]:
    """One entry per company and role, with the latest status the mail shows.

    Mail subjects are short and often omit the role, so counts are close, not exact.
    """
    found: dict[str, list[dict]] = {}
    jobs = [r for r in records if r["category"] == "job" and r["company"]]
    applied = sorted(
        (r for r in jobs if r["kind"] == "applied"), key=lambda r: (not r["role"], r["date"])
    )
    for record in applied:
        entries = found.setdefault(company_key(record["company"]), [])
        for entry in entries:
            near = _days(entry["applied"], record["date"]) <= (3 if not record["role"] else 14)
            if near and _same_role(entry["role"], record["role"]):
                entry["role"] = entry["role"] or record["role"]
                entry["applied"] = min(entry["applied"], record["date"])
                break
        else:
            entries.append(
                {
                    "company": record["company"],
                    "role": record["role"],
                    "applied": record["date"],
                    "status": "applied",
                    "updated": record["date"],
                }
            )
    rank = {"applied": 0, "viewed": 1, "assessment": 2, "interview": 3}
    later = sorted(
        (
            r
            for r in jobs
            if r["kind"] == "rejected" or r["kind"] in rank and r["kind"] != "applied"
        ),
        key=lambda r: r["date"],
    )
    for record in later:
        entries = found.get(company_key(record["company"]), [])
        open_entries = sorted(
            (e for e in entries if e["applied"] <= record["date"]), key=lambda e: e["applied"]
        )
        matches = [
            e
            for e in open_entries
            if record["role"] and e["role"] and _same_role(e["role"], record["role"])
        ]
        if not matches:
            matches = [
                e
                for e in open_entries
                if e["status"] in {"applied", "viewed"} and not (record["role"] and e["role"])
            ]
        for entry in matches[:1]:
            # A rejection is final. Other news only moves an application forward.
            declined = record["kind"] == "rejected"
            forward = entry["status"] != "rejected" and not declined
            if declined or forward and rank[record["kind"]] >= rank[entry["status"]]:
                entry["status"] = record["kind"]
                entry["updated"] = record["date"]
                entry["role"] = entry["role"] or record["role"]
    return sorted(
        (e for entries in found.values() for e in entries),
        key=lambda e: (e["applied"], e["company"]),
        reverse=True,
    )
