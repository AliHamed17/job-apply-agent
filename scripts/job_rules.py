"""What makes a posting worth applying to, and what a CV says. Pure functions, no files."""

from __future__ import annotations

import re
from datetime import date, timedelta

DEFAULT_RULES = {
    "skip_titles": ["staff", "principal", "lead", "manager", "director", "head of", "vp", "chief"]
    + ["ראש צוות", "מנהל"],
    "stretch_titles": ["senior", "sr", "expert", "architect", "בכיר"],
    "skip_years": 5,
    "stretch_years": 3,
}

IN_SCOPE = re.compile(
    r"software|developer|engineer|programmer|embedded|firmware|validation|verification|\bqa\b|"
    r"quality|\btest|automation|devops|ci/cd|\bsystems?\b|integration|algorithm|signal|\bphy\b|"
    r"\bdsp\b|wireless|\brf\b|communication|network|infrastructure|\bsre\b|reliability|platform|"
    r"machine learning|\bml\b|\bai\b|data scien|research|\bstudent\b|\bintern\b|"
    r"מפתח|תוכנה|מהנדס|בודק|בדיקות|אוטומציה"
)
OUT_OF_SCOPE = re.compile(
    r"\bsales\b|marketing|recruit|talent|\bhr\b|human resources|account executive|finance|"
    r"accounting|\blegal\b|counsel|mechanical|civil engineer|chemical|industrial engineer|buyer|"
    r"procurement|customer success|business development|product designer|graphic|\bux\b|"
    r"office manager|packaging|manufacturing|מכירות|שיווק|גיוס"
)

ISRAEL = (
    "israel|tel aviv|tel-aviv|haifa|herzliya|herzlia|petah tikva|petach tikva|petah-tikva|"
    "ra'anana|raanana|kfar saba|kfar sava|netanya|jerusalem|beer sheva|be'er sheva|beersheba|"
    "rehovot|rishon|hod hasharon|yokneam|yoqneam|caesarea|ramat gan|bnei brak|givatayim|holon|"
    "modiin|modi'in|ashdod|nazareth|rosh haayin|rosh ha'ayin|or yehuda|lod|ness ziona|matam|"
    "tirat carmel|yavne|karmiel|migdal haemek|kiryat gat|airport city|yakum"
)
ISRAEL_HE = (
    "ישראל|תל אביב|חיפה|הרצליה|פתח תקווה|ירושלים|באר שבע|רעננה|נתניה|רחובות|"
    "כפר סבא|הוד השרון|יקנעם|קיסריה|רמת גן"
)
ABROAD = (
    "usa|united states|new york|san francisco|california|austin|boston|seattle|united kingdom|"
    "uk|london|germany|berlin|munich|france|paris|india|bangalore|bengaluru|hyderabad|pune|china|"
    "shanghai|beijing|japan|tokyo|poland|warsaw|krakow|romania|bucharest|ukraine|kyiv|spain|"
    "madrid|barcelona|portugal|lisbon|netherlands|amsterdam|ireland|dublin|italy|canada|toronto|"
    "vancouver|singapore|australia|sydney|brazil|mexico|argentina|cyprus|greece|bulgaria|sofia|"
    "czech|prague|hungary|budapest|serbia|belgrade|switzerland|zurich|sweden|stockholm|austria|"
    "vienna|denmark|finland|norway|belgium|turkey|dubai|south africa|korea|seoul|taiwan|vietnam|"
    "philippines|costa rica|colombia|chile|armenia|emea|apac|latam|chicago|atlanta|denver|"
    "dallas|san jose|santa clara|sunnyvale|mountain view|san diego|los angeles|portland|"
    "raleigh|phoenix|washington"
)

NUMBERS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
NUMBERS += ["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen"]
HEBREW_NUMBERS = {"שנתיים": 2, "שלוש שנים": 3, "ארבע שנים": 4, "חמש שנים": 5}
SOFT = re.compile(r"advantage|nice to have|preferred|\ba plus\b|bonus|יתרון")
HISTORY = re.compile(
    r"founded|for over|for more than|we have been|in business|history of|years of innovation|"
    r"(?:last|past|next)\s+\w+\s+years|years old"
)
YEARS = re.compile(
    r"\b(\d{1,2}|" + "|".join(NUMBERS[1:]) + r")\s*\+?\s*"
    r"(?:(?:-|–|—|to)\s*\d{1,2}\s*)?\+?\s*(?:years?|yrs?)\b['’]?"
)
YEARS_HE = re.compile(r"(\d{1,2})\s*\+?\s*(?:[-–]\s*\d{1,2}\s*)?שנ(?:ים|ות|ה)")
ABOUT_WORK = re.compile(r"experien|ניסיון|^\s*(?:of|in|with|as|working|developing|hands)")

