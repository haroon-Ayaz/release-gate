"""Evaluation harness: build (or reuse) the seeded corpus, check every job, write results.

Usage: release-gate eval [--corpus DIR] [--rebuild] [--seed N] [--out DIR] [--db] [--llm-guardrail]
or:    python -m release_gate.eval.run_eval --rebuild

The checker only ever receives the JobPackage from load_job; manifest.json is read here, after
the check, to score the result. Nothing is tuned to the numbers: this only measures.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from statistics import fmean
from time import perf_counter
from typing import Optional, Sequence

from release_gate.adapters import load_job
from release_gate.config import load_config
from release_gate.eval.corpus import INDEX_FILE, PROBE_TYPES, build_corpus
from release_gate.library import load_library
from release_gate.models import CheckResult, Finding, InjectedFault, JobPackage, Manifest
from release_gate.rules.engine import run_checks

MODES = ("cross", "single")
TWIN_RE = re.compile(r"G-code of (\S+) and (\S+) swapped")


@dataclass
class JobRun:
    job_id: str
    job_dir: Path
    manifest: Manifest
    pkg: JobPackage
    cross: CheckResult
    single: CheckResult
    load_ms: float
    cross_ms: float
    single_ms: float


# ---------------------------------------------------------------- helpers


def _ratio(num: int, den: int) -> dict:
    return {"num": num, "den": den, "rate": (num / den) if den else None}


def _flagged(res: CheckResult) -> bool:
    return not res.passed


def _localised(fault: InjectedFault, res: CheckResult) -> bool:
    """Some finding names the faulted part (or any part when None) with an expected rule."""
    if not fault.expected_rules:
        return False
    return any(
        f.rule_id in fault.expected_rules and (fault.part_id is None or f.part_id == fault.part_id)
        for f in res.findings
    )


def _twin_parts(fault: InjectedFault) -> set[str]:
    m = TWIN_RE.search(fault.detail)
    if m:
        return {m.group(1), m.group(2)}
    return {fault.part_id} if fault.part_id else set()


def _warned(res: CheckResult) -> bool:
    return any(f.severity == "warn" for f in res.findings)


def _warn_count(res: CheckResult) -> int:
    return sum(f.severity == "warn" for f in res.findings)


def _feature_localised(fault: InjectedFault, res: CheckResult) -> bool:
    """A block finding with an expected rule, on the faulted part, whose feature equals the injected one."""
    if not fault.expected_rules or fault.feature is None:
        return False
    return any(
        f.severity == "block"
        and f.rule_id in fault.expected_rules
        and (fault.part_id is None or f.part_id == fault.part_id)
        and f.feature == fault.feature
        for f in res.findings
    )


def _benign_type(desc: str) -> str:
    return desc.split(":", 1)[0].strip()


def _fmt(r: dict) -> str:
    if r["den"] == 0:
        return "n/a"
    return f"{r['num']}/{r['den']} ({r['rate'] * 100:.1f}%)"


def load_manifests(corpus_dir: Path) -> list[tuple[str, Path, Manifest]]:
    out = []
    for mf in sorted(corpus_dir.glob("E*/manifest.json")):
        out.append((mf.parent.name, mf.parent, Manifest.model_validate_json(mf.read_text(encoding="utf-8"))))
    return out


# ---------------------------------------------------------------- scoring


def _false_block(runs: list[JobRun]) -> dict:
    clean_benign = [r for r in runs if r.manifest.category in ("clean", "benign")]
    out: dict = {"clean_benign": {}, "by_benign_type": {}}
    for mode in MODES:
        out["clean_benign"][mode] = _ratio(
            sum(_flagged(getattr(r, mode)) for r in clean_benign), len(clean_benign))
    types = sorted({_benign_type(d) for r in runs if r.manifest.category == "benign"
                    for d in r.manifest.benign_variations})
    for t in types:
        group = [r for r in runs if r.manifest.category == "benign"
                 and any(_benign_type(d) == t for d in r.manifest.benign_variations)]
        out["by_benign_type"][t] = {mode: _ratio(sum(_flagged(getattr(r, mode)) for r in group), len(group))
                                    for mode in MODES}
    clean = [r for r in runs if r.manifest.category == "clean"]
    out["clean_only"] = {mode: _ratio(sum(_flagged(getattr(r, mode)) for r in clean), len(clean))
                         for mode in MODES}
    return out


def _single_faults(runs: list[JobRun]) -> dict:
    singles = [r for r in runs if r.manifest.category == "fault"
               and r.manifest.faults and r.manifest.faults[0].fault_type not in PROBE_TYPES]
    overall = {mode: _ratio(sum(_flagged(getattr(r, mode)) for r in singles), len(singles)) for mode in MODES}
    by_type: dict = {}
    for name in sorted({r.manifest.faults[0].fault_type for r in singles}):
        group = [r for r in singles if r.manifest.faults[0].fault_type == name]
        entry = {"n": len(group)}
        for mode in MODES:
            entry[f"{mode}_detected"] = _ratio(sum(_flagged(getattr(r, mode)) for r in group), len(group))
            entry[f"{mode}_localised"] = _ratio(
                sum(_localised(r.manifest.faults[0], getattr(r, mode)) for r in group), len(group))
        with_feature = [r for r in group if r.manifest.faults[0].feature is not None]
        entry["feature_n"] = len(with_feature)
        entry["cross_feature_localised"] = _ratio(
            sum(_feature_localised(r.manifest.faults[0], r.cross) for r in with_feature), len(with_feature))
        by_type[name] = entry
    cross_only = sorted(n for n, e in by_type.items()
                        if e["cross_detected"]["num"] > e["single_detected"]["num"])
    single_only = sorted(n for n, e in by_type.items()
                         if e["single_detected"]["num"] > e["cross_detected"]["num"])
    gap = None
    if overall["cross"]["rate"] is not None and overall["single"]["rate"] is not None:
        gap = (overall["cross"]["rate"] - overall["single"]["rate"]) * 100
    return {
        "overall": overall,
        "by_type": by_type,
        "cross_vs_single": {"gap_pp": gap, "more_caught_by_cross": cross_only,
                            "more_caught_by_single": single_only},
    }


def _hole_signature(part) -> list:
    return sorted((round(h.x, 1), round(h.y, 1), h.diameter_mm) for h in part.holes)


def _twin_census(runs: list[JobRun]) -> dict:
    """Twin pairs in clean jobs: same BOM material and same drawing length/width."""
    clean = [r for r in runs if r.manifest.category == "clean"]
    total = identical = jobs_with_diff = 0
    for r in clean:
        pkg = r.pkg
        material: dict[str, str] = {}
        for row in pkg.bom:
            material.setdefault(row.part_id, row.material)
        groups: dict[tuple, list[str]] = {}
        for pid, part in pkg.drawings.items():
            if pid not in material:
                continue
            key = (material[pid], round(part.length_mm, 1), round(part.width_mm, 1))
            groups.setdefault(key, []).append(pid)
        job_has_diff = False
        for pids in groups.values():
            for a, b in combinations(sorted(pids), 2):
                total += 1
                if _hole_signature(pkg.drawings[a]) == _hole_signature(pkg.drawings[b]):
                    identical += 1
                else:
                    job_has_diff = True
        jobs_with_diff += job_has_diff
    differ = total - identical
    return {
        "clean_jobs": len(clean),
        "pairs": total,
        "identical_hole_patterns": _ratio(identical, total),
        "differing_hole_patterns": _ratio(differ, total),
        "clean_jobs_with_differing_pair": _ratio(jobs_with_diff, len(clean)),
    }


def _held_out(runs: list[JobRun]) -> dict:
    ho = [r for r in runs if r.manifest.category == "held_out"]
    out: dict = {"n": len(ho), "detected": {}, "localised": {}, "rules_fired": {}}
    for mode in MODES:
        out["detected"][mode] = _ratio(sum(_flagged(getattr(r, mode)) for r in ho), len(ho))
        loc = 0
        for r in ho:
            parts = _twin_parts(r.manifest.faults[0])
            res = getattr(r, mode)
            if any(f.part_id in parts for f in res.findings):
                loc += 1
        out["localised"][mode] = _ratio(loc, len(ho))
    fired: Counter = Counter()
    for r in ho:
        for f in r.cross.findings:
            fired[f.rule_id] += 1
    out["rules_fired"] = dict(sorted(fired.items()))
    out["jobs_with_no_finding"] = sum(1 for r in ho if not r.cross.findings)
    out["twin_census"] = _twin_census(runs)
    return out


def _held_out_any(runs: list[JobRun]) -> dict:
    """Any twin pair, identical programs allowed. Identical = equal DRAWING hole sets (rounded)."""
    ha = [r for r in runs if r.manifest.category == "held_out_any"]
    out: dict = {"n": len(ha), "detected": {}}
    for mode in MODES:
        out["detected"][mode] = _ratio(sum(_flagged(getattr(r, mode)) for r in ha), len(ha))
    identical, differing = [], []
    for r in ha:
        a, b = sorted(_twin_parts(r.manifest.faults[0]))
        same = _hole_signature(r.pkg.drawings[a]) == _hole_signature(r.pkg.drawings[b])
        (identical if same else differing).append(r)
    out["pairs_identical"] = len(identical)
    out["pairs_differing"] = len(differing)
    out["detected_identical"] = {mode: _ratio(sum(_flagged(getattr(r, mode)) for r in identical),
                                              len(identical)) for mode in MODES}
    out["detected_differing"] = {mode: _ratio(sum(_flagged(getattr(r, mode)) for r in differing),
                                              len(differing)) for mode in MODES}
    fired: Counter = Counter(f.rule_id for r in ha for f in r.cross.findings)
    out["rules_fired"] = dict(sorted(fired.items()))
    return out


def _warnings(runs: list[JobRun]) -> dict:
    """Warn-severity findings (cross mode). They never fail a job."""
    by_cat: dict = {}
    for cat in sorted({r.manifest.category for r in runs}):
        grp = [r for r in runs if r.manifest.category == cat]
        by_cat[cat] = {
            "jobs_with_warn": _ratio(sum(_warned(r.cross) for r in grp), len(grp)),
            "total_warns": sum(_warn_count(r.cross) for r in grp),
        }
    clean_benign = [r for r in runs if r.manifest.category in ("clean", "benign")]
    probe = [r for r in runs if r.manifest.faults and r.manifest.faults[0].fault_type == "moved_hole_inside_tol"]
    return {
        "cross_by_category": by_cat,
        "clean_benign_warned": _ratio(sum(_warned(r.cross) for r in clean_benign), len(clean_benign)),
        "moved_hole_inside_tol": {
            "passed": _ratio(sum(r.cross.passed for r in probe), len(probe)),
            "warned": _ratio(sum(_warned(r.cross) for r in probe), len(probe)),
        },
    }


def _systemic(runs: list[JobRun]) -> dict:
    sy = [r for r in runs if r.manifest.faults and r.manifest.faults[0].fault_type == "systemic_unit_error"]
    return {
        "n": len(sy),
        "detected": {mode: _ratio(sum(_flagged(getattr(r, mode)) for r in sy), len(sy)) for mode in MODES},
        "rules_fired": {
            mode: dict(sorted(Counter(f.rule_id for r in sy for f in getattr(r, mode).findings).items()))
            for mode in MODES
        },
    }


def _multi(runs: list[JobRun]) -> dict:
    multi = [r for r in runs if r.manifest.category == "multi_fault"]
    total_faults = sum(len(r.manifest.faults) for r in multi)
    out: dict = {"jobs": len(multi), "injected_faults": total_faults,
                 "job_detected": {}, "fault_localised": {}}
    for mode in MODES:
        out["job_detected"][mode] = _ratio(sum(_flagged(getattr(r, mode)) for r in multi), len(multi))
        loc = sum(_localised(f, getattr(r, mode)) for r in multi for f in r.manifest.faults)
        out["fault_localised"][mode] = _ratio(loc, total_faults)
    out["faults_per_job"] = dict(sorted(Counter(len(r.manifest.faults) for r in multi).items()))
    return out


def _hard_cases(runs: list[JobRun]) -> dict:
    out: dict = {}
    for name, expected in PROBE_TYPES.items():
        group = [r for r in runs if r.manifest.faults and r.manifest.faults[0].fault_type == name]
        if name == "systemic_unit_error":
            label = "measure"
        elif not expected:
            label = "pass"
        else:
            label = f"flag, {'/'.join(expected)}"
        entry: dict = {"n": len(group), "expected": label}
        for mode in MODES:
            entry[f"{mode}_flagged"] = _ratio(sum(_flagged(getattr(r, mode)) for r in group), len(group))
            entry[f"{mode}_passed"] = _ratio(sum(getattr(r, mode).passed for r in group), len(group))
            entry[f"{mode}_localised"] = _ratio(
                sum(_localised(r.manifest.faults[0], getattr(r, mode)) for r in group), len(group))
        out[name] = entry
    return out


def _runtime(runs: list[JobRun]) -> dict:
    n = len(runs) or 1
    return {
        "jobs": len(runs),
        "load_ms_mean": sum(r.load_ms for r in runs) / n,
        "cross_check_ms_mean": sum(r.cross_ms for r in runs) / n,
        "single_check_ms_mean": sum(r.single_ms for r in runs) / n,
        "load_plus_cross_ms_mean": sum(r.load_ms + r.cross_ms for r in runs) / n,
    }


# ---------------------------------------------------------------- optional sinks


def _record_db(runs: list[JobRun]) -> dict:
    from release_gate.db import store

    conn = store.connect()
    try:
        store.init_schema(conn)
        run_ids = [store.record_run(conn, str(r.job_dir.resolve()), r.pkg, r.cross) for r in runs]
        db_bytes = conn.execute("SELECT pg_database_size(current_database()) AS b").fetchone()["b"]
    finally:
        conn.close()
    return {"cross_runs_recorded": len(run_ids), "first_run_id": run_ids[0] if run_ids else None,
            "last_run_id": run_ids[-1] if run_ids else None,
            "db_size_mb": db_bytes / (1024 * 1024)}


def _pct(sorted_vals: list[float], p: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    return sorted_vals[max(0, math.ceil(p / 100 * len(sorted_vals)) - 1)]


def _perf_api(corpus_dir: Path, job_ids: list[str]) -> dict:
    """Time POST /check through FastAPI's TestClient on each job (cross mode).

    RELEASE_GATE_JOBS_ROOT is pointed at the corpus for the duration. The first request is a
    warm-up and is not timed. Runs are recorded in the database when DATABASE_URL is reachable.
    """
    from fastapi.testclient import TestClient

    from release_gate.api import app

    old_root = os.environ.get("RELEASE_GATE_JOBS_ROOT")
    os.environ["RELEASE_GATE_JOBS_ROOT"] = str(corpus_dir.resolve())
    times: list[float] = []
    statuses: Counter = Counter()
    with_run_id = 0
    try:
        client = TestClient(app)
        client.post("/check", json={"job_dir": job_ids[0], "mode": "cross"})  # warm-up
        for job_id in job_ids:
            t0 = perf_counter()
            resp = client.post("/check", json={"job_dir": job_id, "mode": "cross"})
            times.append((perf_counter() - t0) * 1000)
            statuses[resp.status_code] += 1
            if resp.status_code == 200 and resp.json().get("run_id") is not None:
                with_run_id += 1
    finally:
        if old_root is None:
            os.environ.pop("RELEASE_GATE_JOBS_ROOT", None)
        else:
            os.environ["RELEASE_GATE_JOBS_ROOT"] = old_root
    ordered = sorted(times)
    return {
        "endpoint": "POST /check (mode cross), FastAPI TestClient, in-process",
        "requests": len(times),
        "status_codes": {str(k): v for k, v in sorted(statuses.items())},
        "runs_recorded_in_db": with_run_id,
        "mean_ms": fmean(ordered),
        "p50_ms": _pct(ordered, 50),
        "p95_ms": _pct(ordered, 95),
    }


def _guardrail(runs: list[JobRun]) -> dict:
    from release_gate.explain import guardrail_report

    findings: list[Finding] = []
    for r in runs:
        if r.manifest.category not in ("clean", "benign"):
            findings.extend(r.cross.findings)
    report = guardrail_report(findings)
    details = report.pop("details", [])
    report["details_count"] = len(details)
    report["findings_scored"] = len(findings)
    return report


# ---------------------------------------------------------------- markdown


def _md_table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _twin_census_line(tc: dict) -> str:
    ident, differ = tc["identical_hole_patterns"], tc["differing_hole_patterns"]
    if tc["pairs"] == 0:
        return "- Twin census (clean jobs): 0 pairs."
    return (
        f"- Twin census (clean jobs): {tc['pairs']} pairs; "
        f"{ident['num']} ({ident['rate'] * 100:.1f}%) identical hole patterns "
        f"(swap undetectable and physically harmless); "
        f"{differ['num']} ({differ['rate'] * 100:.1f}%) differ (the swaps this test uses)."
    )


def render_markdown(res: dict) -> str:
    c = res["corpus"]
    fb = res["false_block"]
    sf = res["single_faults"]
    ho = res["held_out"]
    mf = res["multi_fault"]
    hc = res["hard_cases"]
    rt = res["runtime_ms"]
    gap = sf["cross_vs_single"]["gap_pp"]
    wn, ha, sy = res["warnings"], res["held_out_any"], res["systemic_unit_error"]
    parts = [
        "# release-gate evaluation results",
        "",
        f"Corpus: {c['jobs']} synthetic jobs (seed {c['seed']}), categories: "
        + ", ".join(f"{k} {v}" for k, v in sorted(c["counts_by_category"].items()))
        + ". All jobs are synthetic; no real iMOS, ERP or manufacturing data.",
        "",
        "Job flagged = `passed` is false (any block finding). `cross` = all rules, "
        "`single` = single-file rules only.",
        "",
        "## 1. False-block rate (clean + benign, must PASS)",
        "",
        _md_table(["Set", "cross", "single"], [
            ["clean + benign (all)", _fmt(fb["clean_benign"]["cross"]), _fmt(fb["clean_benign"]["single"])],
            ["clean only", _fmt(fb["clean_only"]["cross"]), _fmt(fb["clean_only"]["single"])],
        ]),
        "",
        _md_table(["Benign type", "cross", "single"], [
            [t, _fmt(v["cross"]), _fmt(v["single"])] for t, v in fb["by_benign_type"].items()
        ]),
        "",
        "## 1b. Warnings (cross mode; warn findings never fail a job)",
        "",
        _md_table(["Category", "n", "jobs with >=1 warn", "total warn findings"], [
            [cat, v["jobs_with_warn"]["den"], _fmt(v["jobs_with_warn"]), v["total_warns"]]
            for cat, v in wn["cross_by_category"].items()
        ]),
        "",
        f"- Clean + benign with >=1 warn: {_fmt(wn['clean_benign_warned'])}",
        f"- moved_hole_inside_tol probe (n={wn['moved_hole_inside_tol']['passed']['den']}): "
        f"passed {_fmt(wn['moved_hole_inside_tol']['passed'])}, "
        f"warned {_fmt(wn['moved_hole_inside_tol']['warned'])}",
        "",
        "## 2. Cross vs single gap",
        "",
        f"Single-fault detection overall: cross {_fmt(sf['overall']['cross'])}, "
        f"single {_fmt(sf['overall']['single'])}, gap "
        + (f"{gap:+.1f} pp." if gap is not None else "n/a."),
        "",
        "Fault types caught more often by cross: "
        + (", ".join(sf["cross_vs_single"]["more_caught_by_cross"]) or "none") + ".",
        "",
        "## 3. Held-out, differing twins (twin_swap, no rule written for it)",
        "",
        f"- Detected (job flagged): cross {_fmt(ho['detected']['cross'])}, single {_fmt(ho['detected']['single'])}",
        f"- Localised to either swapped part: cross {_fmt(ho['localised']['cross'])}, "
        f"single {_fmt(ho['localised']['single'])}",
        "- Rules that fired (cross, all findings): "
        + (", ".join(f"{k} x{v}" for k, v in ho["rules_fired"].items()) or "none") + ".",
        _twin_census_line(ho["twin_census"]),
        "",
        "## 3b. Held-out, any twin pair (identical programs allowed)",
        "",
        f"- Pairs swapped: {ha['n']}; identical drawing hole sets: {ha['pairs_identical']}; "
        f"differing: {ha['pairs_differing']}",
        f"- Detected (job flagged): cross {_fmt(ha['detected']['cross'])}, single {_fmt(ha['detected']['single'])}",
        f"- Detected, identical twins: cross {_fmt(ha['detected_identical']['cross'])}; "
        f"differing twins: cross {_fmt(ha['detected_differing']['cross'])}",
        "- Rules that fired (cross, all findings): "
        + (", ".join(f"{k} x{v}" for k, v in ha["rules_fired"].items()) or "none") + ".",
        "",
        "## 4. Per-fault detection and localisation",
        "",
        _md_table(
            ["Fault type", "n", "detected cross", "detected single", "localised cross", "localised single",
             "feature-localised cross (jobs with feature)"],
            [
                [name, e["n"], _fmt(e["cross_detected"]), _fmt(e["single_detected"]),
                 _fmt(e["cross_localised"]), _fmt(e["single_localised"]),
                 _fmt(e["cross_feature_localised"]) if e["feature_n"] else "n/a (no feature)"]
                for name, e in sf["by_type"].items()
            ] + [[
                "**all single-fault jobs**", sf["overall"]["cross"]["den"], _fmt(sf["overall"]["cross"]),
                _fmt(sf["overall"]["single"]), "", "", "",
            ]],
        ),
        "",
        "Part-level localisation: a finding on the faulted part with an expected rule. Feature-level: "
        "additionally a block finding whose `feature` equals the injected feature.",
        "",
        "## 5. Multi-fault (2 or 3 faults, different parts)",
        "",
        f"- Job detected: cross {_fmt(mf['job_detected']['cross'])}, single {_fmt(mf['job_detected']['single'])}",
        f"- Per injected fault localised: cross {_fmt(mf['fault_localised']['cross'])}, "
        f"single {_fmt(mf['fault_localised']['single'])}",
        "",
        "## 6. Hard-case probes (reported separately, not in headline metrics)",
        "",
        _md_table(
            ["Probe", "n", "expected", "cross outcome", "single outcome", "localised cross", "localised single"],
            [
                [name, e["n"], e["expected"],
                 (_fmt(e["cross_passed"]) + " passed" if not PROBE_TYPES[name]
                  else _fmt(e["cross_flagged"]) + " flagged"),
                 (_fmt(e["single_passed"]) + " passed" if not PROBE_TYPES[name]
                  else _fmt(e["single_flagged"]) + " flagged"),
                 "n/a" if not PROBE_TYPES[name] else _fmt(e["cross_localised"]),
                 "n/a" if not PROBE_TYPES[name] else _fmt(e["single_localised"])]
                for name, e in hc.items()
            ],
        ),
        "",
        "systemic_unit_error was hypothesised as a blind spot (all three files agree); it is caught because "
        "tool diameters and router radius come from the library, which the export bug cannot rescale.",
        "",
        "## 6b. Systemic unit error (known blind spot; expected: nothing fires)",
        "",
        f"- n={sy['n']}; detected cross {_fmt(sy['detected']['cross'])}, "
        f"single {_fmt(sy['detected']['single'])}",
        "- Rules that fired, cross: "
        + (", ".join(f"{k} x{v}" for k, v in sy["rules_fired"]["cross"].items()) or "none")
        + "; single: "
        + (", ".join(f"{k} x{v}" for k, v in sy["rules_fired"]["single"].items()) or "none") + ".",
        "",
        "## 7. Runtime (mean per job)",
        "",
        f"- load + cross check: {rt['load_plus_cross_ms_mean']:.1f} ms "
        f"(load {rt['load_ms_mean']:.1f} ms, cross {rt['cross_check_ms_mean']:.1f} ms)",
        f"- single check: {rt['single_check_ms_mean']:.1f} ms",
        "",
    ]
    if "performance" in res:
        pf = res["performance"]["api"]
        parts += [
            "## 8. Performance",
            "",
            f"- {pf['endpoint']}: {pf['requests']} requests over the clean jobs, "
            f"status codes {pf['status_codes']}, runs recorded in DB: {pf['runs_recorded_in_db']}",
            f"- mean {pf['mean_ms']:.1f} ms, p50 {pf['p50_ms']:.1f} ms, p95 {pf['p95_ms']:.1f} ms",
            "",
        ]
    if "db" in res:
        parts += ["## Database", "",
                  f"- Cross runs recorded: {res['db']['cross_runs_recorded']}",
                  f"- Database size after the --db run: {res['db']['db_size_mb']:.1f} MB", ""]
    if "llm_guardrail" in res:
        g = res["llm_guardrail"]
        parts += ["## LLM guardrail (fault-job findings)", "",
                  f"- Findings scored: {g.get('findings_scored')}, total: {g.get('total')}, "
                  f"llm: {g.get('llm')}, template: {g.get('template')}, violations: {g.get('violations')}", ""]
    return "\n".join(parts)


# ---------------------------------------------------------------- main


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="release-gate eval", description="Run the evaluation harness.")
    p.add_argument("--corpus", default="eval/corpus", help="corpus directory (default eval/corpus)")
    p.add_argument("--rebuild", action="store_true", help="regenerate the corpus before evaluating")
    p.add_argument("--seed", type=int, default=2026, help="corpus seed used when building")
    p.add_argument("--out", default="eval/", help="directory for results.json and RESULTS.md")
    p.add_argument("--db", action="store_true", help="record every cross run in Postgres")
    p.add_argument("--llm-guardrail", action="store_true", help="score explanations of fault-job findings")
    p.add_argument("--perf", action="store_true",
                   help="time POST /check on the clean jobs via the API (records runs if DATABASE_URL is set)")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(list(argv) if argv is not None else None)
    corpus_dir = Path(args.corpus)
    if args.rebuild or not load_manifests(corpus_dir):
        print(f"building corpus in {corpus_dir} (seed {args.seed})")
        build_corpus(str(corpus_dir), seed=args.seed)

    index_path = corpus_dir / INDEX_FILE
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}

    library = load_library()
    config = load_config()
    runs: list[JobRun] = []
    for job_id, job_dir, manifest in load_manifests(corpus_dir):
        t0 = perf_counter()
        pkg = load_job(str(job_dir))
        t1 = perf_counter()
        cross = run_checks(pkg, library, config, mode="cross")
        t2 = perf_counter()
        single = run_checks(pkg, library, config, mode="single")
        t3 = perf_counter()
        runs.append(JobRun(job_id, job_dir, manifest, pkg, cross, single,
                           (t1 - t0) * 1000, (t2 - t1) * 1000, (t3 - t2) * 1000))
    print(f"checked {len(runs)} jobs")

    results: dict = {
        "corpus": {
            "dir": str(corpus_dir),
            "seed": index.get("seed", args.seed),
            "jobs": len(runs),
            "counts_by_category": dict(Counter(r.manifest.category for r in runs)),
            "injector_retries": index.get("injector_retries", {}),
        },
        "false_block": _false_block(runs),
        "single_faults": _single_faults(runs),
        "held_out": _held_out(runs),
        "held_out_any": _held_out_any(runs),
        "warnings": _warnings(runs),
        "systemic_unit_error": _systemic(runs),
        "multi_fault": _multi(runs),
        "hard_cases": _hard_cases(runs),
        "runtime_ms": _runtime(runs),
    }
    # headline order in RESULTS.md is fixed by render_markdown; keys here are for tooling
    results["headline"] = {
        "false_block_rate": results["false_block"]["clean_benign"],
        "cross_vs_single_gap_pp": results["single_faults"]["cross_vs_single"]["gap_pp"],
        "held_out_detected": results["held_out"]["detected"],
        "held_out_any_detected": results["held_out_any"]["detected"],
        "single_fault_detected": results["single_faults"]["overall"],
        "multi_fault_job_detected": results["multi_fault"]["job_detected"],
    }
    if args.db:
        results["db"] = _record_db(runs)
    if args.perf:
        clean_ids = [r.job_id for r in runs if r.manifest.category == "clean"]
        api = _perf_api(corpus_dir, clean_ids)
        results["performance"] = {"api": api}
        print(f"API check: mean {api['mean_ms']:.1f} ms, p50 {api['p50_ms']:.1f} ms, p95 {api['p95_ms']:.1f} ms")
    if args.llm_guardrail:
        results["llm_guardrail"] = _guardrail(runs)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out_dir / "RESULTS.md").write_text(render_markdown(results), encoding="utf-8")
    print(f"wrote {out_dir / 'results.json'} and {out_dir / 'RESULTS.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
