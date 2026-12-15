"""CI gate over eval/results.json: exits non-zero when a regression guard is violated.

Usage: python -m release_gate.eval.gate eval/results.json

The thresholds below guard against regressions in the checker's known behaviour. They are
not quality claims: they say nothing about how well the checker performs on real jobs.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from release_gate.faults.inject import FAULTS

# Guard constants. A failing gate means behaviour changed, not that the design is good or bad.
MAX_CLEAN_BENIGN_FALSE_BLOCKS = 0      # clean + benign jobs that may be flagged (cross mode)
MIN_SINGLE_FAULT_DETECTION = 1.0       # every catalogued single-fault type, cross mode
MIN_HELD_OUT_DETECTION = 1.0           # held-out differing twins, cross mode


def _check(results: dict) -> list[str]:
    failures: list[str] = []

    fb = results["false_block"]["clean_benign"]["cross"]
    if fb["den"] == 0:
        failures.append("no clean or benign jobs in results (cannot assert false-block rate)")
    elif fb["num"] > MAX_CLEAN_BENIGN_FALSE_BLOCKS:
        failures.append(f"clean+benign false blocks (cross): {fb['num']}/{fb['den']} "
                        f"> allowed {MAX_CLEAN_BENIGN_FALSE_BLOCKS}")

    by_type = results["single_faults"]["by_type"]
    for name in sorted(FAULTS):
        entry = by_type.get(name)
        if entry is None or entry["cross_detected"]["den"] == 0:
            failures.append(f"single-fault type {name!r} missing from results")
            continue
        det = entry["cross_detected"]
        if det["rate"] is None or det["rate"] < MIN_SINGLE_FAULT_DETECTION:
            failures.append(f"single-fault {name} detection (cross): {det['num']}/{det['den']} "
                            f"< required {MIN_SINGLE_FAULT_DETECTION * 100:.0f}%")

    ho = results["held_out"]["detected"]["cross"]
    if ho["den"] == 0:
        failures.append("no held-out (differing twins) jobs in results")
    elif ho["rate"] < MIN_HELD_OUT_DETECTION:
        failures.append(f"held-out differing-twin detection (cross): {ho['num']}/{ho['den']} "
                        f"< required {MIN_HELD_OUT_DETECTION * 100:.0f}%")
    return failures


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(argv) if argv is not None else sys.argv[1:]
    path = Path(args[0]) if args else Path("eval/results.json")
    if not path.is_file():
        print(f"gate: results file not found: {path}", file=sys.stderr)
        return 2
    results = json.loads(path.read_text(encoding="utf-8"))
    failures = _check(results)
    if failures:
        print("gate: FAIL")
        for line in failures:
            print(f"  - {line}")
        return 1
    print(f"gate: PASS ({path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