SKILLS = {
    "Python": r"python",
    "C++": r"c\+\+",
    "C": r"(?<![\w+#.-])c(?![\w+#'-])",
    "Java": r"java(?!script)",
    "Go": r"golang",
    "Rust": r"rust",
    "Bash": r"bash|shell script",
    "Linux": r"linux",
    "Git": r"git(?:hub|lab)?",
    "Jenkins": r"jenkins",
    "CI/CD": r"ci/cd|ci\\cd|continuous integration",
    "Docker": r"docker",
    "Kubernetes": r"kubernetes|k8s",
    "AWS": r"aws",
    "SQL": r"sql|postgresql|mysql",
    "REST": r"rest(?:ful)? api",
    "pytest": r"pytest",
    "Selenium": r"selenium|playwright",
    "Embedded": r"embedded",
    "Firmware": r"firmware",
    "RTOS": r"rtos",
    "Microcontrollers": r"microcontrollers?|mcu",
    "ARM": r"arm(?: cortex)?",
    "FPGA": r"fpga",
    "Verilog": r"verilog|systemverilog",
    "UART/SPI/I2C": r"uart|spi|i2c",
    "TCP/IP": r"tcp/ip|tcp|udp",
    "Networking": r"networking|ethernet",
    "LTE": r"lte|4g",
    "5G": r"5g",
    "Open RAN": r"open ran|o-ran",
    "Bluetooth": r"bluetooth|ble",
    "Wi-Fi": r"wi-?fi|802\.11",
    "RF": r"rf",
    "Signal processing": r"signal processing|dsp",
    "MATLAB": r"matlab",
    "Machine learning": r"machine learning|deep learning",
    "PyTorch": r"pytorch",
    "TensorFlow": r"tensorflow",
    "LLM": r"llms?|large language models?",
    "Test automation": r"test automation|automation tests?|automated test(?:s|ing)?",
    "Validation": r"validation|verification",
}


def _word(words: str, text: str) -> bool:
    return re.search(rf"(?<![a-z])(?:{words})(?![a-z])", text) is not None


def in_scope(title: str) -> bool:
    low = title.casefold()
    return bool(IN_SCOPE.search(low)) and not OUT_OF_SCOPE.search(low)


def location_verdict(location: str) -> str:
    """``ok`` (Israel), ``outside`` or ``unknown``. Israel wins when both are listed."""
    low = (location or "").casefold()
    if _word(ISRAEL, low) or re.search(ISRAEL_HE, low):
        return "ok"
    if _word(ABROAD, low) or re.search(r",\s*[A-Z]{2}\b(?<!IL)", location or ""):
        return "outside"
    return "unknown"


def years_required(text: str) -> int | None:
    """The strictest minimum years of experience a posting asks for, if it says."""
    found = []
    for sentence in re.split(r"[\n\r•;]|(?<=[.!?])\s+", (text or "").casefold()):
        if SOFT.search(sentence) or HISTORY.search(sentence):
            continue
        for match in YEARS.finditer(sentence):
            after = sentence[match.end() :]
            if not (ABOUT_WORK.search(after) or "experien" in sentence):
                continue
            raw = match[1]
            found.append(int(raw) if raw.isdigit() else NUMBERS.index(raw))
        if "ניסיון" in sentence:
            found += [int(number) for number in YEARS_HE.findall(sentence)]
            found += [value for words, value in HEBREW_NUMBERS.items() if words in sentence]
    found = [value for value in found if value <= 25]
    return max(found) if found else None


