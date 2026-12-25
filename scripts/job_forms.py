"""Turn the labels of an application form into what to do with each field.

Facts come from the private ``hub/profile.json`` and saved answers. A label that
nothing covers comes back as ``ask``. Secrets and ID numbers are never filled.
"""

from __future__ import annotations

import re
from pathlib import Path

from scripts import job_hub, job_leads
from scripts.agent_bridge import BridgeError
from scripts.job_mail import company_key
from scripts.job_rules import location_verdict

PROFILE_KEYS = (
    "first_name", "last_name", "email", "phone", "city", "country", "linkedin", "github",
    "portfolio", "degree", "school", "field_of_study", "gpa", "authorized_countries",
    "tick_required_consent",
)  # fmt: skip
ALIASES = {
    "first_name": "first name|given name|שם פרטי",
    "last_name": "last name|family name|surname|שם משפחה",
    "full_name": "full name|name|your name|candidate name|first and last name|שם מלא|שם",
    "email": "email|email address|e mail|e mail address|confirm email|דואר אלקטרוני|אימייל|מייל",
    "phone": "phone|phone number|mobile|mobile phone|mobile number|telephone|contact number|"
    "טלפון|נייד|מספר טלפון",
    "city": "city|current city|city of residence|עיר",
    "location": "location|current location|location city",
    "country": "country|country of residence",
    "linkedin": "linkedin|linkedin profile|linkedin url|linkedin profile url|linked in",
    "github": "github|github url|github profile",
    "portfolio": "portfolio|portfolio url|website|personal website|personal site",
    "degree": "highest degree|degree|highest level of education|highest education",
    "school": "school|university|institution|school name",
    "field_of_study": "field of study|major|discipline",
    "gpa": "gpa|grade point average",
}
NEVER = re.compile(
    r"password|passcode|one.time (?:code|password|pin)|verification code|security code|\botp\b|"
    r"\bid (?:number|no\b)|identity (?:card|number)|national id|israeli id|teudat|passport|"
    r"social security|\bssn\b|\biban\b|bank (?:account|details|name|number|branch)|"
    r"credit card|card number|\bcvv\b|date of birth|birth ?date|תעודת זהות|מספר זהות|סיסמה|"
    r"קוד אימות|תאריך לידה|\bת\.?ז\b"
)
HUMAN = re.compile(r"captcha|not a robot|are you (?:a )?human")
RESUME = re.compile(r"\bresume\b|\bcv\b|curriculum vitae|קורות חיים")
RESUME_LABEL = re.compile(
    r"(?:upload |attach )?(?:your )?(?:resume|cv|קורות חיים)"
    r"(?: cv| resume| file| pdf| docx?| upload)*"
)
SPONSOR = re.compile(r"sponsor")
AUTHORISED = re.compile(
    r"authori[sz]ed to work|work authori[sz]ation|work permit|right to work|"
    r"legally (?:eligible|entitled|able)|eligible to work|אישור עבודה"
)
NEEDS = re.compile(
    r"\b(?:do|will|would|are) you\b.{0,40}\b(?:need|require)|"
    r"\brequir(?:e|ed|es|ing)\b.{0,40}(?:permit|visa|sponsor)|sponsorship (?:is )?required"
)
WITHOUT = re.compile(r"without\b.{0,60}(?:sponsor|visa|permit|restriction)")
COUNTRIES = {
    "israel": r"israel|ישראל",
    "united states": r"united states|\bamerica\b",
    "united kingdom": r"united kingdom|\bbritain\b|\bengland\b",
    "european union": r"european union|\beurope\b|\bschengen\b",
    "canada": r"canada",
    "germany": r"germany",
    "india": r"india",
    "poland": r"poland",
    "france": r"france",
    "netherlands": r"netherlands",
    "singapore": r"singapore",
    "australia": r"australia",
    "china": r"china",
}
DEMOGRAPHIC = re.compile(
    r"gender|\bsex\b|ethnic|\brace\b|hispanic|veteran|disabilit|sexual orientation|pronoun|מגדר"
)
SALARY = re.compile(r"salary|compensation|expected pay|pay expectation|שכר")
NOTICE = re.compile(r"notice period|start date|earliest start|available to start|when can you")
CONSENT = re.compile(
    r"\bi (?:agree|consent|acknowledge|accept|have read|confirm)\b|consent|privacy|"
    r"terms (?:of|and|&)|\bgdpr\b|data protection|מסכים|מאשר"
)
MARKETING = re.compile(
    r"marketing|newsletter|talent (?:community|pool|network)|future (?:opportunit|opening|role)|"
    r"promotion|job alerts|sms updates|offers|updates about"
)


