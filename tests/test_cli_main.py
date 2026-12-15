"""Tests for release_gate.cli. Other workers' modules are stubbed via sys.modules."""
from __future__ import annotations

import json
import os
import sys
import types

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from release_gate import cli
from release_gate.db import store
from release_gate.models import CheckResult, DrawingPart, Finding, JobPackage

TEST_DB = "release_gate_test"
DEFAULT_URL = "postgresql://postgres@/release_gate?host=/tmp"
TABLES = "findings, run_files, revisions, check_runs, parts, files, jobs"

CALLS: dict[str, list] = {}
FAILING: set[str] = set()


def _stub_load_job(job_dir: str) -> JobPackage:
    job_id = os.path.basename(os.path.normpath(job_dir))
    CALLS.setdefault("load_job", []).append(job_dir)
    if str(job_dir) in CALLS.get("missing", set()):
        raise FileNotFoundError(2, "job folder does not exist", job_dir)
    return JobPackage(
        job_id=job_id,
        drawings={f"{job_id}-P01": DrawingPart(part_id=f"{job_id}-P01", revision="A", length_mm=600, width_mm=400)},
        bom=[],
        programs={},
        file_hashes={"bom.csv": "ab" * 32},
    )


def _stub_run_checks(pkg, library, config, mode="cross") -> CheckResult:
    CALLS.setdefault("run_checks", []).append((pkg.job_id, mode))
    if pkg.job_id in FAILING:
        return CheckResult(
            job_id=pkg.job_id, passed=False, mode=mode, rules_run=["R01", "R02"],
            findings=[Finding(job_id=pkg.job_id, part_id=f"{pkg.job_id}-P01", rule_id="R01",
                              rule_name="drawing_bom_dimensions", message="outline 560 vs BOM 600",
                              expected="600.0", actual="560.0", files=["dxf", "bom"])],
        )
    return CheckResult(job_id=pkg.job_id, passed=True, mode=mode, rules_run=["R01", "R02"], findings=[])


@pytest.fixture(autouse=True)
def stub_modules(monkeypatch):
    CALLS.clear()
    FAILING.clear()
    stubs = {
        "release_gate.adapters": {"load_job": _stub_load_job},
        "release_gate.library": {"load_library": lambda path=None: "LIB"},
        "release_gate.config": {"load_config": lambda path=None: "CFG"},
        "release_gate.rules.engine": {"run_checks": _stub_run_checks},
    }
    for name, attrs in stubs.items():
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        monkeypatch.setitem(sys.modules, name, mod)


def test_check_pass_exits_zero(tmp_path, capsys):
    rc = cli.main(["check", str(tmp_path / "J001")])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.startswith("PASS  job J001")
    assert CALLS["run_checks"] == [("J001", "cross")]


def test_check_fail_exits_one_and_prints_table(tmp_path, capsys):
    FAILING.add("J002")
    rc = cli.main(["check", str(tmp_path / "J002"), "--mode", "single"])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.startswith("FAIL  job J002  mode=single")
    for token in ("SEV", "PART", "RULE", "EXPECTED", "J002-P01", "R01 drawing_bom_dimensions", "600.0", "560.0"):
        assert token in out
    assert CALLS["run_checks"] == [("J002", "single")]


def test_check_json_output(tmp_path, capsys):
    FAILING.add("J003")
    rc = cli.main(["check", str(tmp_path / "J003"), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert data["job_id"] == "J003"
    assert data["passed"] is False
    assert data["findings"][0]["rule_id"] == "R01"
    assert "run_id" not in data


def test_check_missing_folder_exits_two_with_error(tmp_path, capsys):
    missing = tmp_path / "does-not-exist"
    CALLS["missing"] = {str(missing)}
    rc = cli.main(["check", str(missing)])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err.startswith("error: ")
    assert "Traceback" not in captured.err
    assert captured.out == ""
    assert "run_checks" not in CALLS


def test_check_rejects_unknown_mode(tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["check", str(tmp_path), "--mode", "triple"])


def test_generate_seeds_and_job_ids(tmp_path, monkeypatch, capsys):
    generated, written = [], []
    gen_mod = types.ModuleType("release_gate.generator.cabinet")
    gen_mod.generate_job = lambda job_id, seed, library: (generated.append((job_id, seed, library)) or f"PKG-{job_id}")
    wr_mod = types.ModuleType("release_gate.generator.writers")
    wr_mod.write_job = lambda pkg, out_dir, layer_style="default": written.append((pkg, out_dir))
    monkeypatch.setitem(sys.modules, "release_gate.generator.cabinet", gen_mod)
    monkeypatch.setitem(sys.modules, "release_gate.generator.writers", wr_mod)

    out = tmp_path / "gen"
    rc = cli.main(["generate", "--out", str(out), "--n", "3", "--seed", "10"])
    assert rc == 0
    assert [(j, s) for j, s, _ in generated] == [("J001", 10), ("J002", 11), ("J003", 12)]
    assert all(lib == "LIB" for _, _, lib in generated)
    assert written == [("PKG-J001", str(out / "J001")), ("PKG-J002", str(out / "J002")),
                       ("PKG-J003", str(out / "J003"))]
    assert "J002" in capsys.readouterr().out


def test_eval_delegates_to_run_eval(monkeypatch):
    seen = {}

    def fake_eval_main(argv):
        seen["argv"] = list(argv)
        return 0

    eval_mod = types.ModuleType("release_gate.eval.run_eval")
    eval_mod.main = fake_eval_main
    monkeypatch.setitem(sys.modules, "release_gate.eval.run_eval", eval_mod)
    assert cli.main(["eval", "--suite", "smoke", "--n", "5"]) == 0
    assert seen["argv"] == ["--suite", "smoke", "--n", "5"]


def test_no_command_prints_help_and_returns_2(capsys):
    assert cli.main([]) == 2
    assert "usage" in capsys.readouterr().out


# ------------------------------------------------------------------ database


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


def test_db_init_creates_schema(db_url, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", db_url)
    with store.connect(db_url) as c:
        c.execute(f"DROP TABLE IF EXISTS {TABLES} CASCADE")
    assert cli.main(["db-init"]) == 0
    assert cli.main(["db-init"]) == 0  # idempotent
    assert "schema ready" in capsys.readouterr().out
    with store.connect(db_url) as c:
        assert store.latest_run(c, "J001") is None


def test_check_with_db_records_run_and_prints_id(db_url, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DATABASE_URL", db_url)
    with store.connect(db_url) as c:
        c.execute(f"DROP TABLE IF EXISTS {TABLES} CASCADE")
    FAILING.add("J004")
    rc = cli.main(["check", str(tmp_path / "J004"), "--db"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "recorded run id:" in out
    run_id = int(out.rsplit(":", 1)[1])
    with store.connect(db_url) as c:
        latest = store.latest_run(c, "J004")
        assert latest["id"] == run_id
        assert latest["passed"] is False
        assert latest["job_dir"] == os.path.abspath(str(tmp_path / "J004"))
