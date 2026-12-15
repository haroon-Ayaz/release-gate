"""Smoke test for the evaluation harness on a tiny corpus (composition counts shrunk)."""
from __future__ import annotations

import json

import pytest

from release_gate.eval import corpus
from release_gate.eval.run_eval import main
from release_gate.models import Manifest


@pytest.fixture
def small_corpus(monkeypatch):
    monkeypatch.setattr(corpus, "CLEAN_COUNT", 2)
    monkeypatch.setattr(corpus, "BENIGN_PER_TYPE", 1)
    monkeypatch.setattr(corpus, "SINGLE_PER_FAULT", 1)
    monkeypatch.setattr(corpus, "MULTI_COUNT", 2)
    monkeypatch.setattr(corpus, "HELD_OUT_COUNT", 1)
    monkeypatch.setattr(corpus, "HELD_OUT_ANY_COUNT", 1)
    monkeypatch.setattr(corpus, "PROBE_PER_TYPE", 1)


def test_eval_smoke_results_and_clean_pass(tmp_path, small_corpus):
    corpus_dir = tmp_path / "corpus"
    out_dir = tmp_path / "out"

    rc = main(["--corpus", str(corpus_dir), "--rebuild", "--out", str(out_dir)])
    assert rc == 0

    manifests = sorted(corpus_dir.glob("E*/manifest.json"))
    assert manifests, "corpus should contain job folders"
    loaded = [Manifest.model_validate_json(p.read_text(encoding="utf-8")) for p in manifests]
    assert {m.category for m in loaded} == {
        "clean", "benign", "fault", "multi_fault", "held_out", "held_out_any"}
    assert sum(m.category == "held_out_any" for m in loaded) == 1
    systemic = [m for m in loaded if m.faults and m.faults[0].fault_type == "systemic_unit_error"]
    assert len(systemic) == 1 and systemic[0].faults[0].expected_rules == []
    assert sum(m.category == "clean" for m in loaded) == 2
    assert sum(m.category == "multi_fault" for m in loaded) == 2
    assert sum(m.category == "held_out" for m in loaded) == 1

    results = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    for key in ("corpus", "false_block", "single_faults", "held_out", "held_out_any", "warnings",
                "systemic_unit_error", "multi_fault", "hard_cases", "runtime_ms", "headline"):
        assert key in results, key
    assert "performance" not in results  # only with --perf
    assert results["held_out_any"]["n"] == 1
    assert results["warnings"]["cross_by_category"]["clean"]["total_warns"] >= 0
    assert results["systemic_unit_error"]["n"] == 1
    assert results["corpus"]["jobs"] == len(loaded)

    # clean jobs must pass in both modes
    assert results["false_block"]["clean_only"]["cross"]["num"] == 0
    assert results["false_block"]["clean_only"]["single"]["num"] == 0

    md = (out_dir / "RESULTS.md").read_text(encoding="utf-8")
    assert "False-block rate" in md
    assert "Held-out, differing twins" in md
    assert "Held-out, any twin pair" in md
    assert "1b. Warnings" in md
    assert "6b. Systemic unit error" in md


def test_feature_localisation_requires_block_rule_part_and_feature():
    from release_gate.eval.run_eval import _feature_localised, _pct
    from release_gate.models import CheckResult, Finding, InjectedFault

    fault = InjectedFault(fault_type="wrong_edging", part_id="J1-P02", expected_rules=["R15"],
                          feature="edge:L2", detail="x")

    def res(**kw):
        base = dict(job_id="J1", part_id="J1-P02", rule_id="R15", rule_name="edging_agreement",
                    message="m", files=["dxf", "bom"], feature="edge:L2")
        base.update(kw)
        return CheckResult(job_id="J1", passed=False, rules_run=["R15"], findings=[Finding(**base)])

    assert _feature_localised(fault, res())
    assert not _feature_localised(fault, res(feature="edge:L1"))
    assert not _feature_localised(fault, res(part_id="J1-P03"))
    assert not _feature_localised(fault, res(rule_id="R01"))
    assert not _feature_localised(fault, res(severity="warn"))
    no_feature = fault.model_copy(update={"feature": None})
    assert not _feature_localised(no_feature, res())


def test_nearest_rank_percentiles():
    from release_gate.eval.run_eval import _pct

    vals = [float(i) for i in range(1, 101)]  # 1..100
    assert _pct(vals, 50) == 50.0
    assert _pct(vals, 95) == 95.0
    assert _pct([7.0], 95) == 7.0
