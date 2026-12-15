"""Tests for release_gate.api. Other workers' modules are stubbed; DB tests use a throwaway database."""
from __future__ import annotations

import hashlib
import os
import sys
import types

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from release_gate import api
from release_gate.db import store
from release_gate.models import (
    BomRow,
    CheckResult,
    DrawingPart,
    Finding,
    JobPackage,
    Library,
    Machine,
    Material,
)

TEST_DB = "release_gate_test"
DEFAULT_URL = "postgresql://postgres@/release_gate?host=/tmp"
TABLES = "findings, run_files, revisions, check_runs, parts, files, jobs"

FAILING_JOBS: set[str] = set()


def _library() -> Library:
    return Library(
        materials={
            "MFC18-WHT": Material(code="MFC18-WHT", name="MFC 18 white", thickness_mm=18,
                                  sheet_length_mm=2800, sheet_width_mm=2070, grained=False),
        },
        tools={},
        machine=Machine(name="stub", bed_x_mm=3100, bed_y_mm=1600, max_z_depth_mm=40, safe_z_mm=20),
        edge_bands=["ABS1"],
    )


def _hash_tree(job_dir: str) -> dict[str, str]:
    out = {}
    for root, _dirs, files in os.walk(job_dir):
        for name in files:
            path = os.path.join(root, name)
            rel = os.path.relpath(path, job_dir).replace(os.sep, "/")
            with open(path, "rb") as fh:
                out[rel] = hashlib.sha256(fh.read()).hexdigest()
    return out


def _stub_load_job(job_dir: str) -> JobPackage:
    job_id = os.path.basename(os.path.normpath(job_dir))
    if not os.path.isdir(job_dir):
        raise FileNotFoundError(2, "no such job", job_dir)
    p1 = f"{job_id}-P01"
    return JobPackage(
        job_id=job_id,
        drawings={p1: DrawingPart(part_id=p1, revision="A", quantity=2, length_mm=600, width_mm=400)},
        bom=[BomRow(part_id=p1, description="Side", material="MFC18-WHT", length_mm=600, width_mm=400,
                    thickness_mm=18, quantity=2, edging="", grain="N", revision="A")],
        programs={},
        file_hashes=_hash_tree(job_dir),
    )


def _stub_run_checks(pkg, library, config, mode="cross") -> CheckResult:
    failed = pkg.job_id in FAILING_JOBS
    findings = [Finding(job_id=pkg.job_id, part_id=f"{pkg.job_id}-P01", rule_id="R01",
                        rule_name="drawing_bom_dimensions", message="stub failure")] if failed else []
    return CheckResult(job_id=pkg.job_id, passed=not failed, mode=mode,
                       rules_run=["R01"], findings=findings)


@pytest.fixture(autouse=True)
def stub_modules(monkeypatch):
    FAILING_JOBS.clear()
    modules = {
        "release_gate.adapters": {"load_job": _stub_load_job},
        "release_gate.library": {"load_library": _library},
        "release_gate.config": {"load_config": lambda path=None: None},
        "release_gate.rules.engine": {"run_checks": _stub_run_checks},
    }
    for name, attrs in modules.items():
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        monkeypatch.setitem(sys.modules, name, mod)


@pytest.fixture
def jobs_root(tmp_path, monkeypatch):
    root = tmp_path / "jobs"
    for job in ("J001", "J002"):
        (root / job / "drawings").mkdir(parents=True)
        (root / job / "bom.csv").write_text("part_id\nJ001-P01\n")
        (root / job / "drawings" / "J001-P01.dxf").write_text("dxf-bytes")
    monkeypatch.setenv("RELEASE_GATE_JOBS_ROOT", str(root))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return root


@pytest.fixture
def client(jobs_root):
    return TestClient(api.app)


# ------------------------------------------------------------------ no database