def profile_set(board: Path, agent: str, key: str, value: str) -> dict:
    if key not in PROFILE_KEYS:
        raise BridgeError(f"Profile keys: {', '.join(PROFILE_KEYS)}.")
    job_hub.check_safe(value)
    job_hub._agent(agent)
    with job_hub.locked(board, "profile"):
        profile = job_hub.load(board, "profile.json", {})
        profile[key] = value.strip()
        job_hub.save(board, "profile.json", profile)
    return profile


def _normal(label: str) -> str:
    """A label without markers and lead-ins such as "please enter your"."""
    text = re.sub(r"\((?:optional|required)\)|\*", " ", label.casefold())
    text = " ".join(re.sub(r"[^\w\s]", " ", text).split())
    return re.sub(r"^(?:please )?(?:(?:enter|provide|confirm|type) )?(?:your )?", "", text)


def _countries(label: str) -> set[str]:
    found = {name for name, pattern in COUNTRIES.items() if re.search(pattern, label.casefold())}
    # "US" only in capitals, so that the word "us" is not read as a country.
    if re.search(r"\bU\.?S\.?A?\b", label):
        found.add("united states")
    if re.search(r"\bU\.?K\b", label):
        found.add("united kingdom")
    if re.search(r"\bEU\b", label):
        found.add("european union")
    return found


def _work_rights(label: str, profile: dict, job_location: str) -> dict:
    low = label.casefold()
    allowed = {
        c.strip().casefold() for c in str(profile.get("authorized_countries", "")).split(",")
    }
    allowed.discard("")
    asked = _countries(label)
    if not asked and location_verdict(job_location) == "ok":
        asked = {"israel"}
    if not asked or not asked <= allowed:
        return {"action": "ask", "why": "work rights outside the saved countries, or unknown"}
    if WITHOUT.search(low):
        return {"action": "fill", "value": "Yes", "from": "profile"}
    if NEEDS.search(low):
        if AUTHORISED.search(low) and SPONSOR.search(low) and " and " in low:
            return {"action": "ask", "why": "two questions in one"}
        return {"action": "fill", "value": "No", "from": "profile"}
    if SPONSOR.search(low):
        return {"action": "ask", "why": "unclear sponsorship question"}
    return {"action": "fill", "value": "Yes", "from": "profile"}


def _saved(board, label: str, company: str, job_id: str) -> dict | None:
    """The saved answer for this question, also when it names the company."""
    found = job_hub.answer_get(board, label, company, job_id)
    if found or not company:
        return found
    generic = re.sub(rf"\b{re.escape(company)}\b", "this company", label, flags=re.IGNORECASE)
    return job_hub.answer_get(board, generic, company, job_id) if generic != label else None


def _from_saved(saved: dict) -> dict:
    result = {"action": "fill", "value": saved["answer"], "from": "saved answer"}
    if saved.get("note"):
        result["note"] = saved["note"]
    return result


def _upload(board, company: str, job_id: str, job: dict) -> dict:
    pick = job_hub.cv_pick(board, company, job.get("title", ""), job_id)
    if not pick["cv"] or pick.get("problems"):
        why = "; ".join(pick.get("problems", [])) or pick["why"]
        return {"action": "ask", "why": f"no checked CV file: {why}", "value": pick["cv"]}
    return {"action": "upload", "value": pick["cv"], "from": pick["why"]}


