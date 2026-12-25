"""Finding, filling, teamwork and the MCP server. All names and numbers are invented."""

import io
import json
import shutil
import subprocess
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from scripts import (
    job_commands,
    job_dashboard,
    job_find,
    job_forms,
    job_hub,
    job_insights,
    job_leads,
    job_mail,
    job_mcp,
    job_rules,
    job_tasks,
)
from scripts.agent_bridge import BridgeError, claim, report

TODAY = date(2026, 12, 26)
PROFILE = {
    "first_name": "Sam",
    "last_name": "Sample",
    "email": "sam.sample@example.com",
    "phone": "+972 50 000 0000",
    "country": "Israel",
    "authorized_countries": "Israel",
}


@pytest.fixture
def board(tmp_path):
    folder = tmp_path / "board"
    (folder / "hub").mkdir(parents=True)
    (folder / "excluded_employers.txt").write_text("Blocked Corp\n", encoding="utf-8")
    return folder


def lead(**changes) -> dict:
    record = {
        "company": "Acme",
        "title": "Software Engineer",
        "location": "Haifa, Israel",
        "link": "https://jobs.example.com/acme/1001",
        "job_id": "1001",
        "posted": "2026-12-25",
        "description": "Python and Linux. 1 year of experience.",
    }
    return {**record, **changes}


def index(board, *items) -> None:
    base = {"company": "", "job_id": "", "modified": "2026-12-01", "problems": [], "skills": []}
    job_hub.save(board, "cv_index.json", [{**base, **item} for item in items])


# --- rules ---


@pytest.mark.parametrize(
    ("text", "years"),
    [
        ("5+ years of experience in C++", 5),
        ("3-5 years of relevant experience", 3),
        ("At least two years' hands-on experience", 2),
        ("Experience: 4 yrs in validation", 4),
        ("1+ years in software development. 6 years of experience is an advantage", 1),
        ("We were founded 20 years ago. 2 years experience required.", 2),
        ("For over 30 years we have led experience design", None),
        ("The project runs for the next three years", None),
        ("ניסיון של 3 שנים לפחות בפיתוח", 3),
        ("ניסיון של שנתיים בבדיקות", 2),
        ("ניסיון של 5 שנים - יתרון", None),
        ("No experience needed", None),
    ],
)
def test_years_required(text, years):
    assert job_rules.years_required(text) == years


@pytest.mark.parametrize(
    ("location", "verdict"),
    [
        ("Haifa, Israel", "ok"),
        ("Tel Aviv-Yafo", "ok"),
        ("תל אביב", "ok"),
        ("London, UK or Herzliya, Israel", "ok"),
        ("Austin, TX", "outside"),
        ("Chicago, IL", "outside"),
        ("Bangalore, India", "outside"),
        ("Remote", "unknown"),
        ("", "unknown"),
    ],
)
def test_locations(location, verdict):
    assert job_rules.location_verdict(location) == verdict


@pytest.mark.parametrize(
    ("changes", "verdict"),
    [
        ({}, "apply"),
        ({"title": "Sales Engineer"}, "skip"),
        ({"title": "Mechanical Engineer"}, "skip"),
        ({"title": "Staff Software Engineer"}, "skip"),
        ({"title": "Software Team Lead"}, "skip"),
        ({"title": "Senior Software Engineer"}, "stretch"),
        ({"description": "7 years of experience"}, "skip"),
        ({"description": "3 years of experience"}, "stretch"),
        ({"location": "Berlin, Germany"}, "skip"),
        ({"location": ""}, "check"),
    ],
)
def test_verdicts(changes, verdict):
    assert job_rules.evaluate(lead(**changes), today=TODAY)["verdict"] == verdict


def test_newer_postings_rank_higher():
    new = job_rules.evaluate(lead(), today=TODAY)["score"]
    old = job_rules.evaluate(lead(posted="2026-10-01"), today=TODAY)["score"]
    assert new > old
    assert job_rules.evaluate(lead(posted="soon"), today=TODAY)["score"] == 70


