"""The shared job database and dashboard. All names and numbers here are invented."""

import json
import zipfile
from datetime import date

import pytest

from scripts import job_dashboard, job_hub, job_mail
from scripts.agent_bridge import BridgeError, claim

TODAY = date(2026, 12, 26)
# Built from parts so that no real or realistic number is written in the repository.
VALID_ID = "".join(["12345678", "2"])


@pytest.fixture
def board(tmp_path):
    folder = tmp_path / "board"
    folder.mkdir()
    (folder / "excluded_employers.txt").write_text("Blocked Corp\n", encoding="utf-8")
    return folder


def pdf(text: str) -> bytes:
    """A one-page PDF holding one line of plain ASCII text."""
    stream = f"BT /F1 10 Tf 20 700 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n"
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % start


@pytest.mark.parametrize(
    ("row", "company", "role", "kind"),
    [
        ("24/12|Acme Hiring Team|Thank you for applying to Acme", "Acme", "", "applied"),
        ("3/12|LinkedIn|Your application was sent to Acme", "Acme", "", "applied"),
        ("3/12|LinkedIn|Sam, your application was sent to Acme", "Acme", "", "applied"),
        (
            "3/12|LinkedIn|Your application to QA Engineer at Acme",
            "Acme",
            "QA Engineer",
            "rejected",
        ),
        ("5/12|no-reply|TY a position at Acme.", "Acme", "", "applied"),
        ("6/12|LinkedIn|Your application was viewed by Acme", "Acme", "", "viewed"),
        ("7/12|Acme|An update about your application|R", "Acme", "", "rejected"),
        ("8/12|Acme|Your security code is here", "Acme", "", "code"),
    ],
)
def test_mail_rows(row, company, role, kind):
    record = job_mail.classify(row, TODAY)
    assert (record["company"], record["role"], record["kind"]) == (company, role, kind)


def test_dates_without_a_year_are_in_the_past():
    assert job_mail.parse_date("27/12", TODAY) == "2025-12-27"
    assert job_mail.parse_date("14:05", TODAY) == "2026-12-26"
    assert job_mail.parse_date("31/2", TODAY) == ""


def test_mail_is_added_once_and_later_news_changes_the_status(board):
    rows = ["3/12|LinkedIn|Your application was sent to Acme"] * 2
    assert job_hub.mail_add(board, rows[:1], today=TODAY)["added"] == 1
    assert job_hub.mail_add(board, rows, today=TODAY)["added"] == 1
    assert job_hub.mail_add(board, rows, today=TODAY)["added"] == 0
    job_hub.mail_add(board, ["20/12|LinkedIn|Your application to QA Engineer at Acme"], today=TODAY)
    [entry] = job_mail.applications(job_hub.mail_records(board))
    assert (entry["role"], entry["status"]) == ("QA Engineer", "rejected")
    assert entry["updated"] == "2026-12-20"


def test_a_shortened_subject_and_the_full_one_count_once(board):
    job_hub.mail_add(board, ["3/12|no-reply|TY Acme"], today=TODAY)
    again = job_hub.mail_add(board, ["3/12|no-reply|Thank you for applying to Acme"], today=TODAY)
    assert again["added"] == 0


@pytest.mark.parametrize(
    "text",
    [
        f"my number is {VALID_ID}",
        "password: hunter2",
        "4111 1111 1111 1111",
        "token ghp_" + "a" * 20,
    ],
)
def test_secrets_are_not_saved(board, text):
    with pytest.raises(BridgeError):
        job_hub.answer_set(board, "codex", "Question", text)
    assert job_hub.load(board, "answers.json", []) == []


@pytest.mark.parametrize(
    "text",
    [
        "Applied to job 200123456-0865",
        "Job 109000000000000001",
        "Phone +972-50-000-0000",
        "Task-force planning",
    ],
)
def test_job_numbers_and_phones_are_not_secrets(text):
    job_hub.check_safe(text)


def test_job_answer_beats_company_answer_beats_general(board):
    job_hub.answer_set(board, "codex", "Start date?", "To be discussed")
    job_hub.answer_set(board, "codex", "Start date", "February", company="Acme Ltd")
    job_hub.answer_set(board, "codex", "start date", "March", company="Acme", job_id="7")
    assert job_hub.answer_get(board, "Start date?", "Other")["answer"] == "To be discussed"
    assert job_hub.answer_get(board, "Start date?", "Acme")["answer"] == "February"
    assert job_hub.answer_get(board, "Start date?", "Acme", "7")["answer"] == "March"
    assert job_hub.answer_get(board, "When can you start?", "Acme") is None


def test_cv_with_an_id_number_is_flagged_and_never_picked(board, tmp_path):
    library = tmp_path / "library"
    job = library / "By_Company" / "Acme" / "77_QA_Engineer"
    job.mkdir(parents=True)
    (job / "Sam_Acme_77_CV.pdf").write_bytes(pdf(f"Sample CV {VALID_ID}"))
    assert job_hub.cv_scan(board, library) == {"files": 1, "changes": 1, "with_problems": 1}
    assert job_hub.cv_pick(board, "Acme", "QA Engineer", "77")["why"] != "made for job"
    (job / "Sam_Acme_77_CV_ID_covered.pdf").write_bytes(pdf("Sample CV"))
    job_hub.cv_scan(board, library)
    assert job_hub.cv_pick(board, "Acme", "QA Engineer", "77")["cv"].endswith("ID_covered.pdf")