def test_check_without_database_has_no_run_id(client):
    resp = client.post("/check", json={"job_dir": "J001", "mode": "cross"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["job_id"] == "J001"
    assert body["passed"] is True
    assert "run_id" not in body


def test_check_mode_defaults_to_cross_and_rejects_bad_mode(client):
    assert client.post("/check", json={"job_dir": "J001"}).json()["mode"] == "cross"
    assert client.post("/check", json={"job_dir": "J001", "mode": "bogus"}).status_code == 422


@pytest.mark.parametrize("bad", ["../J001", "../../etc", "/etc", "J001/../../x", "J001\x00"])
def test_check_rejects_paths_outside_jobs_root(client, bad):
    resp = client.post("/check", json={"job_dir": bad})
    assert resp.status_code == 400


def test_check_rejects_jobs_root_itself(client, jobs_root):
    assert client.post("/check", json={"job_dir": str(jobs_root)}).status_code == 400
    assert client.post("/check", json={"job_dir": "."}).status_code == 400


def test_check_missing_job_is_404(client):
    assert client.post("/check", json={"job_dir": "J404"}).status_code == 404


def test_history_endpoints_return_503_without_database(client):
    assert client.get("/jobs").status_code == 503
    assert client.get("/jobs/J001/latest").status_code == 503
    assert client.get("/runs/1").status_code == 503
    assert client.get("/erp/export/J001").status_code == 503


# ------------------------------------------------------------------ with database


@pytest.fixture(scope="module")
def db_url():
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
def db_client(db_url, client, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)
    with store.connect(db_url) as c:
        c.execute(f"DROP TABLE IF EXISTS {TABLES} CASCADE")
    return client


def test_check_records_run_and_history_endpoints_work(db_client):
    run_id = db_client.post("/check", json={"job_dir": "J001"}).json()["run_id"]
    assert isinstance(run_id, int)

    latest = db_client.get("/jobs/J001/latest").json()
    assert latest["id"] == run_id and latest["passed"] is True

    jobs = db_client.get("/jobs").json()
    assert [j["job_id"] for j in jobs] == ["J001"]

    snap = db_client.get(f"/runs/{run_id}").json()
    assert snap["run"]["id"] == run_id
    assert {f["rel_path"] for f in snap["files"]} == {"bom.csv", "drawings/J001-P01.dxf"}

    assert db_client.get("/runs/999999").status_code == 404
    assert db_client.get("/jobs/J777/latest").status_code == 404


def test_erp_export_mock_payload_for_passing_run(db_client):
    db_client.post("/check", json={"job_dir": "J001"})
    resp = db_client.get("/erp/export/J001")
    assert resp.status_code == 200
    body = resp.json()
    assert body["mock"] is True
    assert body["note"] == "Mock ERP export — not a real ERP integration"
    (mat,) = body["materials"]
    assert mat["material"] == "MFC18-WHT"
    assert mat["part_count"] == 2
    assert mat["total_area_m2"] == 0.48
    # usable sheet = 2.8 * 2.07 * 0.8 = 4.6368 m2 -> one sheet
    assert mat["estimated_sheets"] == 1


def test_erp_export_409_when_no_run(db_client):
    resp = db_client.get("/erp/export/J002")
    assert resp.status_code == 409
    assert "no check run" in resp.json()["detail"]["reason"]


def test_erp_export_409_when_latest_run_failed(db_client):
    FAILING_JOBS.add("J001")
    run_id = db_client.post("/check", json={"job_dir": "J001"}).json()["run_id"]
    resp = db_client.get("/erp/export/J001")
    assert resp.status_code == 409
    assert resp.json()["detail"] == {"reason": "latest check run did not pass", "run_id": run_id}


def test_erp_export_uses_latest_run_only(db_client):
    FAILING_JOBS.add("J001")
    db_client.post("/check", json={"job_dir": "J001"})
    FAILING_JOBS.clear()
    db_client.post("/check", json={"job_dir": "J001"})
    assert db_client.get("/erp/export/J001").status_code == 200


def test_erp_export_409_when_files_changed_after_passing_run(db_client, jobs_root):
    db_client.post("/check", json={"job_dir": "J001"})
    (jobs_root / "J001" / "bom.csv").write_text("part_id\nJ001-P01\nJ001-P99\n")
    resp = db_client.get("/erp/export/J001")
    assert resp.status_code == 409
    assert "changed" in resp.json()["detail"]["reason"]
