import logging
import runpy
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ledger_one import pull


@pytest.mark.parametrize(("age_hours", "exit_code"), [(1, 0), (48, 1)])
def test_pull_entry_point_reports_staleness_without_labels(
    monkeypatch, tmp_path, caplog, capsys, age_hours, exit_code
):
    script = Path(__file__).resolve().parents[1] / "scripts" / "pull.py"
    categories = tmp_path / "categories.yaml"
    categories.write_text("categories:\n  - Shopping\n")
    db = MagicMock()
    monkeypatch.setattr("psycopg.connect", lambda *a, **kw: db)
    monkeypatch.setattr("anthropic.Anthropic", MagicMock())
    monkeypatch.setattr("dotenv.load_dotenv", lambda: None)
    for key in ("SIMPLEFIN_ACCESS_URL", "DATABASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(key, "fixture-unused")
    monkeypatch.setattr(sys, "argv", [str(script), "--categories", str(categories)])
    account = {
        "id": "fixture-id", "name": "Synthetic card 2468", "institution": "Test Bank",
        "currency": "USD", "balance": "0",
        "balance_date": (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat(),
    }
    real_run_pull = pull.run_pull
    monkeypatch.setattr(pull, "run_pull", lambda **kw: real_run_pull(
        **kw, simplefin_fetcher=lambda *args: ([account], [], []),
    ))

    with caplog.at_level(logging.INFO, logger="ledger_one.pull"):
        with pytest.raises(SystemExit) as result:
            runpy.run_path(str(script), run_name="__main__")
    assert result.value.code == exit_code
    out, err = capsys.readouterr()
    assert f"'stale_account_count': {exit_code}" in out
    assert f"'stale_account_count': {exit_code}" in caplog.text
    if exit_code:
        assert "Stale balance_date on 1 account(s)" in err
        assert "oldest 48.0h old" in caplog.text
    else:
        assert not err
    for private_value in ("Synthetic card", "2468", "Test Bank", "fixture-id"):
        assert all(private_value not in output for output in (out, err, caplog.text))
