"""Tests for release_gate.db.store against a dedicated throwaway Postgres database.

Skipped cleanly when the Postgres server in DATABASE_URL is unreachable.
"""
from __future__ import annotations

import os

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from release_gate.db import store
from release_gate.models import (
    BomRow,
    CheckResult,
    DrawingPart,
    Finding,
    Hole,
    JobPackage,
    Program,
)

TEST_DB = "release_gate_test"
DEFAULT_URL = "postgresql://postgres@/release_gate?host=/tmp"
TABLES = "findings, run_files, revisions, check_runs, parts, files, jobs"


@pytest.fixture(scope="module")
def test_url():
    params = conninfo_to_dict(os.environ.get("DATABASE_URL", DEFAULT_URL))
    params["dbname"] = "postgres"
    admin_dsn = make_conninfo(**params)
    try:
        admin = psycopg.connect(admin_dsn, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"Postgres not reachable: {exc}")
    with admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    params["dbname"] = TEST_DB
    yield make_conninfo(**params)
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


@pytest.fixture
def conn(test_url):
    c = store.connect(test_url)
    c.execute(f"DROP TABLE IF EXISTS {TABLES} CASCADE")
    store.init_schema(c)
    yield c
    c.close()


def make_pkg(job_id: str = "J001", revision_p02: str = "A") -> JobPackage:
    p1, p2 = f"{job_id}-P01", f"{job_id}-P02"
    return JobPackage(
        job_id=job_id,
        drawings={
            p1: DrawingPart(
                part_id=p1, revision="A", quantity=2, length_mm=600, width_mm=400,
                grain_angle_deg=0.0, holes=[Hole(x=10, y=10, diameter_mm=5, depth_mm=12)],
                layers=["OUTLINE", "GRAIN"],
            ),
            p2: DrawingPart(part_id=p2, revision=revision_p02, quantity=1, length_mm=300, width_mm=200),
        },
        bom=[
            BomRow(part_id=p1, description="Side", material="MFC18-WHT", length_mm=600, width_mm=400,
                   thickness_mm=18, quantity=2, edging="L1:ABS1", grain="L", revision="A"),
            BomRow(part_id=p2, description="Shelf", material="MFC18-WHT", length_mm=300, width_mm=200,
                   thickness_mm=18, quantity=1, edging="", grain="N", revision="A"),
        ],
        programs={
            p1: Program(part_id=p1, job_id=job_id, revision="A", material="MFC18-WHT", units_declared="mm"),
            p2: Program(part_id=p2, job_id=job_id, revision="A", material="MFC18-WHT", units_declared="mm"),
        },
        file_hashes={
            "bom.csv": "aa" * 32,
            f"drawings/{p1}.dxf": "bb" * 32,
            f"gcode/{p1}.nc": "cc" * 32,
        },
    )


def make_result(job_id: str = "J001", passed: bool = False) -> CheckResult:
    findings = [] if passed else [
        Finding(job_id=job_id, part_id=f"{job_id}-P01", rule_id="R01", rule_name="drawing_bom_dimensions",
                severity="block", message="outline length 560 vs BOM 600", expected="600.0",
                actual="560.0", files=["dxf", "bom"], feature="dim:length")
    ]
    return CheckResult(job_id=job_id, passed=passed, mode="cross",
                       rules_run=["R01", "R02", "R03"], findings=findings)


