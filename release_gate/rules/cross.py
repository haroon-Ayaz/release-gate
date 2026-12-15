"""Rules that compare two or more file kinds (dxf, bom, gcode)."""
from __future__ import annotations

import math
from collections import Counter

from release_gate.config import Config
from release_gate.models import Finding, JobPackage, Library
from release_gate.rules.common import (
    EDGE_ORDER,
    bom_index,
    drill_match,
    finding,
    fmt_num,
    fmt_xy,
    hole_feature,
    nearest,
    parse_edging,
)


def r01_drawing_bom_dimensions(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    bom = bom_index(pkg)
    for pid, drw in pkg.drawings.items():
        row = bom.get(pid)
        if row is None:
            continue
        for dim, drawn, listed in (("length", drw.length_mm, row.length_mm),
                                   ("width", drw.width_mm, row.width_mm)):
            dev = abs(drawn - listed)
            if dev <= cfg.dim_tol_mm * cfg.warn_fraction:
                continue
            severity = "block" if dev > cfg.dim_tol_mm else "warn"
            suffix = (" (within tolerance but above warning threshold)" if severity == "warn"
                      else f" (tolerance {fmt_num(cfg.dim_tol_mm)} mm)")
            out.append(finding(
                pkg, "R01", pid,
                f"outline {dim} {fmt_num(drawn)} mm in drawing vs {fmt_num(listed)} mm in BOM"
                f" (deviation {dev:.2f} mm){suffix}",
                expected=f"{fmt_num(listed)} mm",
                actual=f"{fmt_num(drawn)} mm",
                files=["dxf", "bom"],
                severity=severity,
                feature=f"dim:{dim}",
            ))
    return out


def r02_part_set_agreement(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    # Fail closed: a file kind that is entirely absent is a job-level block.
    empty_kinds = [
        ("dxf", bool(pkg.drawings), "no DXF drawings found in job"),
        ("bom", bool(pkg.bom), "no BOM rows found in job"),
        ("gcode", bool(pkg.programs), "no G-code programs found in job"),
    ]
    for kind, present, message in empty_kinds:
        if not present:
            out.append(finding(pkg, "R02", None, message,
                               expected=f"at least one {kind} file", actual="none", files=[kind]))
    views = {
        "dxf": set(pkg.drawings),
        "bom": {row.part_id for row in pkg.bom},
        "gcode": set(pkg.programs),
    }
    order = ("dxf", "bom", "gcode")
    for pid in sorted(set().union(*views.values())):
        present = [v for v in order if pid in views[v]]
        missing = [v for v in order if pid not in views[v]]
        if missing:
            out.append(finding(
                pkg, "R02", pid,
                f"{pid} missing from {', '.join(missing)}",
                expected=", ".join(order),
                actual=", ".join(present),
                files=list(order),
            ))
    return out


def r03_bom_duplicates_quantity(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    counts = Counter(row.part_id for row in pkg.bom)
    for pid in sorted(counts):
        if counts[pid] > 1:
            out.append(finding(
                pkg, "R03", pid,
                f"{pid} appears in the BOM {counts[pid]} times",
                expected="1 BOM row",
                actual=f"{counts[pid]} BOM rows",
                files=["bom"],
            ))
    bom = bom_index(pkg)
    for pid, drw in pkg.drawings.items():
        row = bom.get(pid)
        if row is not None and drw.quantity != row.quantity:
            out.append(finding(
                pkg, "R03", pid,
                f"BOM quantity {row.quantity} differs from drawing QUANTITY {drw.quantity}",
                expected=drw.quantity,
                actual=row.quantity,
                files=["dxf", "bom"],
            ))
    return out


def grain_from_angle(angle: float | None, tol_deg: float) -> str:
    """None -> 'N'; ~0 or ~180 -> 'L'; ~90 -> 'W'; anything else -> '?'."""
    if angle is None:
        return "N"
    a = angle % 180.0
    if min(a, 180.0 - a) <= tol_deg:
        return "L"
    if abs(a - 90.0) <= tol_deg:
        return "W"
    return "?"


def r07_grain_agreement(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    bom = bom_index(pkg)
    for pid, drw in pkg.drawings.items():
        row = bom.get(pid)
        if row is None:
            continue
        drawn = grain_from_angle(drw.grain_angle_deg, cfg.angle_tol_deg)
        if drawn != row.grain:
            out.append(finding(
                pkg, "R07", pid,
                f"BOM grain {row.grain} disagrees with drawing GRAIN marker "
                f"({'none' if drw.grain_angle_deg is None else fmt_num(drw.grain_angle_deg) + ' deg'} -> {drawn})",
                expected=drawn,
                actual=row.grain,
                files=["dxf", "bom"],
            ))
    return out


def r08_toolpath_within_outline(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    tol = cfg.toolpath_tol_mm
    for pid, prog in pkg.programs.items():
        drw = pkg.drawings.get(pid)
        if drw is None:
            continue
        length, width = drw.length_mm, drw.width_mm
        router_points = 0
        for block in prog.blocks:
            tool = library.tools.get(block.tool_no)
            if tool is None or tool.kind != "router":
                continue
            # Rapids above the work (Z > 0) are not cuts.
            pts = [(m.x, m.y) for m in block.moves if not (m.code == "G0" and m.z > 0)]
            if not pts:
                continue
            router_points += len(pts)
            r = tool.diameter_mm / 2.0
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            problems: list[str] = []
            if (min(xs) < -r - tol or max(xs) > length + r + tol
                    or min(ys) < -r - tol or max(ys) > width + r + tol):
                problems.append("path leaves outline + router radius + tolerance")
            if max(xs) < length + r - tol or max(ys) < width + r - tol:
                problems.append("path does not reach the far edges (part cut undersize)")
            if min(xs) > -r + tol or min(ys) > -r + tol:
                problems.append("path does not reach the near edges (part shifted or undersize)")
            if problems:
                out.append(finding(
                    pkg, "R08", pid,
                    f"router T{block.tool_no} ({fmt_num(tool.diameter_mm)} mm): " + "; ".join(problems),
                    expected=(f"x in [{-r:.3f}, {length + r:.3f}], y in [{-r:.3f}, {width + r:.3f}] "
                              f"(tol {fmt_num(tol)} mm)"),
                    actual=(f"x in [{min(xs):.3f}, {max(xs):.3f}], y in [{min(ys):.3f}, {max(ys):.3f}]"),
                    files=["gcode", "dxf"],
                ))
        if router_points == 0:
            out.append(finding(
                pkg, "R08", pid,
                f"{pid} has no router cutting path",
                expected="router profile path",
                actual="none",
                files=["gcode", "dxf"],
            ))
    return out


def r09_drill_positions_match(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    tol = cfg.hole_pos_tol_mm
    for pid, prog in pkg.programs.items():
        drw = pkg.drawings.get(pid)
        if drw is None:
            continue
        m = drill_match(drw, prog, tol)
        hit_xy = [(h.x, h.y) for _, h in m.hits]
        for hi in m.unmatched_holes:
            hole = m.holes[hi]
            near = nearest((hole.x, hole.y), [hit_xy[j] for j in m.unmatched_hits])
            out.append(finding(
                pkg, "R09", pid,
                f"drawing hole at {fmt_xy(hole.x, hole.y)} has no drill hit within {fmt_num(tol)} mm",
                expected=fmt_xy(hole.x, hole.y),
                actual=fmt_xy(*near) if near else "none",
                files=["dxf", "gcode"],
                feature=hole_feature(hole.x, hole.y),
            ))
        for ji in m.unmatched_hits:
            _, hit = m.hits[ji]
            near = nearest((hit.x, hit.y), [(m.holes[i].x, m.holes[i].y) for i in m.unmatched_holes])
            out.append(finding(
                pkg, "R09", pid,
                f"drill hit at {fmt_xy(hit.x, hit.y)} matches no drawing hole within {fmt_num(tol)} mm",
                expected=fmt_xy(*near) if near else "none",
                actual=fmt_xy(hit.x, hit.y),
                files=["dxf", "gcode"],
                feature=hole_feature(hit.x, hit.y),
            ))
        # Matched pairs are within tol by construction; a deviation above the warning threshold is a warning.
        for hi, ji in m.pairs:
            hole = m.holes[hi]
            _, hit = m.hits[ji]
            dev = math.hypot(hole.x - hit.x, hole.y - hit.y)
            if dev <= tol * cfg.warn_fraction:
                continue
            out.append(finding(
                pkg, "R09", pid,
                f"drill hit at {fmt_xy(hit.x, hit.y)} is {dev:.2f} mm from drawing hole at "
                f"{fmt_xy(hole.x, hole.y)} (within tolerance but above warning threshold, tolerance "
                f"{fmt_num(tol)} mm)",
                expected=fmt_xy(hole.x, hole.y),
                actual=fmt_xy(hit.x, hit.y),
                files=["dxf", "gcode"],
                severity="warn",
                feature=hole_feature(hole.x, hole.y),
            ))
    return out


def r10_drill_depth(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    bom = bom_index(pkg)
    for pid, prog in pkg.programs.items():
        drw = pkg.drawings.get(pid)
        if drw is None:
            continue
        m = drill_match(drw, prog, cfg.hole_pos_tol_mm)
        row = bom.get(pid)
        thickness = row.thickness_mm if row is not None else None
        hole_for_hit: dict[int, int] = {ji: hi for hi, ji in m.pairs}

        for hi, ji in m.pairs:
            hole = m.holes[hi]
            _, hit = m.hits[ji]
            if abs(hit.depth_mm - hole.depth_mm) > cfg.depth_tol_mm:
                out.append(finding(
                    pkg, "R10", pid,
                    f"drill depth {fmt_num(hit.depth_mm)} mm at {fmt_xy(hit.x, hit.y)} differs from drawn "
                    f"{fmt_num(hole.depth_mm)} mm (tolerance {fmt_num(cfg.depth_tol_mm)} mm)",
                    expected=f"{fmt_num(hole.depth_mm)} mm",
                    actual=f"{fmt_num(hit.depth_mm)} mm",
                    files=["dxf", "gcode"],
                    feature=hole_feature(hole.x, hole.y),
                ))

        for ji, (_, hit) in enumerate(m.hits):
            if thickness is not None:
                limit, basis = thickness, "board thickness"
            elif ji in hole_for_hit:
                # No BOM row: fall back to the depth implied by the drawing.
                limit, basis = m.holes[hole_for_hit[ji]].depth_mm, "drawn depth"
            else:
                continue
            if hit.depth_mm > limit:
                # Feature is the drawing hole when this hit is matched, else the hit itself.
                feat_xy = (m.holes[hole_for_hit[ji]].x, m.holes[hole_for_hit[ji]].y) \
                    if ji in hole_for_hit else (hit.x, hit.y)
                out.append(finding(
                    pkg, "R10", pid,
                    f"breakthrough: drill at {fmt_xy(hit.x, hit.y)} goes {fmt_num(hit.depth_mm)} mm deep, "
                    f"past {basis} of {fmt_num(limit)} mm",
                    expected=f"<= {fmt_num(limit)} mm",
                    actual=f"{fmt_num(hit.depth_mm)} mm",
                    files=["gcode", "dxf", "bom"] if thickness is not None else ["gcode", "dxf"],
                    feature=hole_feature(*feat_xy),
                ))
    return out


def r11_tool_matches_hole(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    for pid, prog in pkg.programs.items():
        drw = pkg.drawings.get(pid)
        if drw is None:
            continue
        m = drill_match(drw, prog, cfg.hole_pos_tol_mm)
        for bi in sorted({bi for bi, _ in m.hits}):
            block = prog.blocks[bi]
            tool = library.tools.get(block.tool_no)
            # Locator for block-level findings: first drawing hole this block drills, else its first hit.
            block_holes = [m.holes[hi] for hi, ji in m.pairs if m.hits[ji][0] == bi]
            if block_holes:
                block_feature = hole_feature(block_holes[0].x, block_holes[0].y)
            else:
                first_hit = next(h for bj, h in m.hits if bj == bi)
                block_feature = hole_feature(first_hit.x, first_hit.y)
            if tool is None:
                out.append(finding(
                    pkg, "R11", pid,
                    f"drill tool T{block.tool_no} is not in the library",
                    expected="tool present in library",
                    actual=f"T{block.tool_no}",
                    files=["gcode", "library"],
                    feature=block_feature,
                ))
                continue
            if tool.kind != "drill":
                out.append(finding(
                    pkg, "R11", pid,
                    f"T{block.tool_no} is a {tool.kind} but is used to drill holes",
                    expected="drill",
                    actual=tool.kind,
                    files=["gcode", "library"],
                    feature=block_feature,
                ))
                continue
            wrong = [m.holes[hi].diameter_mm for hi, ji in m.pairs
                     if m.hits[ji][0] == bi
                     and abs(m.holes[hi].diameter_mm - tool.diameter_mm) > cfg.diameter_tol_mm]
            if wrong:
                drawn = ", ".join(fmt_num(d) for d in sorted(set(wrong)))
                # One finding per wrong hole so each carries its own drawing-hole locator.
                for hi, ji in m.pairs:
                    if m.hits[ji][0] != bi:
                        continue
                    hole = m.holes[hi]
                    if abs(hole.diameter_mm - tool.diameter_mm) <= cfg.diameter_tol_mm:
                        continue
                    out.append(finding(
                        pkg, "R11", pid,
                        f"T{block.tool_no} drill {fmt_num(tool.diameter_mm)} mm drills hole at "
                        f"{fmt_xy(hole.x, hole.y)} drawn {fmt_num(hole.diameter_mm)} mm",
                        expected=f"{fmt_num(hole.diameter_mm)} mm",
                        actual=f"{fmt_num(tool.diameter_mm)} mm",
                        files=["gcode", "dxf", "library"],
                        feature=hole_feature(hole.x, hole.y),
                    ))
    return out


def r15_edging_agreement(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    bom = bom_index(pkg)
    for pid in sorted(set(pkg.drawings) & set(bom)):
        drawn = parse_edging(pkg.drawings[pid].edging)
        listed = parse_edging(bom[pid].edging)
        edges = sorted(set(drawn) | set(listed),
                       key=lambda e: (EDGE_ORDER.index(e) if e in EDGE_ORDER else len(EDGE_ORDER), e))
        for edge in edges:
            d_code = drawn.get(edge, "")
            b_code = listed.get(edge, "")
            if d_code == b_code:
                continue
            shown_d = d_code or "none"
            shown_b = b_code or "none"
            out.append(finding(
                pkg, "R15", pid,
                f"edge {edge} banding differs: drawing {shown_d} vs BOM {shown_b}",
                expected=shown_b,
                actual=shown_d,
                files=["dxf", "bom"],
                feature=f"edge:{edge}",
            ))
    return out


def r14_revision_agreement(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    bom = bom_index(pkg)
    for pid in sorted(set(pkg.drawings) | set(bom) | set(pkg.programs)):
        revs: dict[str, str] = {}
        if pid in pkg.drawings:
            revs["dxf"] = pkg.drawings[pid].revision
        if pid in bom:
            revs["bom"] = bom[pid].revision
        if pid in pkg.programs:
            revs["gcode"] = pkg.programs[pid].revision
        if len(set(revs.values())) > 1:
            listed = ", ".join(f"{k} {revs[k]}" for k in ("dxf", "bom", "gcode") if k in revs)
            expected = revs.get("dxf", next(iter(revs.values())))
            out.append(finding(
                pkg, "R14", pid,
                f"revision differs between files: {listed}",
                expected=expected,
                actual=listed,
                files=["dxf", "bom", "gcode"],
            ))
    return out
