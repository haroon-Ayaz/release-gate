"""API tests against the real generator, adapters, rules and DB (no stubs)."""
from __future__ import annotations

import csv
import os

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from release_gate import api
from release_gate.db import store
from release_gate.generator.cabinet import generate_job
from release_gate.generator.writers import write_job
from release_gate.library import load_library

TEST_DB = "release_gate_test"
DEFAULT_URL = "postgresql://postgres@/release_gate?host=/tmp"
TABLES = "findings, run_files, revisions, check_runs, parts, files, jobs"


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
def real_client(tmp_path, monkeypatch, db_url):
    """Client whose jobs root is tmp_path, with a generated clean job J001 in it."""
    write_job(generate_job("J001", 7, load_library()), str(tmp_path / "J001"))
    monkeypatch.setenv("RELEASE_GATE_JOBS_ROOT", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", db_url)
    with store.connect(db_url) as c:
        c.execute(f"DROP TABLE IF EXISTS {TABLES} CASCADE")
    return TestClient(api.app), tmp_path


def _corrupt_bom_length(job_dir) -> None:
    path = job_dir / "bom.csv"
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames
        rows = list(reader)
    rows[0]["length_mm"] = str(float(rows[0]["length_mm"]) + 50)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_clean_generated_job_passes_and_erp_has_materials(real_client):
    client, _root = real_client
    body = client.post("/check", json={"job_dir": "J001"}).json()
    assert body["passed"] is True, body["findings"]
    assert isinstance(body["run_id"], int)

    erp = client.get("/erp/export/J001")
    assert erp.status_code == 200
    data = erp.json()
    assert data["mock"] is True
    assert data["materials"]
    assert all(m["part_count"] > 0 for m in data["materials"])
    assert all(m["estimated_sheets"] and m["estimated_sheets"] > 0 for m in data["materials"])


def test_absolute_path_inside_root_is_accepted(real_client):
    client, root = real_client
    resp = client.post("/check", json={"job_dir": str(root / "J001")})
    assert resp.status_code == 200
    assert resp.json()["passed"] is True


def test_relative_nested_path_is_resolved_against_root(real_client):
    client, root = real_client
    nested = root / "eval" / "corpus"
    write_job(generate_job("J002", 8, load_library()), str(nested / "J002"))
    assert client.post("/check", json={"job_dir": "eval/corpus/J002"}).json()["job_id"] == "J002"


def test_nonexistent_job_is_404_before_loading(real_client):
    client, _root = real_client
    resp = client.post("/check", json={"job_dir": "eval/corpus/E0300"})
    assert resp.status_code == 404
    assert client.get("/runs/999999").status_code == 404


def test_corrupted_bom_fails_check_and_erp_is_409(real_client):
    client, root = real_client
    assert client.post("/check", json={"job_dir": "J001"}).json()["passed"] is True
    assert client.get("/erp/export/J001").status_code == 200

    _corrupt_bom_length(root / "J001")
    body = client.post("/check", json={"job_dir": "J001"}).json()
    assert body["passed"] is False
    assert any(f["rule_id"] == "R01" for f in body["findings"])

    erp = client.get("/erp/export/J001")
    assert erp.status_code == 409
    assert erp.json()["detail"]["reason"] == "latest check run did not pass"
