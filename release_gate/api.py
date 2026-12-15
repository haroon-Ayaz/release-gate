"""HTTP API for release-gate (FastAPI).

`job_dir` in requests is relative to RELEASE_GATE_JOBS_ROOT (default ./jobs); an absolute
path is accepted only if it lies inside that root. Persistence is
optional: when DATABASE_URL is unreachable, /check still answers without a run_id and
the run-history endpoints return 503.
"""
from __future__ import annotations

import math
import os
from typing import Any, Literal, Optional

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from release_gate.db import store

app = FastAPI(title="release-gate", version="0.1.0")

ERP_MOCK_NOTE = "Mock ERP export — not a real ERP integration"
SHEET_UTILISATION = 0.8


class CheckRequest(BaseModel):
    job_dir: str
    mode: Literal["cross", "single"] = "cross"


def _jobs_root() -> str:
    return os.path.realpath(os.environ.get("RELEASE_GATE_JOBS_ROOT", "./jobs"))


def _resolve_job_dir(job_dir: str) -> str:
    """Resolve a job folder inside RELEASE_GATE_JOBS_ROOT.

    `job_dir` may be relative to the jobs root (e.g. "eval/corpus/E0300") or an absolute path
    inside it. Anything resolving outside the root (including via symlinks) is a 400; a path
    that is inside the root but is not an existing directory is a 404. Both checks run before
    any job file is read.
    """
    root = _jobs_root()
    try:
        base = job_dir if os.path.isabs(job_dir) else os.path.join(root, job_dir)
        candidate = os.path.realpath(base)
        inside = os.path.commonpath([root, candidate]) == root and candidate != root
    except ValueError:  # e.g. embedded NUL byte
        inside = False
    if not inside:
        raise HTTPException(status_code=400, detail="job_dir must be inside RELEASE_GATE_JOBS_ROOT")
    if not os.path.isdir(candidate):
        raise HTTPException(status_code=404, detail=f"job folder not found: {job_dir}")
    return candidate


def _open_db() -> Optional[psycopg.Connection]:
    """Connection with schema ensured, or None when no database is available."""
    try:
        conn = store.connect()
    except (RuntimeError, psycopg.Error):
        return None
    try:
        store.init_schema(conn)
    except psycopg.Error:
        conn.close()
        return None
    return conn


def _require_db() -> psycopg.Connection:
    conn = _open_db()
    if conn is None:
        raise HTTPException(status_code=503, detail="database unavailable (set DATABASE_URL)")
    return conn


def _load_and_check(job_dir: str, mode: str) -> tuple[Any, Any]:
    from release_gate.adapters import load_job
    from release_gate.config import load_config
    from release_gate.library import load_library
    from release_gate.rules.engine import run_checks

    try:
        pkg = load_job(job_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"job folder not found: {exc.filename or job_dir}")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"job could not be read: {exc}")
    result = run_checks(pkg, load_library(), load_config(), mode=mode)
    return pkg, result


@app.post("/check")
def check(req: CheckRequest) -> dict:
    job_dir = _resolve_job_dir(req.job_dir)
    pkg, result = _load_and_check(job_dir, req.mode)
    payload = result.model_dump()

    conn = _open_db()
    if conn is None:
        return payload
    try:
        run_id = store.record_run(conn, job_dir, pkg, result)
    finally:
        conn.close()
    payload["run_id"] = run_id
    return payload


@app.get("/jobs")
def list_jobs() -> list[dict]:
    conn = _require_db()
    try:
        return store.list_jobs(conn)
    finally:
        conn.close()


@app.get("/jobs/{job_id}/latest")
def job_latest(job_id: str) -> dict:
    conn = _require_db()
    try:
        run = store.latest_run(conn, job_id)
    finally:
        conn.close()
    if run is None:
        raise HTTPException(status_code=404, detail=f"no runs for job {job_id}")
    return run


@app.get("/runs/{run_id}")
def run_snapshot(run_id: int) -> dict:
    conn = _require_db()
    try:
        snap = store.released_snapshot(conn, run_id)
    finally:
        conn.close()
    if snap is None:
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")
    return snap


def _material_requirements(pkg: Any, library: Any) -> tuple[list[dict], list[str]]:
    totals: dict[str, dict[str, float]] = {}
    for row in pkg.bom:
        t = totals.setdefault(row.material, {"part_count": 0, "area_m2": 0.0})
        t["part_count"] += row.quantity
        t["area_m2"] += row.quantity * row.length_mm * row.width_mm / 1_000_000

    materials: list[dict] = []
    unknown: list[str] = []
    for code in sorted(totals):
        t = totals[code]
        material = library.materials.get(code)
        entry: dict[str, Any] = {
            "material": code,
            "part_count": int(t["part_count"]),
            "total_area_m2": round(t["area_m2"], 4),
            "sheet_size_mm": None,
            "estimated_sheets": None,
        }
        if material is None:
            unknown.append(code)
        else:
            sheet_m2 = material.sheet_length_mm * material.sheet_width_mm / 1_000_000
            usable_m2 = sheet_m2 * SHEET_UTILISATION
            entry["sheet_size_mm"] = [material.sheet_length_mm, material.sheet_width_mm]
            entry["estimated_sheets"] = math.ceil(round(t["area_m2"] / usable_m2, 9))
        materials.append(entry)
    return materials, unknown


@app.get("/erp/export/{job_id}")
def erp_export(job_id: str) -> dict:
    from release_gate.library import load_library

    conn = _require_db()
    try:
        run = store.latest_run(conn, job_id)
        if run is None:
            raise HTTPException(status_code=409, detail={"reason": f"no check run exists for job {job_id}"})
        if not run["passed"]:
            raise HTTPException(
                status_code=409,
                detail={"reason": "latest check run did not pass", "run_id": run["id"]},
            )
        snap = store.released_snapshot(conn, run["id"])
    finally:
        conn.close()

    job_dir = _resolve_job_dir(run["job_dir"])
    from release_gate.adapters import load_job

    try:
        pkg = load_job(job_dir)
    except FileNotFoundError:
        raise HTTPException(status_code=409, detail={"reason": "job folder is gone", "run_id": run["id"]})
    released = {f["rel_path"]: f["sha256"] for f in snap["files"]}
    if dict(pkg.file_hashes) != released:
        raise HTTPException(
            status_code=409,
            detail={"reason": "job files changed since the passing run", "run_id": run["id"]},
        )

    if not pkg.bom:
        raise HTTPException(status_code=409, detail={"reason": "no BOM rows", "run_id": run["id"]})
    materials, unknown = _material_requirements(pkg, load_library())
    return {
        "mock": True,
        "note": ERP_MOCK_NOTE,
        "job_id": job_id,
        "run_id": run["id"],
        "materials": materials,
        "unknown_materials": unknown,
    }