def test_skills_are_whole_words():
    found = job_rules.find_skills("We use C++, C and JavaScript with Jenkins CI/CD on Linux")
    assert {"C++", "C", "Jenkins", "CI/CD", "Linux"} <= set(found)
    assert "Java" not in found
    assert "C" not in job_rules.find_skills("C++ only")


def test_tenure_moves_with_the_month():
    rule = {"as_of": "2026-12", "years": 2, "months": 4, "text": "{span} at Example."}
    assert job_rules.tenure_span(rule, date(2026, 12, 31)) == "two years and four months"
    assert job_rules.tenure_span(rule, date(2027, 1, 1)) == "two years and five months"
    assert job_rules.tenure_span(rule, date(2027, 8, 1)) == "three years"
    assert job_rules.tenure_found(rule, "Two years and four months at Example.") == (
        "two years and four months"
    )
    assert job_rules.tenure_found(rule, "Nothing here") == ""


def test_an_old_tenure_line_warns_but_never_blocks(board):
    rule = {"as_of": "2026-12", "years": 2, "months": 4, "text": "{span} at Example."}
    job_hub.save(board, "cv_rules.json", {"tenure": rule})
    item = {"problems": [], "tenure": "two years and four months"}
    assert job_hub.cv_warnings(board, item, date(2026, 12, 30)) == []
    assert job_hub.cv_warnings(board, item, date(2027, 1, 2)) == [
        "tenure would now be two years and five months"
    ]
    index(board, {"path": "Sam_Software_Engineer_CV.pdf", "tenure": "one year"})
    pick = job_hub.cv_pick(board, "Acme", "Software Engineer")
    assert pick["problems"] == [] and pick["warnings"]


# --- leads and the queue ---


def test_leads_are_stored_once(board):
    assert job_leads.add(board, "perplexity", [lead()])["added"] == 1
    again = lead(job_id="", link="https://jobs.example.com/acme/1001?utm_source=x&gh_src=y")
    result = job_leads.add(board, "chatgpt", [again, lead(company=""), "not a record"])
    assert result == {"added": 0, "already_known": 1, "unusable": 2}


def test_a_dropped_file_counts_and_bad_lines_are_ignored(board):
    drop = board / "hub" / "leads" / "chatgpt-2026-12-26.jsonl"
    drop.parent.mkdir(parents=True)
    drop.write_text(json.dumps(lead()) + "\nnot json\n", encoding="utf-8")
    assert [item["company"] for item in job_leads.read_all(board)] == ["Acme"]


def test_only_https_links_are_kept_and_missing_ids_are_stable(board):
    item = job_leads.clean(lead(job_id="", link="javascript:alert(1)"))
    assert item["link"] == ""
    assert item["job_id"].startswith("L-")
    assert item["job_id"] == job_leads.clean(lead(job_id="", link=""))["job_id"]


def test_the_queue_ranks_and_filters(board):
    job_hub.answer_set(board, "claude-pc", "Country", "Israel")
    job_leads.add(
        board,
        "perplexity",
        [
            lead(),
            lead(job_id="2", link="", title="Senior Software Engineer"),
            lead(job_id="3", link="", company="Blocked Corp"),
            lead(job_id="4", link="", location="Paris, France"),
            lead(job_id="5", link="", title="QA Engineer"),
        ],
    )
    claim(board, "Acme", "5", "codex")
    result = job_leads.queue(board, today=TODAY)
    assert [j["job_id"] for j in result["ready"]] == ["1001", "2"]
    assert [j["verdict"] for j in result["ready"]] == ["apply", "stretch"]
    assert result["skipped"] == {
        "excluded employer": 1,
        "outside Israel": 1,
        "already applied or claimed": 1,
    }
    assert result["remaining_today"] == 34


def test_the_same_title_sent_before_is_checked_not_repeated(board):
    job_hub.applied(
        board, "claude-pc", "Acme", "900", "confirmation page", role="Software Engineer"
    )
    job_leads.add(board, "perplexity", [lead()])
    ready = job_leads.queue(board, today=TODAY)["ready"]
    assert ready[0]["verdict"] == "check"
    assert "same title" in ready[0]["reasons"][0]


def test_a_sent_application_also_marks_the_claim_board(board):
    job_hub.applied(board, "claude-pc", "Acme", "900", "confirmation page")
    with pytest.raises(BridgeError, match="submitted"):
        claim(board, "Acme", "900", "codex")
    assert job_leads.remaining_today(board) == 34