def _one(board, field: dict, profile: dict, company: str, job_id: str, job: dict) -> dict:
    label = str(field.get("label", "")).strip()
    low, plain = label.casefold(), _normal(label)
    required = bool(field.get("required")) or "*" in label
    kind = str(field.get("type", "")).casefold()
    if NEVER.search(low) or kind == "password":
        return {"action": "never", "why": "only the owner may type this"}
    if HUMAN.search(low):
        return {"action": "stop", "why": "a human check is for the owner"}
    if "cover letter" in low:
        if not required:
            return {"action": "blank", "why": "optional"}
        return {"action": "write", "why": "short, specific, only facts from the chosen CV"}
    if RESUME_LABEL.fullmatch(plain) or (kind == "file" and RESUME.search(low)):
        return _upload(board, company, job_id, job)
    saved = _saved(board, label, company, job_id)
    if AUTHORISED.search(low) or SPONSOR.search(low):
        # A saved answer counts only when it is clearly about the same country.
        here = location_verdict(job.get("location", "")) == "ok"
        if saved and (_countries(label) or here):
            return _from_saved(saved)
        return _work_rights(label, profile, job.get("location", ""))
    if CONSENT.search(low) and kind not in {"text", "textarea", "number"}:
        if MARKETING.search(low) or not required:
            return {"action": "untick", "why": "optional or marketing"}
        if str(profile.get("tick_required_consent", "")).casefold() == "yes":
            return {"action": "tick", "from": "profile"}
        return {"action": "ask", "why": "consent needs the owner"}
    for pattern, text in ((SALARY, "Negotiable"), (NOTICE, "To be discussed")):
        if pattern.search(low):
            if not required:
                return {"action": "blank", "why": "optional"}
            if kind in {"number", "date"}:
                return {"action": "ask", "why": f"a {kind} is required"}
            return (
                _from_saved(saved) if saved else {"action": "fill", "value": text, "from": "rule"}
            )
    if saved:
        return _from_saved(saved)
    if DEMOGRAPHIC.search(low):
        return {"action": "fill", "value": "Prefer not to say", "from": "rule"}
    for key, names in ALIASES.items():
        if plain not in names.split("|"):
            continue
        if key == "full_name":
            parts = [profile.get("first_name"), profile.get("last_name")]
            value = " ".join(str(part) for part in parts) if all(parts) else ""
        elif key == "location":
            parts = [profile.get("city"), profile.get("country")]
            # A field that asks for the city is not answered by the country alone.
            known = profile.get("city") or "city" not in plain
            value = ", ".join(v for v in parts if v) if known else ""
        else:
            value = profile.get(key, "")
        if value:
            return {"action": "fill", "value": value, "from": "profile"}
    if not required:
        return {"action": "blank", "why": "optional and nothing saved"}
    return {"action": "ask", "why": "no saved answer"}


def _job(board: Path, company: str, job_id: str) -> dict:
    """Title and location of this job, from the tracker or from a lead."""
    if not job_id:
        return {}
    for item in job_hub.load(board, "jobs.json", []):
        if item.get("Job ID", "").casefold() == job_id.casefold() and (
            not company or company_key(item["Company"]) == company_key(company)
        ):
            return {"title": item.get("Title", ""), "location": item.get("Location", "")}
    for lead in job_leads.read_all(board):
        if lead["job_id"].casefold() == job_id.casefold() and (
            not company or company_key(lead["company"]) == company_key(company)
        ):
            return {"title": lead["title"], "location": lead["location"]}
    return {}


def fill(
    board: Path, fields: list, company: str = "", job_id: str = "", location: str = ""
) -> dict:
    """``fields`` holds labels, or objects with label, required and type.

    ``can_submit`` is false while any field needs the owner.
    """
    profile = job_hub.load(board, "profile.json", {})
    job = _job(board, company, job_id)
    if location:
        job["location"] = location
    plan = []
    for field in fields:
        item = field if isinstance(field, dict) else {"label": str(field)}
        result = _one(board, item, profile, company, job_id, job)
        plan.append({"label": str(item.get("label", "")), **result})
    blockers = [p["label"] for p in plan if p["action"] in {"ask", "stop", "never"}]
    return {"can_submit": bool(plan) and not blockers, "blockers": blockers, "fields": plan}
