"""release-gate dashboard (Streamlit, single column for phones).

Run: streamlit run release_gate/dashboard/app.py

Data source: the database (DATABASE_URL) if reachable, otherwise a jobs folder
typed in the sidebar, checked live with the rules engine.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import streamlit as st

from release_gate.dashboard.render import markers_from_findings, render_part_png

st.set_page_config(page_title="Release gate", layout="centered")


# ---------------------------------------------------------------- data loading


def _try_db(url: str) -> Optional[Any]:
    try:
        from release_gate.db import store

        conn = store.connect(url)
        store.list_jobs(conn)  # cheap reachability check
        return conn
    except Exception:
        return None


def load_from_db(conn: Any) -> list[dict]:
    """Latest run per job, using store.list_jobs and store.released_snapshot."""
    from release_gate.db import store

    jobs = []
    for row in store.list_jobs(conn):
        run_id = row["latest_run_id"]
        if run_id is None:
            continue  # job known but never checked
        snap = store.released_snapshot(conn, run_id)
        run = snap["run"]
        job_id = row["job_id"]
        dxf_revs = sorted({r["revision"] for r in snap["revisions"] if r["file_kind"] == "dxf"})
        jobs.append(
            {
                "job_id": job_id,
                "passed": bool(row["latest_passed"]),
                "revision": ",".join(dxf_revs) or "-",
                "run_at": run["started_at"],
                "job_dir": run["job_dir"],
                "findings": [dict(f, job_id=job_id) for f in snap["findings"]],
            }
        )
    return jobs


def load_live(jobs_folder: str) -> list[dict]:
    from release_gate.adapters import load_job
    from release_gate.config import load_config
    from release_gate.library import load_library
    from release_gate.rules.engine import run_checks

    library = load_library()
    config = load_config()
    jobs = []
    for job_dir in sorted(Path(jobs_folder).iterdir()):
        if not (job_dir / "bom.csv").exists():
            continue
        pkg = load_job(str(job_dir))
        result = run_checks(pkg, library, config)
        revisions = sorted({d.revision for d in pkg.drawings.values()})
        jobs.append(
            {
                "job_id": pkg.job_id,
                "passed": result.passed,
                "revision": ",".join(revisions) or "-",
                "run_at": "live",
                "job_dir": str(job_dir),
                "findings": [f.model_dump() for f in result.findings],
            }
        )
    return jobs


@st.cache_data(show_spinner=False)
def explain_text(finding_json: str) -> tuple[str, str]:
    """Return (text, source) for a finding. Cached so LLM calls are not repeated."""
    from release_gate.explain import explain
    from release_gate.models import Finding

    finding = Finding(**json.loads(finding_json))
    exp = explain(finding)
    return exp.text, exp.source


def _fmt_run_at(value: Any) -> str:
    """Format a run time as YYYY-MM-DD HH:MM UTC. Live checks have no stored time."""
    if isinstance(value, datetime):
        when = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
    return str(value)


def _finding_dict(f: dict) -> dict:
    keys = ("job_id", "part_id", "rule_id", "rule_name", "severity", "message", "expected", "actual", "files", "feature")
    out = {k: f.get(k) for k in keys}
    out["job_id"] = out["job_id"] or ""
    out["rule_id"] = out["rule_id"] or "R00"
    out["rule_name"] = out["rule_name"] or "unknown"
    out["message"] = out["message"] or ""
    out["files"] = list(out["files"] or [])
    out["severity"] = out["severity"] or "block"
    out["feature"] = out["feature"] or None
    return out


def _query_param(name: str) -> Optional[str]:
    value = st.query_params.get(name)
    if isinstance(value, list):
        value = value[0] if value else None
    return value or None


# ---------------------------------------------------------------- UI


def _severity_counts(findings: list[dict]) -> tuple[int, int]:
    blocks = sum(1 for f in findings if (f.get("severity") or "block") == "block")
    return blocks, len(findings) - blocks


st.title("Release gate")

db_url = os.environ.get("DATABASE_URL", "")
conn = _try_db(db_url) if db_url else None

st.sidebar.header("Data source")
if conn is not None:
    st.sidebar.success("Database connected")
    jobs = load_from_db(conn)
    source = "database"
else:
    st.sidebar.info("No database. Checking a jobs folder live.")
    folder = st.sidebar.text_input("Jobs folder", value=os.environ.get("RELEASE_GATE_JOBS", "/tmp/jobs"))
    jobs = []
    if folder and Path(folder).is_dir():
        try:
            jobs = load_live(folder)
        except Exception as exc:  # show the problem rather than crash the page
            st.error(f"Could not check jobs: {exc}")
    else:
        st.warning("Enter a folder that contains job folders (each with bom.csv).")
    source = "live"

if not jobs:
    st.stop()

for j in jobs:
    j["blocks"], j["warnings"] = _severity_counts(j["findings"])

# Failing jobs first, then by job id. The first entry is the default job.
ordered = sorted(jobs, key=lambda j: (j["passed"], j["job_id"]))

# -- KPIs
passing = sum(1 for j in jobs if j["passed"])
metrics = [
    ("Jobs checked", len(jobs)),
    ("Passing", passing),
    ("Failing", len(jobs) - passing),
]
if any(j["warnings"] for j in jobs):
    metrics.append(("Jobs with warnings", sum(1 for j in jobs if j["warnings"])))
for col, (label, value) in zip(st.columns(len(metrics)), metrics):
    col.metric(label, value)

# -- job status
st.subheader("Job status")
status_rows = [
    {
        "Job": j["job_id"],
        "Status": "✅ PASS" if j["passed"] else "❌ FAIL",
        "Blocks": j["blocks"],
        "Warnings": j["warnings"],
        "Revision": j["revision"],
        "Last run": _fmt_run_at(j["run_at"]),
    }
    for j in ordered
]
st.dataframe(pd.DataFrame(status_rows), hide_index=True, width="stretch")
st.caption(f"Source: {source}. Synthetic data only.")

# -- findings by rule
st.subheader("Findings by rule")
all_findings = [_finding_dict(f) | {"job_id": j["job_id"]} for j in jobs for f in j["findings"]]
if all_findings:
    counts = pd.Series(
        [f"{f['rule_id']} {f['rule_name']}" for f in all_findings]
    ).value_counts().sort_index()
    st.bar_chart(counts, horizontal=True)
else:
    st.write("No findings.")

# -- per job findings
st.subheader("Findings by job")
job_ids = [j["job_id"] for j in ordered]
requested_job = _query_param("job")
if requested_job and requested_job not in job_ids:
    st.warning(f"Job {requested_job} is not in this data. Showing the first failing job.")
default_job = requested_job if requested_job in job_ids else job_ids[0]
chosen = st.selectbox("Job", job_ids, index=job_ids.index(default_job), key="job_pick")
job = next(j for j in jobs if j["job_id"] == chosen)

job_findings = [_finding_dict(f) for f in job["findings"]]
if not job_findings:
    st.success("No findings for this job.")
else:
    rows = []
    for f in job_findings:
        text, _src = explain_text(json.dumps(
            {k: f[k] for k in ("job_id", "part_id", "rule_id", "rule_name", "severity", "message",
                               "expected", "actual", "files", "feature")},
            sort_keys=True,
        ))
        rows.append(
            {
                "Part": f["part_id"] or "job",
                "Rule": f"{f['rule_id']} {f['rule_name']}",
                "Severity": f["severity"],
                "Feature": f["feature"] or "",
                "Expected": f["expected"] or "",
                "Actual": f["actual"] or "",
                "Explanation": text,
            }
        )
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

# -- per part view
st.subheader("Part view")
parts_with_findings = sorted({f["part_id"] for f in job_findings if f["part_id"]})
drawings_dir = Path(job["job_dir"]) / "drawings" if job.get("job_dir") else None
part_ids = list(parts_with_findings)
if drawings_dir and drawings_dir.is_dir():
    part_ids = sorted(set(part_ids) | {p.stem for p in drawings_dir.glob("*.dxf")})
if not part_ids:
    st.write("No parts to show.")
else:
    requested_part = _query_param("part")
    if requested_part in part_ids:
        default_part = requested_part
    elif parts_with_findings:
        default_part = parts_with_findings[0]
    else:
        default_part = part_ids[0]
    part = st.selectbox(
        "Part",
        part_ids,
        index=part_ids.index(default_part),
        key=f"part_pick_{chosen}",
    )
    dxf = drawings_dir / f"{part}.dxf" if drawings_dir else None
    if dxf is None or not dxf.exists():
        st.warning("No drawing file found for this part.")
    else:
        part_findings = [f for f in job["findings"] if f.get("part_id") == part]
        markers = markers_from_findings(part_findings)
        try:
            png = render_part_png(str(dxf), markers)
            st.image(png, caption=part, width="stretch")
            st.caption(
                "Dark lines: outline and holes. Orange: edge bands. "
                "Red dots: findings with a location."
            )
        except Exception as exc:
            st.error(f"Could not render drawing: {exc}")
