"""Smoke tests for the Streamlit dashboard via streamlit's AppTest (no browser)."""
import os
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "release_gate" / "dashboard" / "app.py")
CORPUS = Path(__file__).resolve().parents[1] / "eval" / "corpus"
DB_URL = os.environ.get("DATABASE_URL") or "postgresql://postgres@/release_gate?host=/tmp"


def _db_has_eval_runs() -> bool:
    """DB-mode tests need a database that already holds eval runs (release-gate eval --db)."""
    try:
        import psycopg

        with psycopg.connect(DB_URL, connect_timeout=2) as conn:
            row = conn.execute("SELECT count(*) FROM check_runs WHERE job_id = 'E0002'").fetchone()
            return bool(row and row[0])
    except Exception:
        return False


needs_db = pytest.mark.skipif(not _db_has_eval_runs(), reason="Postgres with eval runs not available")


def _folder_mode(monkeypatch, tmp_path, names=("E0001", "E0002")):
    """Generate two fresh jobs (self-contained: no dependency on the eval corpus)."""
    from release_gate.generator.cabinet import generate_job
    from release_gate.generator.writers import write_job
    from release_gate.library import load_library

    jobs = tmp_path / "jobs"
    lib = load_library()
    for i, name in enumerate(names):
        write_job(generate_job(name, 1 + i, lib), str(jobs / name))
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none?connect_timeout=1")
    monkeypatch.setenv("RELEASE_GATE_JOBS", str(jobs))


def _run(at):
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


@needs_db
def test_dashboard_db_mode_renders_without_exception(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    at = _run(AppTest.from_file(APP, default_timeout=120))
    assert len(at.dataframe) >= 1  # job status table
    assert len(at.metric) >= 3  # KPI row


@needs_db
def test_dashboard_db_mode_query_params_preselect_job_and_part(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    at = AppTest.from_file(APP, default_timeout=120)
    at.query_params["job"] = "E0002"
    at.query_params["part"] = "E0002-P01"
    _run(at)
    assert at.selectbox(key="job_pick").value == "E0002"
    assert at.selectbox(key="part_pick_E0002").value == "E0002-P01"


def test_dashboard_folder_mode_with_db_unreachable(monkeypatch, tmp_path):
    _folder_mode(monkeypatch, tmp_path)
    at = _run(AppTest.from_file(APP, default_timeout=120))
    assert len(at.dataframe) >= 1
    assert len(at.metric) >= 3


def test_dashboard_folder_mode_defaults_to_first_failing_job(monkeypatch, tmp_path):
    _folder_mode(monkeypatch, tmp_path)
    at = _run(AppTest.from_file(APP, default_timeout=120))
    status = at.dataframe[0].value
    failing = sorted(status.loc[status["Status"].str.contains("FAIL"), "Job"].tolist())
    expected = failing[0] if failing else sorted(status["Job"].tolist())[0]
    assert at.selectbox(key="job_pick").value == expected


def test_dashboard_folder_mode_query_params(monkeypatch, tmp_path):
    _folder_mode(monkeypatch, tmp_path)
    at = AppTest.from_file(APP, default_timeout=120)
    at.query_params["job"] = "E0002"
    at.query_params["part"] = "E0002-P02"
    _run(at)
    assert at.selectbox(key="job_pick").value == "E0002"
    assert at.selectbox(key="part_pick_E0002").value == "E0002-P02"


def test_dashboard_folder_mode_unknown_job_param_falls_back(monkeypatch, tmp_path):
    _folder_mode(monkeypatch, tmp_path)
    at = AppTest.from_file(APP, default_timeout=120)
    at.query_params["job"] = "NOPE"
    _run(at)
    assert at.selectbox(key="job_pick").value in {"E0001", "E0002"}
    assert any("NOPE" in w.value for w in at.warning)