def evaluate(job: dict, rules: dict | None = None, today: date | None = None) -> dict:
    """``apply``, ``stretch``, ``check`` or ``skip``, with the reasons."""
    rules = {**DEFAULT_RULES, **(rules or {})}
    today = today or date.today()
    title = str(job.get("title", ""))
    low = title.casefold()
    skip, stretch, check = [], [], []
    if not in_scope(title):
        skip.append("not one of your roles")
    skip += [f"title says {word}" for word in rules["skip_titles"] if _word(re.escape(word), low)]
    place = location_verdict(str(job.get("location", "")))
    if place == "outside":
        skip.append("outside Israel")
    elif place == "unknown":
        check.append("location not stated")
    years = years_required(f"{title}\n{job.get('description', '')}")
    if years is not None and years >= rules["skip_years"]:
        skip.append(f"asks for {years}+ years")
    elif years is not None and years >= rules["stretch_years"]:
        stretch.append(f"asks for {years} years")
    stretch += [
        f"title says {word}" for word in rules["stretch_titles"] if _word(re.escape(word), low)
    ]
    verdict = "skip" if skip else "stretch" if stretch else "check" if check else "apply"
    score = {"apply": 70, "check": 55, "stretch": 40, "skip": 0}[verdict]
    try:
        age = (today - date.fromisoformat(str(job.get("posted", ""))[:10])).days
    except ValueError:
        age = None
    if age is not None and verdict != "skip":
        score += 15 if age <= 2 else 8 if age <= 7 else -10 if age > 30 else 0
    reasons = skip or [*stretch, *check]
    return {"verdict": verdict, "reasons": reasons, "years": years, "score": score}


def find_skills(text: str) -> list[str]:
    """Named skills that appear in a CV or a posting."""
    low = " ".join((text or "").casefold().split())
    return [
        name
        for name, pattern in SKILLS.items()
        if re.search(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9+#])", low)
    ]


def _count(value: int, unit: str) -> str:
    words = NUMBERS[value] if value < len(NUMBERS) else str(value)
    return f"{words} {unit}" + ("" if value == 1 else "s")


def tenure_span(rule: dict, today: date) -> str:
    """For example ``two years and five months``, one month after the rule's ``as_of``.

    With ``early_days`` the next month's words count already in the last days of a month,
    so the CVs are ready before the month turns.
    """
    today = today + timedelta(days=int(rule.get("early_days", 0)))
    year, month = (int(part) for part in rule["as_of"].split("-")[:2])
    total = rule["years"] * 12 + rule["months"] + (today.year - year) * 12 + today.month - month
    years, months = divmod(max(total, 0), 12)
    parts = [_count(years, "year")] if years else []
    if months or not years:
        parts.append(_count(months, "month"))
    return " and ".join(parts)


def tenure_changes_on(rule: dict, today: date) -> date:
    """The next day on which ``tenure_span`` gives different words."""
    early = timedelta(days=int(rule.get("early_days", 0)))
    month = ((today + early).replace(day=1) + timedelta(days=32)).replace(day=1)
    return month - early


def is_record(path: str) -> bool:
    """A CV kept as it was sent in a past month. It is never rewritten or called old."""
    return any(part.startswith("Monthly_Updates") for part in path.split("/")[:-1])


def _loose(words: str) -> str:
    """A pattern for ``words`` that does not care where the spaces are."""
    return r"\s*".join(map(re.escape, "".join(words.split())))


def tenure_sentences(rule: dict) -> list[re.Pattern]:
    """One pattern for each way the owner's CVs say the time in the current job.

    ``text`` is the sentence and ``also`` lists other phrasings, each with ``{span}`` where the
    duration stands. The group ``span`` is that duration and the groups after it are its words.
    The same words about an earlier job do not match. Spaces are optional because justified
    PDF lines draw each space as a gap, not as a character.
    """
    number = r"(\d{1,2}|" + "|".join(NUMBERS) + r")"
    years = rf"{number}\s*(years?)(?:\s*(and)\s*{number}\s*(months?))?"
    span = rf"(?P<span>{years}|{number}\s*(months?))"
    patterns = []
    for template in [rule["text"], *rule.get("also", [])]:
        before, _, after = template.partition("{span}")
        parts = [_loose(before), span, _loose(after)]
        patterns.append(re.compile(r"\s*".join(part for part in parts if part), re.IGNORECASE))
    return patterns


def tenure_found(rule: dict, text: str) -> str:
    """The span a CV states in the owner's tenure sentence, or an empty string.

    When its phrasings disagree, every span is returned, joined by `` / ``.
    """
    low = " ".join((text or "").casefold().split())
    spans = [match["span"] for pattern in tenure_sentences(rule) for match in pattern.finditer(low)]
    return " / ".join(dict.fromkeys(spans))