def test_init_schema_is_idempotent(conn):
    store.init_schema(conn)
    store.init_schema(conn)
    names = {r["table_name"] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'").fetchall()}
    assert {"jobs", "check_runs", "run_files", "findings", "parts", "revisions", "files"} <= names


def test_record_run_roundtrip(conn, tmp_path):
    pkg, result = make_pkg(), make_result()
    run_id = store.record_run(conn, str(tmp_path / "J001"), pkg, result)
    assert isinstance(run_id, int)

    latest = store.latest_run(conn, "J001")
    assert latest["id"] == run_id
    assert latest["passed"] is False
    assert latest["n_findings"] == 1
    assert latest["rules_run"] == ["R01", "R02", "R03"]
    assert latest["job_dir"] == str(tmp_path / "J001")
    assert latest["tool_version"]

    findings = store.run_findings(conn, run_id)
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "R01"
    assert findings[0]["expected"] == "600.0"
    assert findings[0]["feature"] == "dim:length"
    assert findings[0]["severity"] == "block"

    jobs = {j["job_id"]: j for j in store.list_jobs(conn)}
    assert jobs["J001"]["run_count"] == 1
    assert jobs["J001"]["latest_passed"] is False


def test_feature_and_severity_stored_per_finding(conn, tmp_path):
    result = make_result(passed=False)
    result.findings.append(Finding(
        job_id="J001", part_id="J001-P01", rule_id="R09", rule_name="drill_positions_match",
        severity="warn", message="hole within tolerance but above warning threshold",
        files=["dxf", "gcode"], feature="hole@(10.0,10.0)"))
    result.findings.append(Finding(
        job_id="J001", part_id="J001-P01", rule_id="R15", rule_name="edging_agreement",
        severity="block", message="edge L2 differs", files=["dxf", "bom"], feature="edge:L2"))
    run_id = store.record_run(conn, str(tmp_path), make_pkg(), result)
    rows = store.run_findings(conn, run_id)
    assert [(r["rule_id"], r["severity"], r["feature"]) for r in rows] == [
        ("R01", "block", "dim:length"),
        ("R09", "warn", "hole@(10.0,10.0)"),
        ("R15", "block", "edge:L2"),
    ]
    snap = store.released_snapshot(conn, run_id)
    assert {f["feature"] for f in snap["findings"]} == {"dim:length", "hole@(10.0,10.0)", "edge:L2"}


def test_feature_is_null_when_not_set(conn, tmp_path):
    result = make_result(passed=False)
    result.findings[0].feature = None
    run_id = store.record_run(conn, str(tmp_path), make_pkg(), result)
    assert store.run_findings(conn, run_id)[0]["feature"] is None


def test_init_schema_adds_feature_column_to_old_findings_table(conn, tmp_path):
    # Simulate a database created before the feature column existed.
    conn.execute("ALTER TABLE findings DROP COLUMN IF EXISTS feature")
    cols = {r["column_name"] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'findings'").fetchall()}
    assert "feature" not in cols
    store.init_schema(conn)
    store.init_schema(conn)  # idempotent
    cols = {r["column_name"] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'findings'").fetchall()}
    assert "feature" in cols
    run_id = store.record_run(conn, str(tmp_path), make_pkg(), make_result(passed=False))
    assert store.run_findings(conn, run_id)[0]["feature"] == "dim:length"


def test_latest_run_is_most_recent_and_none_for_unknown_job(conn, tmp_path):
    first = store.record_run(conn, str(tmp_path), make_pkg(), make_result(passed=False))
    second = store.record_run(conn, str(tmp_path), make_pkg(), make_result(passed=True))
    assert second > first
    assert store.latest_run(conn, "J001")["id"] == second
    assert store.latest_run(conn, "J999") is None
    assert store.run_findings(conn, second) == []


def test_run_records_are_immutable(conn, tmp_path):
    run_id = store.record_run(conn, str(tmp_path), make_pkg(), make_result())
    statements = [
        "UPDATE check_runs SET passed = true WHERE id = %s",
        "UPDATE check_runs SET passed = true WHERE id = -1",  # zero rows still rejected
        "DELETE FROM check_runs WHERE id = %s",
        "UPDATE run_files SET sha256 = 'x' WHERE run_id = %s",
        "DELETE FROM run_files WHERE run_id = %s",
        "UPDATE findings SET message = 'edited' WHERE run_id = %s",
        "DELETE FROM findings WHERE run_id = %s",
        "UPDATE revisions SET revision = 'Z' WHERE run_id = %s",
        "DELETE FROM revisions WHERE run_id = %s",
        "TRUNCATE findings",
    ]
    for sql in statements:
        params = (run_id,) if "%s" in sql else None
        with pytest.raises(psycopg.Error, match="immutable"):
            conn.execute(sql, params)

    # Nothing changed.
    assert store.latest_run(conn, "J001")["passed"] is False
    assert len(store.run_findings(conn, run_id)) == 1
    assert len(store.released_snapshot(conn, run_id)["files"]) == 3


def test_released_snapshot_contents(conn, tmp_path):
    run_id = store.record_run(conn, str(tmp_path), make_pkg(), make_result())
    snap = store.released_snapshot(conn, run_id)

    assert snap["run"]["id"] == run_id
    assert {f["rel_path"]: f["sha256"] for f in snap["files"]} == make_pkg().file_hashes
    # 2 drawings + 2 BOM rows + 2 programs
    assert len(snap["revisions"]) == 6
    assert {r["file_kind"] for r in snap["revisions"]} == {"dxf", "bom", "gcode"}
    assert len(snap["findings"]) == 1
    assert store.released_snapshot(conn, run_id + 999) is None


def test_snapshot_keeps_revisions_as_checked(conn, tmp_path):
    first = store.record_run(conn, str(tmp_path), make_pkg(revision_p02="A"), make_result())
    second = store.record_run(conn, str(tmp_path), make_pkg(revision_p02="B"), make_result())

    old = store.released_snapshot(conn, first)["revisions"]
    new = store.released_snapshot(conn, second)["revisions"]
    assert {r["revision"] for r in old if r["part_id"] == "J001-P02"} == {"A"}
    assert {r["revision"] for r in new if r["part_id"] == "J001-P02" and r["file_kind"] == "dxf"} == {"B"}


def test_connect_requires_a_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        store.connect()


def test_connect_uses_environment(monkeypatch, test_url):
    monkeypatch.setenv("DATABASE_URL", test_url)
    c = store.connect()
    try:
        assert c.execute("SELECT current_database() AS db").fetchone()["db"] == TEST_DB
    finally:
        c.close()