def test_two_computers_write_separate_ledger_files(board):
    job_hub.applied(board, "claude-pc", "Acme", "1", "mail")
    job_hub.applied(board, "codex", "Acme", "2", "mail")
    assert {p.name for p in (board / "hub" / "applications").iterdir()} == {
        "claude-pc.jsonl",
        "codex.jsonl",
    }
    with pytest.raises(BridgeError, match="Already recorded"):
        job_hub.applied(board, "codex", "Acme Ltd", "1", "mail")


def test_an_unreadable_claim_stops_the_run(board):
    claim(board, "Acme", "1", "codex")
    next((board / "claims").glob("*.json")).write_text("{half", encoding="utf-8")
    with pytest.raises(BridgeError, match="not readable"):
        claim(board, "Acme", "2", "codex")


def test_the_daily_limit_holds_with_parallel_claims(board):
    results = []

    def take(number):
        try:
            claim(board, "Acme", str(number), "codex", limit=5)
            results.append(True)
        except BridgeError:
            results.append(False)

    threads = [threading.Thread(target=take, args=(n,)) for n in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(results) == 5


def test_parallel_answers_are_all_kept(board):
    threads = [
        threading.Thread(target=job_hub.answer_set, args=(board, "codex", f"Q{n}", "Yes"))
        for n in range(20)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(job_hub.load(board, "answers.json", [])) == 20


def test_a_half_synced_file_is_never_overwritten(board):
    (board / "hub" / "answers.json").write_text("[{", encoding="utf-8")
    with pytest.raises(BridgeError, match="not readable"):
        job_hub.answer_set(board, "codex", "Question", "Yes")
    assert (board / "hub" / "answers.json").read_text(encoding="utf-8") == "[{"


def test_powershell_utf16_files_are_read(board, tmp_path):
    path = tmp_path / "leads.json"
    path.write_text(json.dumps([lead()]), encoding="utf-16")
    assert job_commands._records(path)[0]["company"] == "Acme"


def test_a_plain_title_does_not_get_a_narrower_cv(board):
    index(
        board,
        {"path": "Master/Sam_Sample_Embedded_Software_Engineer_CV.pdf"},
        {"path": "Master/Sam_Sample_Junior_Software_Engineer_CV.pdf"},
        {"path": "Master/Sam_Sample_Software_Engineer_CV.pdf"},
    )
    pick = job_hub.cv_pick(board, "Acme", "Software Engineer")
    assert pick["cv"] == "Master/Sam_Sample_Software_Engineer_CV.pdf"
    pick = job_hub.cv_pick(board, "Acme", "Embedded Software Engineer")
    assert pick["cv"] == "Master/Sam_Sample_Embedded_Software_Engineer_CV.pdf"
    index(board, {"path": "Master/Sam_Sample_Embedded_Software_Engineer_CV.pdf"})
    assert job_hub.cv_pick(board, "Acme", "Software Engineer")["cv"] == ""


# --- public job boards ---


def test_boards_are_read_and_filtered(board):
    job_hub.save(
        board,
        "boards.json",
        [
            {"ats": "greenhouse", "token": "acme", "company": "Acme"},
            {"ats": "lever", "token": "beta", "company": "Beta"},
            {"ats": "greenhouse", "token": "../evil", "company": "Bad"},
        ],
    )
    payloads = {
        "boards-api.greenhouse.io": {
            "jobs": [
                {
                    "id": 1,
                    "title": "Embedded Engineer",
                    "location": {"name": "Haifa, Israel"},
                    "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                    "content": "&lt;p&gt;C and Linux&lt;/p&gt;",
                },
                {"id": 2, "title": "Recruiter", "location": {"name": "Haifa"}},
            ]
        },
        "api.lever.co": [
            {
                "id": "abc",
                "text": "QA Engineer",
                "categories": {"location": "Tel Aviv"},
                "hostedUrl": "https://jobs.lever.co/beta/abc",
                "createdAt": 1_798_000_000_000,
            }
        ],
    }
    result = job_find.find(board, "claude-cowork", fetcher=lambda u: payloads[u.split("/")[2]])
    assert (result["added"], result["open_jobs"]) == (2, 3)
    assert [e["company"] for e in result["errors"]] == ["Bad"]
    found = {item["company"]: item for item in job_leads.read_all(board)}
    assert found["Acme"]["description"] == "C and Linux"
    assert found["Beta"]["posted"].startswith("2026-")


def test_one_broken_board_does_not_stop_the_others(board):
    job_hub.save(board, "boards.json", [{"ats": "ashby", "token": "a"}, {"ats": "x", "token": "b"}])

    def fetcher(url):
        raise TimeoutError("slow")

    result = job_find.find(board, "codex", fetcher=fetcher)
    assert len(result["errors"]) == 2
    assert result["added"] == 0


# --- forms ---


def plan(board, *labels, **kwargs):
    result = job_forms.fill(board, list(labels), **kwargs)
    return {field["label"]: field for field in result["fields"]}, result


def test_facts_come_from_the_profile(board):
    job_hub.save(board, "profile.json", PROFILE)
    fields, result = plan(
        board, "First name *", "Please enter your email *", "Full Name", "Phone number (required)"
    )
    assert [f["value"] for f in fields.values()] == [
        "Sam",
        "sam.sample@example.com",
        "Sam Sample",
        "+972 50 000 0000",
    ]
    assert result["can_submit"]


def test_the_country_does_not_answer_a_city_question(board):
    job_hub.save(board, "profile.json", PROFILE)
    fields, _ = plan(board, "Location (City) *", "Current location")
    assert fields["Location (City) *"]["action"] == "ask"
    assert fields["Current location"]["value"] == "Israel"


@pytest.mark.parametrize(
    "label",
    ["Password *", "ID number", "מספר זהות", "Date of birth", "Passport", "Bank account number"],
)
def test_secrets_and_identity_numbers_are_never_filled(board, label):
    job_hub.save(board, "answers.json", [])
    fields, result = plan(board, label)
    assert fields[label]["action"] == "never"
    assert not result["can_submit"]


@pytest.mark.parametrize(
    ("label", "action", "value"),
    [
        ("Are you legally authorized to work in Israel?", "fill", "Yes"),
        ("Will you require visa sponsorship to work in Israel?", "fill", "No"),
        ("Do you need a work permit to work in Israel?", "fill", "No"),
        ("Can you work in Israel without sponsorship or a visa?", "fill", "Yes"),
        ("Do you hold a visa?", "ask", None),
        ("Are you authorized to work in Israel without sponsorship?", "fill", "Yes"),
        ("Are you authorized to work in the US?", "ask", None),
        ("Are you authorized to work in this country?", "ask", None),
        ("Are you eligible to work in Israel and the United Kingdom?", "ask", None),
    ],
)
def test_work_rights_only_for_saved_countries(board, label, action, value):
    job_hub.save(board, "profile.json", PROFILE)
    fields, _ = plan(board, f"{label} *")
    got = fields[f"{label} *"]
    assert (got["action"], got.get("value") if value else None) == (action, value)


def test_a_saved_work_answer_is_not_reused_for_another_country(board):
    job_hub.save(board, "profile.json", PROFILE)
    question = "Are you authorized to work in this country?"
    job_hub.answer_set(board, "claude-pc", question, "Yes")
    abroad, _ = plan(board, question, location="Austin, TX")
    home, _ = plan(board, question, location="Haifa, Israel")
    assert abroad[question]["action"] == "ask"
    assert home[question]["value"] == "Yes"


def test_salary_notice_demographics_and_consent(board):
    job_hub.save(board, "profile.json", {**PROFILE, "tick_required_consent": "yes"})
    number = {"label": "Expected salary", "required": True, "type": "number"}
    fields, _ = plan(
        board,
        "Salary expectations *",
        "Salary expectation",
        "Notice period *",
        "Gender",
        "I agree to the privacy policy *",
        "I consent to join the talent community *",
        number,
    )
    assert fields["Salary expectations *"]["value"] == "Negotiable"
    assert fields["Salary expectation"]["action"] == "blank"
    assert fields["Notice period *"]["value"] == "To be discussed"
    assert fields["Gender"]["value"] == "Prefer not to say"
    assert fields["I agree to the privacy policy *"]["action"] == "tick"
    assert fields["I consent to join the talent community *"]["action"] == "untick"
    assert fields["Expected salary"]["action"] == "ask"


def test_notes_stay_out_of_the_form(board):
    job_hub.answer_set(board, "claude-pc", "Do you have a driving licence?", "Yes", note="B")
    fields, _ = plan(board, "Do you have a driving licence?")
    assert fields["Do you have a driving licence?"]["value"] == "Yes"
    assert fields["Do you have a driving licence?"]["note"] == "B"


def test_a_company_name_matches_this_company(board):
    job_hub.answer_set(board, "claude-pc", "Do you have relatives at this company?", "No")
    fields, _ = plan(board, "Do you have relatives at Acme?", company="Acme")
    assert fields["Do you have relatives at Acme?"]["value"] == "No"


def test_the_cv_is_chosen_for_the_job_and_checked(board):
    job_hub.save(board, "profile.json", PROFILE)
    index(board, {"path": "Acme/1001_Software/Sam_CV.pdf", "company": "Acme", "job_id": "1001"})
    fields, _ = plan(board, "Resume/CV *", company="Acme", job_id="1001")
    assert fields["Resume/CV *"] == {
        "label": "Resume/CV *",
        "action": "upload",
        "value": "Acme/1001_Software/Sam_CV.pdf",
        "from": "made for job",
    }
    index(
        board,
        {
            "path": "Acme/1001_Software/Sam_CV.pdf",
            "company": "Acme",
            "job_id": "1001",
            "problems": ["contains an ID number"],
        },
    )
    fields, result = plan(board, "Resume/CV *", company="Acme", job_id="1001")
    assert fields["Resume/CV *"]["action"] == "ask"
    assert not result["can_submit"]


def test_unknown_questions_and_human_checks_block(board):
    fields, result = plan(board, "Why Acme? *", "I am not a robot", "Middle name")
    assert fields["Why Acme? *"]["action"] == "ask"
    assert fields["I am not a robot"]["action"] == "stop"
    assert fields["Middle name"]["action"] == "blank"
    assert not result["can_submit"]
    assert not job_forms.fill(board, [])["can_submit"]


def test_profile_refuses_secrets_and_unknown_keys(board):
    with pytest.raises(BridgeError):
        job_forms.profile_set(board, "codex", "password", "x")
    with pytest.raises(BridgeError):
        job_forms.profile_set(board, "codex", "city", "password: hunter22")


# --- tasks ---


def test_tasks_go_to_a_tool_that_can_do_them(board):
    job_tasks.register(board, "claude-pc", "opus", "browser,upload")
    job_tasks.register(board, "perplexity", "sonar", "search")
    task = job_tasks.add(board, "perplexity", "Apply to job 1001", needs="browser,upload")
    assert job_tasks.add(board, "codex", "Apply to job 1001")["id"] == task["id"]
    assert job_tasks.mine(board, "perplexity") == []
    with pytest.raises(BridgeError, match="Needs"):
        job_tasks.take(board, "perplexity", task["id"])
    assert job_tasks.take(board, "claude-pc")["owner"] == "claude-pc"
    with pytest.raises(BridgeError, match="taken"):
        job_tasks.take(board, "codex", task["id"])
    with pytest.raises(BridgeError, match="Say what happened"):
        job_tasks.finish(board, "claude-pc", task["id"], "done")
    done = job_tasks.finish(board, "claude-pc", task["id"], "done", "sent")
    assert (done["state"], done["result"]) == ("done", "sent")


def test_a_blocked_task_can_be_reopened(board):
    task = job_tasks.add(board, "codex", "Sign in once")
    job_tasks.take(board, "codex", task["id"])
    job_tasks.finish(board, "codex", task["id"], "block", "needs the owner")
    reopened = job_tasks.finish(board, "claude-pc", task["id"], "reopen")
    assert reopened["state"] == "open"


def test_an_abandoned_task_opens_again(board):
    task = job_tasks.add(board, "codex", "Read the mail")
    job_tasks.take(board, "codex", task["id"])
    later = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    state = job_tasks.state(board, later)[task["id"]]
    assert state["state"] == "open"
    assert "did not finish" in state["result"]


def test_task_text_is_checked_for_secrets(board):
    with pytest.raises(BridgeError):
        job_tasks.add(board, "codex", "Sign in", "password: hunter22")


# --- insights, daily run and dashboard ---


def test_reply_times():
    base = {"company": "Acme", "role": "", "updated": "2026-12-11"}
    apps = [
        {**base, "applied": "2026-12-01", "status": "rejected"},
        {**base, "applied": "2026-12-11", "status": "rejected"},
        {**base, "applied": "2026-09-01", "status": "applied"},
        {**base, "applied": "2026-12-20", "status": "interview"},
    ]
    stats = job_insights.stats(apps, TODAY)
    assert (stats["median_days_to_rejection"], stats["quiet"]) == (10, 1)
    last = {"month": "2026-12", "applied": 3, "rejected": 2, "positive": 1, "both": 0}
    assert stats["months"][-1] == last
    saved = [
        {"company": "Acme", "date": "2026-09-15"},
        {"company": "Acme", "date": "2026-12-21"},  # the mail already shows this one
        {"company": "Other", "date": "2026-12-01"},
        {"company": "Acme", "date": ""},
    ]
    months = job_insights.stats(apps, TODAY, saved)["months"]
    assert [m["positive"] for m in months] == [1, 1]


def test_an_apple_receipt_is_an_application():
    record = job_mail.classify(
        "13 Dec|Apple Worldwide Rec.|Thanks for your interest in Apple.", TODAY
    )
    assert (record["kind"], record["company"]) == ("applied", "Apple")


def test_follow_ups_are_drafts(board):
    job_hub.save(board, "profile.json", PROFILE)
    job_hub.interview(
        board,
        "claude-pc",
        "Acme",
        "Developer",
        "Interview",
        "Waiting for an answer",
        day="2026-12-10",
    )
    job_hub.applied(
        board, "claude-pc", "Beta", "7", "mail", role="Tester", ts="2026-12-05T09:00:00+00:00"
    )
    job_hub.interview(
        board,
        "claude-pc",
        "Gamma",
        "Developer",
        "Phone interview invitation",
        "Waiting for reply",
        day="2026-11-10",
        last_contact="2026-12-24",
    )
    due = job_insights.followups(board, TODAY)
    assert [d["company"] for d in due] == ["Acme", "Beta"]
    assert due[0]["draft"].endswith("Sam Sample")
    later = job_insights.followups(board, date(2027, 1, 4))
    gamma = next(d for d in later if d["company"] == "Gamma")
    assert "invitation" in gamma["draft"] and "I interviewed" not in gamma["draft"]


def test_match_names_what_the_cv_lacks(board):
    index(
        board,
        {"path": "Sam_Software_Engineer_CV.pdf", "skills": ["Python"]},
        {"path": "Sam_Firmware_Engineer_CV.pdf", "skills": ["Python", "C", "Linux"]},
    )
    result = job_insights.match(
        board, "Acme", "Software Engineer", "", "Python, C and Linux. Kubernetes a plus."
    )
    assert result["cv"] == "Sam_Software_Engineer_CV.pdf"
    assert result["in_cv"] == ["Python"]
    assert set(result["not_in_cv"]) == {"C", "Linux", "Kubernetes"}
    assert result["other_cvs_naming_more"][0]["cv"] == "Sam_Firmware_Engineer_CV.pdf"


def test_the_daily_run_and_the_dashboard(board, tmp_path):
    job_hub.save(board, "profile.json", PROFILE)
    job_leads.add(board, "perplexity", [lead(title="Software Engineer </script><img>")])
    job_tasks.add(board, "codex", "Search for jobs", needs="search")
    out = tmp_path / "out" / "dashboard.html"
    args = ["--board", str(board), "daily", "--agent", "claude-pc", "--model", "opus"]
    args += ["--can", "search,browser", "--dashboard", str(out)]
    assert job_hub.main(args) == 0
    page = out.read_text(encoding="utf-8")
    assert "</script><img>" not in page
    data = job_dashboard.collect(board)
    assert data["queue"]["total_ready"] == 1
    assert data["tasks"][0]["title"] == "Search for jobs"
    assert next(a for a in data["agents"] if a["name"] == "claude-pc")["can"] == [
        "browser",
        "search",
    ]


def test_doctor_finds_problems(board):
    (board / "excluded_employers.txt").unlink()
    (board / "hub" / "needs (1).json").write_text("[]", encoding="utf-8")
    (board / "hub" / "notes.json").write_text("{", encoding="utf-8")
    problems = " ".join(job_commands.doctor(board)["problems"])
    assert "excluded_employers.txt is missing" in problems
    assert "conflict" in problems
    assert "notes.json" in problems


# --- MCP ---


def rpc(board, *messages):
    source = io.StringIO("".join(json.dumps(m) + "\n" for m in messages) + "nonsense\n")
    sink = io.StringIO()
    job_mcp.serve(board, source, sink)
    return [json.loads(line) for line in sink.getvalue().splitlines()]


def request(number, method, **params):
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}


def call(number, name, **arguments):
    return request(number, "tools/call", name=name, arguments=arguments)


def test_mcp_handshake_old_and_new(board):
    modern = {"io.modelcontextprotocol/protocolVersion": job_mcp.MODERN}
    replies = rpc(
        board,
        request(1, "initialize", protocolVersion="2025-06-18"),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        request(2, "tools/list"),
        request(3, "server/discover", _meta=modern),
        request(4, "tools/list", _meta={"io.modelcontextprotocol/protocolVersion": "1900-01-01"}),
        request(5, "nothing/here"),
    )
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    names = {tool["name"] for tool in replies[1]["result"]["tools"]}
    assert {"daily", "queue", "fill", "claim", "block", "applied"} <= names
    assert replies[2]["result"]["supportedVersions"] == [job_mcp.MODERN]
    assert replies[3]["error"]["code"] == -32022
    assert replies[4]["error"]["code"] == -32601
    assert replies[5]["error"]["code"] == -32700


def test_mcp_tools_apply_the_same_rules(board):
    job_hub.applied(board, "claude-pc", "Acme", "900", "mail")
    replies = rpc(
        board,
        call(1, "claim", agent="codex", company="Acme", job_id="900"),
        call(2, "claim", agent="codex", company="Blocked Corp", job_id="1"),
        call(3, "claim", agent="codex", company="Acme", job_id="901"),
        call(4, "block", agent="codex", company="Acme", job_id="901", reason="captcha"),
        call(5, "claim", agent="codex"),
        call(6, "queue", limit="ten"),
        call(7, "say", agent="codex", to="all", text="password: hunter22"),
        call(8, "daily", agent="codex", model="gpt"),
        call(9, "nothing"),
    )
    failed = [bool(r.get("result", {}).get("isError")) for r in replies[:8]]
    assert failed == [True, True, False, False, True, True, True, False]
    assert "REFUSED" in replies[0]["result"]["content"][0]["text"]
    assert replies[8]["error"]["code"] == -32602
    assert report(board)["blockers"][0]["reason"] == "captcha"


def test_no_cv_or_tracker_file_is_committed():
    root = Path(__file__).resolve().parent.parent
    if not (root / ".git").exists() or not shutil.which("git"):
        pytest.skip("needs a git checkout")
    listed = subprocess.run(
        ["git", "ls-files", "*.pdf", "*.docx", "*.xlsx"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert [name for name in listed if not name.startswith("tests/fixtures/")] == []


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("17:22", "2026-12-25"),
        ("5:22 PM", "2026-12-25"),
        ("24/12", "2026-12-24"),
        ("24/12/25", "2025-12-24"),
        ("12/24/2025", "2025-12-24"),
        ("Dec 1", "2026-12-01"),
        ("1 December", "2026-12-01"),
        ("Dec 30", "2025-12-30"),
        ("6 ביולי", "2026-07-06"),
        ("Feb 30", ""),
        ("Draft 2", ""),
        ("32/13", ""),
    ],
)
def test_mail_list_dates_in_both_languages(token, expected):
    assert job_mail.parse_date(token, date(2026, 12, 25)) == expected
