"""Tests for the CI regression gate (release_gate.eval.gate) on synthetic results dicts."""
from __future__ import annotations

import copy
import json

import pytest

from release_gate.eval import gate
from release_gate.faults.inject import FAULTS


def _ratio(num, den):
    return {"num": num, "den": den, "rate": (num / den) if den else None}


@pytest.fixture
def passing_results():
    by_type = {
        name: {"n": 20, "cross_detected": _ratio(20, 20), "single_detected": _ratio(5, 20)}
        for name in FAULTS
    }
    return {
        "false_block": {"clean_benign": {"cross": _ratio(0, 180), "single": _ratio(0, 180)}},
        "single_faults": {"by_type": by_type},
        "held_out": {"detected": {"cross": _ratio(30, 30), "single": _ratio(0, 30)}},
    }


def _write(tmp_path, results):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(results), encoding="utf-8")
    return str(path)


def test_passing_results_exit_zero(tmp_path, passing_results, capsys):
    assert gate.main([_write(tmp_path, passing_results)]) == 0
    assert "PASS" in capsys.readouterr().out


def test_false_block_fails(tmp_path, passing_results):
    res = copy.deepcopy(passing_results)
    res["false_block"]["clean_benign"]["cross"] = _ratio(1, 180)
    assert gate.main([_write(tmp_path, res)]) == 1


def test_single_fault_below_full_detection_fails(tmp_path, passing_results):
    res = copy.deepcopy(passing_results)
    name = sorted(FAULTS)[0]
    res["single_faults"]["by_type"][name]["cross_detected"] = _ratio(19, 20)
    assert gate.main([_write(tmp_path, res)]) == 1


def test_missing_catalogued_fault_type_fails(tmp_path, passing_results):
    res = copy.deepcopy(passing_results)
    del res["single_faults"]["by_type"][sorted(FAULTS)[-1]]
    assert gate.main([_write(tmp_path, res)]) == 1


def test_held_out_below_full_detection_fails(tmp_path, passing_results):
    res = copy.deepcopy(passing_results)
    res["held_out"]["detected"]["cross"] = _ratio(29, 30)
    assert gate.main([_write(tmp_path, res)]) == 1


def test_missing_file_exits_two(tmp_path):
    assert gate.main([str(tmp_path / "nope.json")]) == 2


def test_gate_ignores_single_mode_and_warnings(tmp_path, passing_results):
    res = copy.deepcopy(passing_results)
    res["held_out"]["detected"]["single"] = _ratio(0, 30)
    res["warnings"] = {"clean_benign_warned": _ratio(30, 180)}
    assert gate.main([_write(tmp_path, res)]) == 0
