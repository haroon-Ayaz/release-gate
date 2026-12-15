"""Fault and benign-variation injectors (SPEC.md, fault catalogue).

Every injector mutates the JobPackage in place and returns ground truth. Choices are
made with the supplied rng only, so a fixed seed gives the same job.
"""
from __future__ import annotations

import copy
import itertools
import random
from collections import Counter
from typing import Callable

from release_gate.adapters.edging import EDGE_NAMES, format_edging, parse_edging
from release_gate.models import InjectedFault, JobPackage, Library

DIM_TOL_MM = 0.5  # default dim_tol from SPEC config; used to pick faults that must fire
MM_PER_INCH = 25.4

FaultFn = Callable[[JobPackage, random.Random, Library], InjectedFault]
BenignFn = Callable[[JobPackage, random.Random], str]


# ---------------------------------------------------------------- helpers


def _first_bom_row(pkg: JobPackage, part_id: str):
    for row in pkg.bom:
        if row.part_id == part_id:
            return row
    return None


def _thickness(pkg: JobPackage, library: Library, part_id: str) -> float | None:
    prog = pkg.programs.get(part_id)
    if prog and prog.material and prog.material in library.materials:
        return library.materials[prog.material].thickness_mm
    row = _first_bom_row(pkg, part_id)
    return row.thickness_mm if row else None


def _tool_is(library: Library, tool_no: int, kind: str):
    tool = library.tools.get(tool_no)
    return tool if tool is not None and tool.kind == kind else None


def _pick(rng: random.Random, items: list):
    if not items:
        raise ValueError("no suitable target for this fault in the job")
    return items[rng.randrange(len(items))]


def _hole_feature(pkg: JobPackage, pid: str, x: float, y: float) -> str:
    """Feature locator 'hole@(x,y)' using the DRAWING hole nearest to (x, y), 1 decimal."""
    holes = pkg.drawings[pid].holes if pid in pkg.drawings else []
    if holes:
        h = min(holes, key=lambda h: (h.x - x) ** 2 + (h.y - y) ** 2)
        x, y = h.x, h.y
    return f"hole@({x:.1f},{y:.1f})"


# ---------------------------------------------------------------- faults


