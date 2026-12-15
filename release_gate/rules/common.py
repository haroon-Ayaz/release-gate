"""Helpers shared by rule modules. Kept apart from engine.py to avoid import cycles."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence

from release_gate.models import BomRow, DrawingPart, DrillHit, Finding, Hole, JobPackage, Program

RULE_NAMES: dict[str, str] = {
    "R01": "drawing_bom_dimensions",
    "R02": "part_set_agreement",
    "R03": "bom_duplicates_quantity",
    "R04": "bom_material_exists",
    "R05": "bom_thickness_matches_material",
    "R06": "part_fits_sheet",
    "R07": "grain_agreement",
    "R08": "toolpath_within_outline",
    "R09": "drill_positions_match",
    "R10": "drill_depth",
    "R11": "tool_matches_hole",
    "R12": "machine_limits",
    "R13": "feed_limits",
    "R14": "revision_agreement",
    "R15": "edging_agreement",
}

# Canonical edge order used when reporting edging differences.
EDGE_ORDER = ("L1", "L2", "W1", "W2")


def finding(
    pkg: JobPackage,
    rule_id: str,
    part_id: Optional[str],
    message: str,
    expected: object = None,
    actual: object = None,
    files: Sequence[str] = (),
    severity: str = "block",
    feature: Optional[str] = None,
) -> Finding:
    return Finding(
        job_id=pkg.job_id,
        part_id=part_id,
        rule_id=rule_id,
        rule_name=RULE_NAMES[rule_id],
        severity=severity,  # type: ignore[arg-type]
        message=message,
        expected=None if expected is None else str(expected),
        actual=None if actual is None else str(actual),
        files=list(files),
        feature=feature,
    )


def hole_feature(x: float, y: float) -> str:
    """Feature locator for a hole, e.g. 'hole@(96.0,37.0)'. Position is 1 decimal place."""
    return f"hole@({x:.1f},{y:.1f})"


def parse_edging(edging: str) -> dict[str, str]:
    """'L1:ABS1; W2:PVC05' -> {'L1': 'ABS1', 'W2': 'PVC05'}. Order-insensitive; empty -> {}.

    Tokens without a ':' are kept with an empty edge name so that nothing is silently dropped.
    """
    out: dict[str, str] = {}
    for token in edging.split(";"):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            edge, code = token.split(":", 1)
        else:
            edge, code = "", token
        out[edge.strip().upper()] = code.strip()
    return out


def bom_index(pkg: JobPackage) -> dict[str, BomRow]:
    """First BOM row per part_id wins; duplicates are reported by R03."""
    index: dict[str, BomRow] = {}
    for row in pkg.bom:
        index.setdefault(row.part_id, row)
    return index


def fmt_num(value: float) -> str:
    return f"{value:g}"


def fmt_xy(x: float, y: float) -> str:
    return f"({x:.3f}, {y:.3f})"


def parse_edge_codes(edging: str) -> list[str]:
    """'L1:ABS1;L2:ABS2' -> ['ABS1', 'ABS2']. Empty string -> []."""
    codes: list[str] = []
    for token in edging.split(";"):
        token = token.strip()
        if not token:
            continue
        code = token.split(":", 1)[1] if ":" in token else token
        code = code.strip()
        if code:
            codes.append(code)
    return codes


def drill_hits(program: Program) -> list[tuple[int, DrillHit]]:
    """All drill hits in a program as (block index, hit). Tool kind is checked by R11."""
    out: list[tuple[int, DrillHit]] = []
    for idx, block in enumerate(program.blocks):
        for hit in block.drills:
            out.append((idx, hit))
    return out


@dataclass
class DrillMatch:
    holes: list[Hole]
    hits: list[tuple[int, DrillHit]]
    pairs: list[tuple[int, int]]          # (index into holes, index into hits)
    unmatched_holes: list[int]
    unmatched_hits: list[int]


def drill_match(drawing: DrawingPart, program: Program, tol: float) -> DrillMatch:
    """Greedy nearest matching: closest pairs within tol are taken first, one-to-one."""
    holes = list(drawing.holes)
    hits = drill_hits(program)
    candidates: list[tuple[float, int, int]] = []
    for hi, hole in enumerate(holes):
        for ji, (_, hit) in enumerate(hits):
            dist = math.hypot(hole.x - hit.x, hole.y - hit.y)
            if dist <= tol:
                candidates.append((dist, hi, ji))
    candidates.sort()
    used_h: set[int] = set()
    used_j: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for _, hi, ji in candidates:
        if hi in used_h or ji in used_j:
            continue
        used_h.add(hi)
        used_j.add(ji)
        pairs.append((hi, ji))
    return DrillMatch(
        holes=holes,
        hits=hits,
        pairs=pairs,
        unmatched_holes=[i for i in range(len(holes)) if i not in used_h],
        unmatched_hits=[j for j in range(len(hits)) if j not in used_j],
    )


def nearest(point: tuple[float, float], candidates: Sequence[tuple[float, float]]) -> Optional[tuple[float, float]]:
    if not candidates:
        return None
    return min(candidates, key=lambda c: math.hypot(c[0] - point[0], c[1] - point[1]))
