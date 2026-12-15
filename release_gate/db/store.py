"""Postgres persistence for check runs.

Runs are append-only: the triggers in schema.sql reject UPDATE, DELETE and TRUNCATE on
check_runs, run_files, findings and revisions.
"""
from __future__ import annotations

import os
from importlib import metadata
from pathlib import Path
from typing import Any, Optional

import psycopg
from psycopg.rows import dict_row

from release_gate.models import CheckResult, JobPackage

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
_FALLBACK_VERSION = "0.1.0"


def connect(url: Optional[str] = None) -> psycopg.Connection:
    """Open a connection. Uses `url`, else the DATABASE_URL environment variable.

    Autocommit is on; record_run opens its own transaction.
    """
    dsn = url or os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not set and no url was given")
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def init_schema(conn: psycopg.Connection) -> None:
    """Create tables, indexes and immutability triggers. Idempotent."""
    conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))


def _tool_version() -> str:
    try:
        return metadata.version("release-gate")
    except metadata.PackageNotFoundError:
        return _FALLBACK_VERSION


def _size_or_none(job_dir: str, rel_path: str) -> Optional[int]:
    path = Path(job_dir) / rel_path
    return path.stat().st_size if path.is_file() else None


def record_run(conn: psycopg.Connection, job_dir: str, pkg: JobPackage, result: CheckResult) -> int:
    """Store one check run with its file hashes, revisions and findings. Returns the run id."""
    if result.job_id != pkg.job_id:
        raise ValueError(f"result is for job {result.job_id!r} but package is {pkg.job_id!r}")
    job_id = pkg.job_id

    with conn.transaction():
        conn.execute(
            "INSERT INTO jobs (job_id) VALUES (%s) ON CONFLICT (job_id) DO NOTHING",
            (job_id,),
        )
        run_id = conn.execute(
            """
            INSERT INTO check_runs
                (job_id, mode, passed, n_findings, rules_run, tool_version, job_dir)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                job_id,
                result.mode,
                result.passed,
                len(result.findings),
                list(result.rules_run),
                _tool_version(),
                job_dir,
            ),
        ).fetchone()["id"]

        for rel_path, sha256 in sorted(pkg.file_hashes.items()):
            conn.execute(
                "INSERT INTO run_files (run_id, rel_path, sha256) VALUES (%s, %s, %s)",
                (run_id, rel_path, sha256),
            )
            conn.execute(
                """
                INSERT INTO files (job_id, rel_path, sha256, size_bytes)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (job_id, rel_path, sha256) DO NOTHING
                """,
                (job_id, rel_path, sha256, _size_or_none(job_dir, rel_path)),
            )

        for finding in result.findings:
            conn.execute(
                """
                INSERT INTO findings
                    (run_id, part_id, rule_id, rule_name, severity, message, expected, actual, feature)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    run_id,
                    finding.part_id,
                    finding.rule_id,
                    finding.rule_name,
                    finding.severity,
                    finding.message,
                    finding.expected,
                    finding.actual,
                    finding.feature,
                ),
            )

        # Revisions as each file kind declared them in this run (duplicates kept as observed).
        observed: list[tuple[str, str, str]] = []  # (part_id, file_kind, revision)
        for part_id, drawing in pkg.drawings.items():
            observed.append((part_id, "dxf", drawing.revision))
        for row in pkg.bom:
            observed.append((row.part_id, "bom", row.revision))
        for part_id, program in pkg.programs.items():
            observed.append((part_id, "gcode", program.revision))
        for part_id, file_kind, revision in observed:
            conn.execute(
                """
                INSERT INTO revisions (run_id, job_id, part_id, file_kind, revision)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (run_id, job_id, part_id, file_kind, revision),
            )

        # Latest-known part summary: BOM supplies material and sizes, drawings supply revision.
        bom_by_part: dict[str, Any] = {}
        for row in pkg.bom:
            bom_by_part.setdefault(row.part_id, row)
        for part_id in sorted(set(pkg.drawings) | set(bom_by_part) | set(pkg.programs)):
            row = bom_by_part.get(part_id)
            drawing = pkg.drawings.get(part_id)
            program = pkg.programs.get(part_id)
            revision = (
                drawing.revision if drawing else row.revision if row else program.revision if program else None
            )
            conn.execute(
                """
                INSERT INTO parts
                    (job_id, part_id, material, length_mm, width_mm, thickness_mm, revision)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (job_id, part_id) DO UPDATE SET
                    material = EXCLUDED.material,
                    length_mm = EXCLUDED.length_mm,
                    width_mm = EXCLUDED.width_mm,
                    thickness_mm = EXCLUDED.thickness_mm,
                    revision = EXCLUDED.revision
                """,
                (
                    job_id,
                    part_id,
                    row.material if row else None,
                    row.length_mm if row else (drawing.length_mm if drawing else None),
                    row.width_mm if row else (drawing.width_mm if drawing else None),
                    row.thickness_mm if row else None,
                    revision,
                ),
            )

    return run_id


def latest_run(conn: psycopg.Connection, job_id: str) -> Optional[dict]:
    """Most recent run for a job, or None."""
    return conn.execute(
        "SELECT * FROM check_runs WHERE job_id = %s ORDER BY id DESC LIMIT 1",
        (job_id,),
    ).fetchone()


def list_jobs(conn: psycopg.Connection) -> list[dict]:
    """All known jobs with run count, latest run id and whether that run passed."""
    return conn.execute(
        """
        SELECT j.job_id,
               j.first_seen,
               (SELECT count(*) FROM check_runs r WHERE r.job_id = j.job_id) AS run_count,
               (SELECT max(r.id) FROM check_runs r WHERE r.job_id = j.job_id) AS latest_run_id,
               (SELECT r.passed FROM check_runs r WHERE r.job_id = j.job_id
                 ORDER BY r.id DESC LIMIT 1) AS latest_passed
        FROM jobs j
        ORDER BY j.job_id
        """
    ).fetchall()


def run_findings(conn: psycopg.Connection, run_id: int) -> list[dict]:
    """Findings recorded for one run, in insertion order."""
    return conn.execute(
        """
        SELECT id, part_id, rule_id, rule_name, severity, message, expected, actual, feature
        FROM findings WHERE run_id = %s ORDER BY id
        """,
        (run_id,),
    ).fetchall()


def released_snapshot(conn: psycopg.Connection, run_id: int) -> Optional[dict]:
    """What a run released and checked: run row, exact file hashes, per-part revisions, findings.

    Returns None when no run has that id.
    """
    run = conn.execute("SELECT * FROM check_runs WHERE id = %s", (run_id,)).fetchone()
    if run is None:
        return None
    files = conn.execute(
        "SELECT rel_path, sha256 FROM run_files WHERE run_id = %s ORDER BY rel_path",
        (run_id,),
    ).fetchall()
    revisions = conn.execute(
        """
        SELECT part_id, file_kind, revision FROM revisions
        WHERE run_id = %s ORDER BY part_id, file_kind, id
        """,
        (run_id,),
    ).fetchall()
    return {
        "run": run,
        "files": files,
        "revisions": revisions,
        "findings": run_findings(conn, run_id),
    }