def _transposed_digit(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    rows = list(pkg.bom)
    rng.shuffle(rows)
    for row in rows:
        ref = pkg.drawings[row.part_id].length_mm if row.part_id in pkg.drawings else row.length_mm
        s = f"{row.length_mm:.1f}"
        digit_idx = {i for i, c in enumerate(s) if c.isdigit()}
        pairs = [
            (i, i + 1)
            for i in sorted(digit_idx)
            if (i + 1) in digit_idx and s[i] != s[i + 1]
        ]
        rng.shuffle(pairs)
        for i, j in pairs:
            chars = list(s)
            chars[i], chars[j] = chars[j], chars[i]
            if chars[0] == "0":  # a leading zero would drop a digit, not transpose one
                continue
            new_val = float("".join(chars))
            if abs(new_val - ref) > DIM_TOL_MM + 0.1:
                old = row.length_mm
                row.length_mm = new_val
                return InjectedFault(
                    fault_type="transposed_digit",
                    part_id=row.part_id,
                    expected_rules=["R01"],
                    feature="dim:length",
                    detail=f"BOM length_mm {old:.1f} -> {new_val:.1f} (digits swapped; drawing {ref:.1f})",
                )
    raise ValueError("no BOM length with two adjacent different digits that changes the value enough")


def _wrong_thickness(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    rows = [r for r in pkg.bom if r.material in library.materials]
    row = _pick(rng, rows)
    old_t = row.thickness_mm
    new_t = round(old_t + rng.choice([-2.0, 2.0]), 1)
    if new_t <= 0:
        new_t = round(old_t + 2.0, 1)
    row.thickness_mm = new_t
    return InjectedFault(
        fault_type="wrong_thickness",
        part_id=row.part_id,
        expected_rules=["R05"],
        detail=f"BOM thickness_mm {old_t:.1f} -> {new_t:.1f} (library {row.material} {library.materials[row.material].thickness_mm:.1f})",
    )


def _missing_part(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    kind = rng.choice(["bom", "drawings", "programs"])
    if kind == "bom":
        candidates = sorted({r.part_id for r in pkg.bom})
    elif kind == "drawings":
        candidates = sorted(pkg.drawings)
    else:
        candidates = sorted(pkg.programs)
    pid = _pick(rng, candidates)
    if kind == "bom":
        pkg.bom = [r for r in pkg.bom if r.part_id != pid]
    elif kind == "drawings":
        del pkg.drawings[pid]
    else:
        del pkg.programs[pid]
    return InjectedFault(
        fault_type="missing_part",
        part_id=pid,
        expected_rules=["R02"],
        detail=f"removed {pid} from {kind}",
    )


def _duplicated_part(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    row = _pick(rng, pkg.bom)
    pkg.bom.insert(rng.randrange(len(pkg.bom) + 1), row.model_copy())
    return InjectedFault(
        fault_type="duplicated_part",
        part_id=row.part_id,
        expected_rules=["R03"],
        detail=f"BOM row for {row.part_id} duplicated (now {sum(r.part_id == row.part_id for r in pkg.bom)} rows)",
    )


def _stale_revision(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    """Make one file of one part carry an older revision than the other two views.

    If the part is at revision "A" there is no previous letter, so the chosen file stays
    at "A" and the other two views move up to "B"; the chosen file is then the stale one.
    """
    views: list[tuple[str, str]] = []  # (part_id, file kind) for every file that exists
    for pid in sorted(pkg.drawings):
        views.append((pid, "dxf"))
        if any(r.part_id == pid for r in pkg.bom):
            views.append((pid, "bom"))
        if pid in pkg.programs:
            views.append((pid, "gcode"))
    pid, kind = _pick(rng, views)

    def get_rev(p: str, k: str) -> str:
        if k == "dxf":
            return pkg.drawings[p].revision
        if k == "bom":
            return next(r.revision for r in pkg.bom if r.part_id == p)
        return pkg.programs[p].revision

    def set_rev(p: str, k: str, value: str) -> None:
        if k == "dxf":
            pkg.drawings[p].revision = value
        elif k == "bom":
            for r in pkg.bom:
                if r.part_id == p:
                    r.revision = value
        else:
            pkg.programs[p].revision = value

    old = get_rev(pid, kind)
    if old > "A" and len(old) == 1:
        new = chr(ord(old) - 1)
        set_rev(pid, kind, new)
        detail = f"{kind} revision {old} -> {new} for {pid} (stale file: {kind})"
    else:
        others = [k for k in ("dxf", "bom", "gcode") if k != kind and (pid, k) in views]
        for k in others:
            set_rev(pid, k, "B")
        new = "B"
        detail = (
            f"{kind} stays at revision {old} while {', '.join(others)} moved to B "
            f"for {pid} (stale file: {kind})"
        )
    return InjectedFault(
        fault_type="stale_revision",
        part_id=pid,
        expected_rules=["R14"],
        detail=detail,
    )


def _moved_hole(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    options = []
    for pid in sorted(pkg.programs):
        if pid not in pkg.drawings or not pkg.drawings[pid].holes:
            continue
        for bi, block in enumerate(pkg.programs[pid].blocks):
            for hi in range(len(block.drills)):
                options.append((pid, bi, hi))
    pid, bi, hi = _pick(rng, options)
    hit = pkg.programs[pid].blocks[bi].drills[hi]
    shift = round(rng.uniform(2.5, 4.0), 1) * rng.choice([-1, 1])
    old_x = hit.x
    feature = _hole_feature(pkg, pid, hit.x, hit.y)
    hit.x = round(hit.x + shift, 3)
    return InjectedFault(
        fault_type="moved_hole",
        part_id=pid,
        expected_rules=["R09"],
        feature=feature,
        detail=f"drill hit at ({old_x:.3f},{hit.y:.3f}) moved in X by {shift:+.1f} mm to {hit.x:.3f}",
    )


def _drill_through_blind(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    options = []
    for pid in sorted(pkg.programs):
        if _thickness(pkg, library, pid) is None:
            continue
        for bi, block in enumerate(pkg.programs[pid].blocks):
            for hi in range(len(block.drills)):
                options.append((pid, bi, hi))
    pid, bi, hi = _pick(rng, options)
    thickness = _thickness(pkg, library, pid)
    hit = pkg.programs[pid].blocks[bi].drills[hi]
    old = hit.depth_mm
    hit.depth_mm = round(thickness + 2.0, 3)
    return InjectedFault(
        fault_type="drill_through_blind",
        part_id=pid,
        expected_rules=["R10"],
        feature=_hole_feature(pkg, pid, hit.x, hit.y),
        detail=f"drill depth {old:.1f} -> {hit.depth_mm:.1f} mm on {thickness:.1f} mm board",
    )


def _wrong_tool(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    options = []
    for pid in sorted(pkg.programs):
        for block in pkg.programs[pid].blocks:
            if not block.drills:
                continue
            cur = _tool_is(library, block.tool_no, "drill")
            if cur is None:
                continue
            need_feed = max((d.feed or 0.0) for d in block.drills)
            alts = [
                t
                for t in library.tools.values()
                if t.kind == "drill"
                and t.tool_no != block.tool_no
                and abs(t.diameter_mm - cur.diameter_mm) > 1e-6
                and t.max_feed_mm_min >= need_feed
            ]
            if alts:
                options.append((pid, block, cur, sorted(alts, key=lambda t: t.tool_no)))
    pid, block, cur, alts = _pick(rng, options)
    new = _pick(rng, alts)
    old_no = block.tool_no
    block.tool_no = new.tool_no
    first = block.drills[0]
    return InjectedFault(
        fault_type="wrong_tool",
        part_id=pid,
        expected_rules=["R11"],
        feature=_hole_feature(pkg, pid, first.x, first.y),
        detail=f"drill block T{old_no} ({cur.diameter_mm:g} mm) -> T{new.tool_no} ({new.diameter_mm:g} mm)",
    )


def _toolpath_off_part(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    options = []
    for pid in sorted(pkg.programs):
        has_router = any(
            _tool_is(library, b.tool_no, "router") is not None and b.moves
            for b in pkg.programs[pid].blocks
        )
        if has_router:
            options.append(pid)
    pid = _pick(rng, options)
    shift = round(rng.uniform(5.0, 15.0), 1)
    n = 0
    for block in pkg.programs[pid].blocks:
        if _tool_is(library, block.tool_no, "router") is None:
            continue
        for mv in block.moves:
            mv.x = round(mv.x + shift, 3)
            n += 1
    return InjectedFault(
        fault_type="toolpath_off_part",
        part_id=pid,
        expected_rules=["R08"],
        detail=f"{n} router moves shifted +{shift:.1f} mm in X",
    )


def _rotated_grain(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    options = [
        r
        for r in pkg.bom
        if r.grain in ("L", "W")
        and r.part_id in pkg.drawings
        and pkg.drawings[r.part_id].grain_angle_deg is not None
    ]
    row = _pick(rng, options)
    old = row.grain
    row.grain = "W" if old == "L" else "L"
    return InjectedFault(
        fault_type="rotated_grain",
        part_id=row.part_id,
        expected_rules=["R07"],
        detail=f"BOM grain {old} -> {row.grain} (drawing GRAIN marker {pkg.drawings[row.part_id].grain_angle_deg:g} deg)",
    )


def _part_larger_than_sheet(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    options = []
    for pid in sorted(pkg.drawings):
        row = _first_bom_row(pkg, pid)
        if row is not None and row.material in library.materials and pkg.drawings[pid].length_mm > 0:
            options.append((pid, row))
    pid, row = _pick(rng, options)
    sheet = library.materials[row.material]
    old_len = pkg.drawings[pid].length_mm
    new_len = round(sheet.sheet_length_mm + 50.0, 1)
    delta = new_len - old_len

    def map_x(x: float) -> float:
        # 0 stays at the origin, the far edge moves by delta, interior points scale linearly
        frac = min(max(x / old_len, 0.0), 1.0)
        return x + delta * frac

    pkg.drawings[pid].length_mm = new_len
    for r in pkg.bom:
        if r.part_id == pid:
            r.length_mm = new_len
    for h in pkg.drawings[pid].holes:
        h.x = round(map_x(h.x), 3)
    prog = pkg.programs.get(pid)
    if prog is not None:
        for block in prog.blocks:
            for mv in block.moves:
                mv.x = round(map_x(mv.x), 3)
            for d in block.drills:
                d.x = round(map_x(d.x), 3)
    return InjectedFault(
        fault_type="part_larger_than_sheet",
        part_id=pid,
        expected_rules=["R06"],
        detail=f"length {old_len:.1f} -> {new_len:.1f} mm in drawing, BOM and G-code; sheet {row.material} is {sheet.sheet_length_mm:g} mm",
    )


def _wrong_edging(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    """Change one banded edge's code in the BOM to another library code, or drop it."""
    options = []
    for row in pkg.bom:
        for name in parse_edging(row.edging):
            options.append((row, name))
    options.sort(key=lambda o: (o[0].part_id, EDGE_NAMES.index(o[1])))
    row, name = _pick(rng, options)
    bands = parse_edging(row.edging)
    old = bands[name]
    others = [c for c in library.edge_bands if c != old]
    if others and rng.random() < 0.5:
        new = _pick(rng, others)
        bands[name] = new
        change = f"BOM edging {name} {old} -> {new}"
    else:
        del bands[name]
        change = f"BOM edging {name}:{old} removed"
    row.edging = format_edging(bands)
    return InjectedFault(
        fault_type="wrong_edging",
        part_id=row.part_id,
        expected_rules=["R15"],
        feature=f"edge:{name}",
        detail=f"{change} on {row.part_id}; drawing edging unchanged",
    )


def _unit_error(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    pid = _pick(rng, sorted(pkg.programs))
    pkg.programs[pid].units_declared = "inch"
    return InjectedFault(
        fault_type="unit_error",
        part_id=pid,
        expected_rules=["R08", "R12"],
        detail="units_declared set to inch while numbers stay in mm",
    )


FAULTS: dict[str, FaultFn] = {
    "transposed_digit": _transposed_digit,
    "wrong_thickness": _wrong_thickness,
    "missing_part": _missing_part,
    "duplicated_part": _duplicated_part,
    "stale_revision": _stale_revision,
    "moved_hole": _moved_hole,
    "drill_through_blind": _drill_through_blind,
    "wrong_tool": _wrong_tool,
    "toolpath_off_part": _toolpath_off_part,
    "rotated_grain": _rotated_grain,
    "part_larger_than_sheet": _part_larger_than_sheet,
    "unit_error": _unit_error,
    "wrong_edging": _wrong_edging,
}


# ---------------------------------------------------------------- benign variations


def _rounding_within_tolerance(pkg: JobPackage, rng: random.Random) -> str:
    for row in pkg.bom:
        row.length_mm = round(round(row.length_mm, 1) + rng.choice([-0.2, -0.1, 0.1, 0.2]), 1)
        row.width_mm = round(round(row.width_mm, 1) + rng.choice([-0.2, -0.1, 0.1, 0.2]), 1)
    moved = 0
    for prog in pkg.programs.values():
        for block in prog.blocks:
            for hit in block.drills:
                hit.x = round(hit.x + round(rng.uniform(-0.1, 0.1), 3), 3)
                hit.y = round(hit.y + round(rng.uniform(-0.1, 0.1), 3), 3)
                moved += 1
    return f"rounding_within_tolerance: BOM dims +-0.2 mm, {moved} drill XY +-0.1 mm"


def _reordered_bom_rows(pkg: JobPackage, rng: random.Random) -> str:
    rng.shuffle(pkg.bom)
    return f"reordered_bom_rows: {len(pkg.bom)} rows shuffled"


def _layer_aliases(pkg: JobPackage, rng: random.Random) -> str:
    return "layer_aliases"


BENIGN: dict[str, BenignFn] = {
    "rounding_within_tolerance": _rounding_within_tolerance,
    "reordered_bom_rows": _reordered_bom_rows,
    "layer_aliases": _layer_aliases,
}


# ---------------------------------------------------------------- held-out


def _twin_pairs(pkg: JobPackage) -> list[tuple[str, str]]:
    """All pairs of parts with the same material and outline size, sorted by part id."""
    groups: dict[tuple, list[str]] = {}
    for pid in sorted(pkg.drawings):
        row = _first_bom_row(pkg, pid)
        if row is None or pid not in pkg.programs:
            continue
        part = pkg.drawings[pid]
        key = (row.material, round(part.length_mm, 1), round(part.width_mm, 1))
        groups.setdefault(key, []).append(pid)
    pairs: list[tuple[str, str]] = []
    for key, members in sorted(groups.items()):
        pairs.extend(itertools.combinations(sorted(members), 2))
    return pairs


def _swap_toolpaths(pkg: JobPackage, a: str, b: str, fault_type: str, n_diff: int) -> InjectedFault:
    """Swap only the blocks (toolpaths) of programs a and b; headers and ids stay put."""
    prog_a, prog_b = pkg.programs[a], pkg.programs[b]
    blocks_a = copy.deepcopy(prog_a.blocks)
    prog_a.blocks = copy.deepcopy(prog_b.blocks)
    prog_b.blocks = blocks_a
    row = _first_bom_row(pkg, a)
    return InjectedFault(
        fault_type=fault_type,
        part_id=a,
        expected_rules=[],
        detail=(
            f"G-code of {a} and {b} swapped ({row.material} {pkg.drawings[a].length_mm:.1f}x"
            f"{pkg.drawings[a].width_mm:.1f} mm twins); programs differ: {n_diff} drill hits differ; "
            "toolpaths swapped; headers unchanged"
        ),
    )


def held_out_twin_swap(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    """Swap the toolpaths (blocks) of two twin parts (same material and outline size).

    Program a keeps part_id a and its header; it now carries b's toolpath, and vice versa.
    No rule is written for this; expected_rules is empty by design.
    """
    # Only twin pairs whose programs differ make a real swap; identical programs are a no-op.
    candidates: list[tuple[str, str, int]] = []
    for a, b in _twin_pairs(pkg):
        n = _drill_diff(pkg.programs[a], pkg.programs[b])
        if n > 0:
            candidates.append((a, b, n))
    if not candidates:
        raise ValueError("no twin pair (same material and outline size) with differing programs")
    a, b, n_diff = _pick(rng, candidates)
    return _swap_toolpaths(pkg, a, b, "twin_swap", n_diff)


def held_out_any_twin_swap(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    """Like held_out_twin_swap, but any twin pair qualifies, identical programs included.

    Category held_out_any in the manifest. fault_type is "twin_swap_any".
    """
    pairs = _twin_pairs(pkg)
    if not pairs:
        raise ValueError("no twin pair (same material and outline size)")
    a, b = _pick(rng, pairs)
    n_diff = _drill_diff(pkg.programs[a], pkg.programs[b])
    return _swap_toolpaths(pkg, a, b, "twin_swap_any", n_diff)


def _drill_signature(prog) -> Counter:
    """Multiset of (x, y, tool) drill hits, rounded to 0.1 mm."""
    return Counter(
        (round(d.x, 1), round(d.y, 1), block.tool_no)
        for block in prog.blocks
        for d in block.drills
    )


def _drill_diff(prog_a, prog_b) -> int:
    """Number of drill hits present in one program but not the other (symmetric)."""
    ca, cb = _drill_signature(prog_a), _drill_signature(prog_b)
    return sum((ca - cb).values()) + sum((cb - ca).values())


# ---------------------------------------------------------------- probes (measured, not gated)


def systemic_unit_error(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    """CAM/export bug: every view of one part divided by 25.4 consistently.

    Outline, hole positions and diameters, BOM length/width, all program XY and I/J
    values are scaled; feeds, depths and Z are left alone. No rule is expected to fire.
    """
    candidates = [
        pid for pid in sorted(pkg.drawings)
        if pid in pkg.programs and _first_bom_row(pkg, pid) is not None
    ]
    pid = _pick(rng, candidates)
    k = MM_PER_INCH
    part = pkg.drawings[pid]
    old_l, old_w = part.length_mm, part.width_mm
    part.length_mm = old_l / k
    part.width_mm = old_w / k
    for h in part.holes:
        h.x, h.y, h.diameter_mm = h.x / k, h.y / k, h.diameter_mm / k
    for row in pkg.bom:
        if row.part_id == pid:
            row.length_mm, row.width_mm = row.length_mm / k, row.width_mm / k

    prog = pkg.programs[pid]
    n_moves = n_hits = 0
    for block in prog.blocks:
        for mv in block.moves:
            mv.x, mv.y = round(mv.x / k, 3), round(mv.y / k, 3)
            if mv.i is not None:
                mv.i = round(mv.i / k, 3)
            if mv.j is not None:
                mv.j = round(mv.j / k, 3)
            n_moves += 1
        for hit in block.drills:
            hit.x, hit.y = round(hit.x / k, 3), round(hit.y / k, 3)
            n_hits += 1
    return InjectedFault(
        fault_type="systemic_unit_error",
        part_id=pid,
        expected_rules=[],
        detail=(
            f"all views of {pid} divided by {k}: outline {old_l:.1f}x{old_w:.1f} -> "
            f"{part.length_mm:.3f}x{part.width_mm:.3f} mm; {len(part.holes)} holes, "
            f"BOM size, {n_moves} moves and {n_hits} drill hits scaled; feeds and depths unchanged"
        ),
    )


PROBES: dict[str, FaultFn] = {
    "systemic_unit_error": systemic_unit_error,
}
