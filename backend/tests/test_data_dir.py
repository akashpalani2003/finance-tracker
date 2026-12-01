"""FINANCE_DATA_DIR points a second copy of the tracker at its own data.

Every path the app writes — the database, config.json, the capture logs — must
follow it, or two people on one server would share a database."""
import subprocess
import sys
from pathlib import Path

from backend import config

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _paths_in_fresh_process(env_value):
    """Import config and db in a new interpreter, since both read the directory
    at import time and this one has already imported them."""
    code = (
        "from backend import config, db, sms_ingest, notification_capture;"
        "print(config.DATA_DIR); print(config.DB_PATH); print(db.DB_PATH);"
        "print(sms_ingest.capture_path()); print(notification_capture.capture_path());"
        "print(config.DATA_DIR / 'config.json')"
    )
    env = {"PATH": "/usr/bin:/bin"}
    if env_value is not None:
        env["FINANCE_DATA_DIR"] = env_value
    out = subprocess.run([sys.executable, "-B", "-c", code], cwd=PROJECT_ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def test_default_is_the_projects_data_directory(monkeypatch):
    monkeypatch.delenv("FINANCE_DATA_DIR", raising=False)
    assert config._data_dir() == PROJECT_ROOT / "data"


def test_blank_override_is_ignored(monkeypatch):
    monkeypatch.setenv("FINANCE_DATA_DIR", "  ")
    assert config._data_dir() == PROJECT_ROOT / "data"


def test_override_moves_database_and_config(tmp_path):
    lines = _paths_in_fresh_process(str(tmp_path))
    assert lines[0] == str(tmp_path)
    assert lines[1] == str(tmp_path / "finance.db")
    assert lines[2] == str(tmp_path / "finance.db")
    assert lines[3] == str(tmp_path / "sms_capture.jsonl")
    assert lines[4] == str(tmp_path / "notification_capture.jsonl")
    assert lines[5] == str(tmp_path / "config.json")
