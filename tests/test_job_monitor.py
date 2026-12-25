"""CV auto-update, the monitor and the live page. All names and numbers are invented."""

import json
import threading
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, date, datetime
from io import BytesIO

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, RectangleObject

from scripts import (
    job_commands,
    job_cvupdate,
    job_dashboard,
    job_find,
    job_hub,
    job_monitor,
    job_rules,
)
from scripts.agent_bridge import BridgeError

TODAY = date(2026, 12, 26)
RULE = {"as_of": "2026-12", "years": 2, "months": 4, "text": "{span} at Example", "early_days": 7}
OLD, NEW = "two years and four months", "two years and five months"
PLAIN = "(Two years and four months at Example.) Tj"
# Justified text: the spaces are gaps between the words, not characters.
JUSTIFIED = "[(Two) -300 (years) -300 (and) -300 (four) -300 (months) -300 (at) -300 (Example.)] TJ"


@pytest.fixture
def board(tmp_path):
    folder = tmp_path / "board"
    (folder / "hub").mkdir(parents=True)
    (folder / "excluded_employers.txt").write_text("Blocked Corp\n", encoding="utf-8")
    return folder


def pdf(*lines: str) -> bytes:
    """A one-page PDF with one text command per line and one link."""
    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    fonts = DictionaryObject({NameObject("/F1"): writer._add_object(font)})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
    stream = DecodedStreamObject()
    body = "".join(f"BT /F1 11 Tf 50 {700 - 20 * i} Td {line} ET\n" for i, line in enumerate(lines))
    stream.set_data(body.encode("cp1252"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_uri(0, "https://example.com/me", RectangleObject([50, 50, 150, 70]))
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def cv(line: str = PLAIN) -> bytes:
    return pdf(line, "(Developer, drive) Tj")


def words(data: bytes) -> str:
    return " ".join(PdfReader(BytesIO(data)).pages[0].extract_text().split())


def library(tmp_path):
    folder = tmp_path / "library"
    (folder / "Master_CVs").mkdir(parents=True)
    (folder / "Monthly_Updates" / "2026-11 sent").mkdir(parents=True)
    (folder / "Master_CVs" / "Sam_Software_Engineer_CV.pdf").write_bytes(cv())
    (folder / "Master_CVs" / "Sam_QA_Engineer_CV.pdf").write_bytes(cv(JUSTIFIED))
    (folder / "Monthly_Updates" / "2026-11 sent" / "Sam_Sent_CV.pdf").write_bytes(cv())
    return folder


def rules(board, **tenure) -> None:
    job_hub.save(board, "cv_rules.json", {"tenure": {**RULE, **tenure}})


# --- the words and the date ---


def test_the_next_month_can_start_early():
    assert job_rules.tenure_span(RULE, date(2026, 12, 24)) == OLD
    assert job_rules.tenure_span(RULE, date(2026, 12, 25)) == NEW
    assert job_rules.tenure_changes_on(RULE, TODAY) == date(2027, 1, 25)
    plain = {**RULE, "early_days": 0}
    assert job_rules.tenure_changes_on(plain, TODAY) == date(2027, 1, 1)


@pytest.mark.parametrize("line", [PLAIN, JUSTIFIED])
def test_only_the_month_changes(line):
    data = cv(line)
    out = job_cvupdate.rewrite(data, job_rules.tenure_sentences(RULE), NEW)
    assert words(out) == words(data).replace("four months", "five months")
    assert job_cvupdate._text(out)[1] == ["https://example.com/me"]


def test_a_letter_the_font_never_drew_stops_the_rewrite():
    with pytest.raises(job_cvupdate.CvError, match="not in that font"):
        job_cvupdate.rewrite(pdf(PLAIN), job_rules.tenure_sentences(RULE), NEW)


def test_a_word_with_no_shared_letters_keeps_its_place():
    data = pdf(JUSTIFIED.replace("four", "five"), "(Expert in six drives) Tj")
    out = job_cvupdate.rewrite(data, job_rules.tenure_sentences(RULE), "two years and six months")
    assert words(out) == words(data).replace("five months", "six months")


def test_the_same_words_about_another_job_stay():
    earlier = "(Before that: two years and four months elsewhere.) Tj"
    also = "(Engineer at Example with two years and four months of work.) Tj"
    data = pdf(PLAIN, earlier, also, "(Developer, drive) Tj")
    rule = {**RULE, "also": ["Example with {span} of work"]}
    out = words(job_cvupdate.rewrite(data, job_rules.tenure_sentences(rule), NEW))
    assert "Two years and five months at Example." in out
    assert "two years and four months elsewhere" in out
    assert "with two years and five months of work" in out
    assert job_rules.tenure_found(rule, out) == NEW
    assert job_rules.tenure_found(rule, f"{OLD} at Example, {NEW} at Example") == f"{OLD} / {NEW}"


# --- the library ---


def test_a_dry_run_writes_nothing(tmp_path):
    folder = library(tmp_path)
    before = {p: p.read_bytes() for p in folder.rglob("*.pdf")}
    result = job_cvupdate.update(folder, RULE, TODAY)
    assert (result["out_of_date"], result["updated"], result["skipped"]) == (2, 0, [])
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before


def test_update_keeps_originals_and_sent_copies(tmp_path):
    folder = library(tmp_path)
    original = (folder / "Master_CVs" / "Sam_Software_Engineer_CV.pdf").read_bytes()
    sent = folder / "Monthly_Updates" / "2026-11 sent" / "Sam_Sent_CV.pdf"
    record = sent.read_bytes()
    result = job_cvupdate.update(folder, RULE, TODAY, apply=True)
    assert (result["updated"], result["target"]) == (2, NEW)
    with zipfile.ZipFile(folder / result["backup"]) as archive:
        assert archive.read("Master_CVs/Sam_Software_Engineer_CV.pdf") == original
    assert sent.read_bytes() == record
    again = job_cvupdate.update(folder, RULE, TODAY, apply=True)
    assert (again["current"], again["updated"]) == (2, 0)


def test_a_broken_file_does_not_stop_the_others(tmp_path):
    folder = library(tmp_path)
    (folder / "Master_CVs" / "broken.pdf").write_bytes(b"not a pdf")
    result = job_cvupdate.update(folder, RULE, TODAY, apply=True)
    assert result["updated"] == 2
    assert [s["cv"] for s in result["skipped"]] == ["Master_CVs/broken.pdf"]


def test_a_file_that_cannot_be_saved_is_reported(tmp_path, monkeypatch):
    folder = library(tmp_path)

    def locked(source, target):
        raise PermissionError("open in a viewer")

    monkeypatch.setattr(job_cvupdate.os, "replace", locked)
    result = job_cvupdate.update(folder, RULE, TODAY, apply=True)
    assert result["updated"] == 0
    assert len(result["skipped"]) == 2
    assert not list(folder.rglob("*.tmp"))


def test_the_command_needs_a_rule(board, tmp_path):
    with pytest.raises(BridgeError, match="tenure rule"):
        job_cvupdate.run(board, "codex", library(tmp_path), apply=False, today=TODAY)


def test_sent_copies_are_never_called_old(board):
    rules(board)
    item = {"path": "Monthly_Updates/2026-11 sent/x.pdf", "tenure": OLD}
    assert job_hub.cv_warnings(board, item, TODAY) == []
    assert job_hub.cv_warnings(board, {**item, "path": "Master_CVs/x.pdf"}, TODAY)


def test_the_live_general_cv_wins_over_a_kept_copy(board):
    rules(board)
    name = "Sam_Software_Engineer_CV.pdf"
    paths = (f"Master_CVs/{name}", f"Monthly_Updates/2026-11/{name}")
    base = {"company": "", "job_id": "", "problems": [], "tenure": OLD, "modified": "2026-11-30"}
    job_hub.save(board, "cv_index.json", [{**base, "path": path} for path in paths])
    assert job_hub.cv_pick(board, "Example")["cv"] == paths[0]


def daily(board, folder) -> dict:
    words = ["--board", str(board), "daily", "--agent", "codex", "--library", str(folder)]
    return job_commands.run(job_hub._parser().parse_args(words))


def test_daily_updates_the_cvs_only_when_asked_to(board, tmp_path):
    folder = library(tmp_path)
    rules(board, years=1, months=0, as_of="2020-01")
    target = folder / "Master_CVs" / "Sam_Software_Engineer_CV.pdf"
    before = target.read_bytes()
    assert daily(board, folder)["cv_update"] is None
    assert target.read_bytes() == before


def test_daily_moves_the_month_by_itself(board, tmp_path):
    folder = library(tmp_path)
    # The rule is written so that today always means "five months" after "four months".
    month = f"{date.today():%Y-%m}"
    rules(board, as_of=month, months=5, early_days=0, auto_update=True)
    plan = daily(board, folder)
    assert plan["cv_update"]["updated"] == 2
    assert NEW in words((folder / "Master_CVs" / "Sam_QA_Engineer_CV.pdf").read_bytes()).lower()
    assert any(e["kind"] == "cv-update" for e in job_hub.events(board))


# --- the monitor ---


def stage(status: dict, key: str) -> dict:
    return next(s for s in status["stages"] if s["key"] == key)


def test_a_quiet_stage_is_flagged(board):
    now = datetime(2026, 12, 26, 9, tzinfo=UTC)
    job_hub.log(board, "codex", "run", "Started a run.", ts="2026-12-20T09:00:00+00:00")
    status = job_monitor.status(board, now)
    assert stage(status, "run")["state"] == "warn"
    assert stage(status, "cv")["state"] == "crit"
    assert status["overall"] == "crit"
    job_hub.log(board, "codex", "run", "Started a run.", ts="2026-12-26T08:00:00+00:00")
    fresh = job_monitor.status(board, now)
    assert stage(fresh, "run")["state"] == "ok"
    assert stage(fresh, "run")["count"] == 2


def test_a_search_that_read_no_board_is_not_a_success(board, monkeypatch):
    errors = [{"company": "Example", "error": "TimeoutError"}]
    found = {"boards": 1, "open_jobs": 0, "added": 0, "errors": errors}
    monkeypatch.setattr(job_find, "find", lambda *args, **kwargs: found)
    assert job_hub.main(["--board", str(board), "find", "--agent", "codex"]) == 0
    assert [e["kind"] for e in job_hub.events(board)] == ["search-failed"]
    stage = job_monitor.status(board)["stages"][0]
    assert (stage["key"], stage["state"]) == ("find", "warn")
    assert "could not read" in stage["note"]


def test_a_damaged_file_does_not_close_the_dashboard(board):
    (board / "hub" / "boards.json").write_text("{", encoding="utf-8")
    data = job_dashboard.collect(board)
    files = {item["name"]: item["records"] for item in data["monitor"]["files"]}
    assert files["boards.json"] is None
    assert any("boards.json" in problem for problem in data["monitor"]["problems"])


def test_the_monitor_says_what_the_cvs_say(board):
    rules(board, auto_update=True)
    base = {"company": "", "job_id": "", "problems": [], "skills": [], "modified": "2026-12-01"}
    job_hub.save(
        board,
        "cv_index.json",
        [
            {**base, "path": "Master_CVs/a.pdf", "tenure": NEW},
            {**base, "path": "Master_CVs/b.pdf", "tenure": OLD},
            {**base, "path": "Monthly_Updates/2026-11/c.pdf", "tenure": OLD},
        ],
    )
    cvs = job_monitor.cv_state(board, TODAY)
    assert (cvs["files"], cvs["records"], cvs["old"]) == (2, 1, 1)
    assert (cvs["expected"], cvs["changes_on"], cvs["auto_update"]) == (NEW, "2027-01-25", True)


def test_activity_counts_each_tool_per_day(board):
    job_hub.log(board, "codex", "search", "x", ts="2026-12-26T01:00:00+00:00")
    job_hub.say(board, "codex", "all", "hello", ts="2026-12-26T02:00:00+00:00")
    job_hub.log(board, "claude-pro", "run", "x", ts="2025-01-01T00:00:00+00:00")
    grid = job_monitor.activity(job_hub.events(board), job_hub.messages(board), TODAY)
    assert len(grid["days"]) == 30
    assert [(r["agent"], r["counts"][-1]) for r in grid["rows"]] == [("codex", 2)]


# --- the page ---


def test_the_page_has_the_monitor_and_leaves_out_codes(board):
    job_hub.mail_add(
        board,
        [
            "25 Dec|Acme|Sam, your application was sent to Acme",
            "25 Dec|Workday|Your verification code",
        ],
        today=TODAY,
    )
    data = job_dashboard.collect(board, datetime(2026, 12, 26, 9, tzinfo=UTC))
    assert data["monitor"]["stages"]
    assert all(row["kind"] != "code" for row in data["mail"])
    page = job_dashboard.render(data)
    assert "Monitor" in page and "__DATA__" not in page


def test_the_live_page_answers_only_this_computer(board):
    with job_dashboard.server(board, 0) as page:
        port = page.server_address[1]
        thread = threading.Thread(target=page.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}/"
            with urllib.request.urlopen(url, timeout=10) as reply:  # nosec B310
                assert reply.headers["Cache-Control"] == "no-store"
                assert b"Job search dashboard" in reply.read()
            for request, code in (
                (urllib.request.Request(url, headers={"Host": "evil.example"}), 403),
                (urllib.request.Request(url + "hub/mail.jsonl"), 404),
            ):
                with pytest.raises(urllib.error.HTTPError) as refused:
                    urllib.request.urlopen(request, timeout=10)  # nosec B310
                assert refused.value.code == code
        finally:
            page.shutdown()


def test_the_live_page_needs_a_database(tmp_path):
    with pytest.raises(BridgeError):
        job_dashboard.server(tmp_path, 0)


def test_the_monitor_command_prints_every_stage(board, capsys):
    assert job_hub.main(["--board", str(board), "monitor"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert [s["key"] for s in shown["stages"]][:3] == ["find", "queue", "cv"]
