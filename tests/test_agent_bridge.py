from datetime import UTC, datetime, timedelta

import pytest

from scripts.agent_bridge import BridgeError, claim, finish, main, report

NOW = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)


@pytest.fixture
def board(tmp_path):
    (tmp_path / "excluded_employers.txt").write_text("Blocked Corp\n", encoding="utf-8")
    return tmp_path


def test_second_tool_cannot_claim_the_same_job(board):
    claim(board, "Acme", "123", "claude", now=NOW)
    with pytest.raises(BridgeError, match="claude"):
        claim(board, "ACME", "123", "codex", now=NOW)


def test_submitted_is_final_and_needs_a_receipt(board):
    claim(board, "Acme", "123", "claude", now=NOW)
    with pytest.raises(BridgeError):
        finish(board, "Acme", "123", "submitted", "  ", now=NOW)
    finish(board, "Acme", "123", "submitted", "confirmation page", now=NOW)
    with pytest.raises(BridgeError):
        finish(board, "Acme", "123", "blocked", "other", now=NOW)
    with pytest.raises(BridgeError):
        claim(board, "Acme", "123", "codex", now=NOW)


def test_blocked_job_can_be_claimed_again(board):
    claim(board, "Acme", "123", "claude", now=NOW)
    finish(board, "Acme", "123", "blocked", "sign_in", now=NOW)
    assert report(board, now=NOW)["blockers"] == [
        {"company": "Acme", "reason": "sign_in", "jobs": 1}
    ]
    assert claim(board, "Acme", "123", "codex", now=NOW)["agent"] == "codex"


def test_old_claim_is_listed_but_not_reclaimable(board):
    claim(board, "Acme", "123", "claude", now=NOW)
    later = NOW + timedelta(hours=3)
    assert report(board, now=later)["check_before_retry"][0]["job_id"] == "123"
    with pytest.raises(BridgeError):
        claim(board, "Acme", "123", "codex", now=later)


def test_excluded_employer_and_missing_list_are_refused(board, tmp_path):
    with pytest.raises(BridgeError, match="excluded"):
        claim(board, "blocked-corp Ltd", "1", "claude", now=NOW)
    (tmp_path / "excluded_employers.txt").unlink()
    with pytest.raises(BridgeError, match="Missing"):
        claim(board, "Acme", "1", "claude", now=NOW)


def test_daily_limit(board):
    claim(board, "Acme", "1", "claude", limit=1, now=NOW)
    with pytest.raises(BridgeError, match="limit"):
        claim(board, "Acme", "2", "claude", limit=1, now=NOW)


def test_command_line_reports_refusal(board, capsys):
    args = ["--board", str(board), "claim", "--company", "Acme", "--job-id", "9"]
    assert main([*args, "--agent", "claude"]) == 0
    assert main([*args, "--agent", "codex"]) == 1
    assert "claude" in capsys.readouterr().err