def test_private_rules_apply_to_cv_text(board, tmp_path):
    job_hub.save(board, "cv_rules.json", {"required": ["Tenure line"], "forbidden": ["synergy"]})
    path = tmp_path / "cv.pdf"
    path.write_bytes(pdf("We love synergy"))
    found = job_hub.check_cv(path, job_hub.load(board, "cv_rules.json", {}))
    assert found["problems"] == ["missing: Tenure line", "should not say: synergy"]


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Firmware Engineer", "Firmware_Engineer"),
        ("Basket Weaver", "Software_Engineer"),
    ],
)
def test_role_rules(title, name):
    assert job_hub.role_cv(title) == name


def workbook(path, rows):
    cell = '<c r="{}{}" t="inlineStr"><is><t>{}</t></is></c>'
    body = "".join(
        f'<row r="{n}">'
        + "".join(cell.format("ABCD"[i], n, v) for i, v in enumerate(row))
        + "</row>"
        for n, row in enumerate(rows, 1)
    )
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path, "w") as book:
        book.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
            '<sheet name="Jobs" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        book.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        book.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{main}"><sheetData>{body}</sheetData></worksheet>',
        )


def test_brief_and_next_skip_what_must_not_be_sent(board, tmp_path):
    sheet = tmp_path / "tracker.xlsx"
    workbook(
        sheet,
        [
            ["Status", "Company", "Job ID", "Title"],
            ["To apply", "Acme", "1", "QA Engineer"],
            ["To apply", "Acme", "2", "Firmware Engineer"],
            ["Applied", "Acme", "3", "DevOps Engineer"],
            ["To apply", "Blocked Corp", "4", "QA Engineer"],
            ["To apply", "Initech", "5", "QA Engineer"],
        ],
    )
    assert job_hub.tracker_import(board, sheet) == 5
    claim(board, "Initech", "5", "codex")
    job_hub.applied(board, "claude-pc", "Acme", "2", "confirmation page", role="Firmware")
    assert [j["job_id"] for j in job_hub.next_jobs(board)] == ["1"]
    assert job_hub.brief(board, "Acme", "1")["apply"] is True
    for company, job_id in [("Acme", "2"), ("Acme", "3"), ("Blocked Corp", "4"), ("Initech", "5")]:
        assert job_hub.brief(board, company, job_id)["apply"] is False


def test_application_needs_proof_and_is_recorded_once(board):
    with pytest.raises(BridgeError, match="proves"):
        job_hub.applied(board, "codex", "Acme", "1", " ")
    job_hub.applied(board, "codex", "Acme", "1", "confirmation page", cv="cv.pdf")
    with pytest.raises(BridgeError, match="codex"):
        job_hub.applied(board, "chatgpt", "ACME", "1", "email")
    assert job_hub.ledger(board)[0]["cv"] == "cv.pdf"


def test_messages_are_read_once_and_a_broken_line_is_skipped(board):
    job_hub.say(board, "codex", "all", "Acme form changed")
    job_hub.say(board, "codex", "chatgpt", "not for claude")
    drop = board / "hub" / "messages" / "perplexity-note.jsonl"
    drop.write_text(
        'not json\n{"ts": "2026-12-26", "from": "perplexity", "to": "claude", "text": "hi"}\n',
        encoding="utf-8",
    )
    assert sorted(m["text"] for m in job_hub.inbox(board, "claude")) == ["Acme form changed", "hi"]
    assert job_hub.inbox(board, "claude") == []


def test_interviews_and_needs_are_updated_in_place(board):
    job_hub.interview(board, "codex", "Acme", "QA", "Phone", "Waiting", day="2026-12-01")
    job_hub.interview(board, "codex", "ACME", "qa", "On-site", "Rejected")
    assert [i["status"] for i in job_hub.load(board, "interviews.json", [])] == ["Rejected"]
    item = job_hub.need(board, "codex", "Sign in", company="Acme")
    job_hub.need(board, "codex", "Sign in", company="Acme")
    assert job_hub.summary(board)["waiting_for_owner"] == 1
    job_hub.need_done(board, item["id"])
    assert job_hub.summary(board)["waiting_for_owner"] == 0


def test_dashboard_treats_mail_text_as_data(board, tmp_path):
    job_hub.mail_add(
        board, ["3/12|LinkedIn|Your application was sent to </script><img src=x>"], today=TODAY
    )
    out = tmp_path / "page" / "dashboard.html"
    assert job_dashboard.main(["--board", str(board), "--out", str(out)]) == 0
    page = out.read_text(encoding="utf-8")
    assert "<img src=x>" not in page
    data = page.split('id="data">')[1].split("</script>")[0]
    assert "</script>" in json.loads(data)["applications"][0]["company"]


def test_dashboard_is_never_written_into_the_repository(board):
    job_hub.mail_add(board, ["3/12|LinkedIn|Your application was sent to Acme"], today=TODAY)
    inside = job_dashboard.TEMPLATE.parent / "dashboard_should_not_exist.html"
    assert job_dashboard.main(["--board", str(board), "--out", str(inside)]) == 1
    assert not inside.exists()
