"""Rules that read one file kind (bom or gcode) plus the library and machine."""
from __future__ import annotations

from release_gate.config import Config
from release_gate.models import Finding, JobPackage, Library
from release_gate.rules.common import bom_index, finding, fmt_num, fmt_xy, parse_edge_codes


def r04_bom_material_exists(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    if not pkg.bom:  # fail closed: an empty cutting list cannot pass
        return [finding(pkg, "R04", None, "no BOM rows found in job",
                        expected="at least one BOM row", actual="none", files=["bom"])]
    for row in pkg.bom:
        if row.material not in library.materials:
            out.append(finding(
                pkg, "R04", row.part_id,
                f"material '{row.material}' is not in the library",
                expected="library material code",
                actual=row.material,
                files=["bom", "library"],
            ))
        unknown = [c for c in parse_edge_codes(row.edging) if c not in library.edge_bands]
        if unknown:
            out.append(finding(
                pkg, "R04", row.part_id,
                f"unknown edge band(s): {', '.join(unknown)}",
                expected=", ".join(library.edge_bands),
                actual=", ".join(unknown),
                files=["bom", "library"],
            ))
    return out


def r05_bom_thickness_matches_material(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    for row in pkg.bom:
        mat = library.materials.get(row.material)
        if mat is None:
            continue  # unknown material is R04's finding
        if abs(row.thickness_mm - mat.thickness_mm) > cfg.dim_tol_mm:
            out.append(finding(
                pkg, "R05", row.part_id,
                f"BOM thickness {fmt_num(row.thickness_mm)} mm differs from {mat.code} "
                f"({fmt_num(mat.thickness_mm)} mm)",
                expected=f"{fmt_num(mat.thickness_mm)} mm",
                actual=f"{fmt_num(row.thickness_mm)} mm",
                files=["bom", "library"],
            ))
    return out


def r06_part_fits_sheet(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    for pid, row in bom_index(pkg).items():
        mat = library.materials.get(row.material)
        if mat is None:
            continue
        sl, sw = mat.sheet_length_mm, mat.sheet_width_mm
        length, width = row.length_mm, row.width_mm
        if mat.grained and row.grain == "L":
            fits = length <= sl and width <= sw
        elif mat.grained and row.grain == "W":
            fits = length <= sw and width <= sl
        else:
            # Non-grained material, or grain N: either orientation is acceptable.
            fits = (length <= sl and width <= sw) or (length <= sw and width <= sl)
        if not fits:
            out.append(finding(
                pkg, "R06", pid,
                f"part {fmt_num(length)} x {fmt_num(width)} mm (grain {row.grain}) does not fit a "
                f"{fmt_num(sl)} x {fmt_num(sw)} mm {mat.code} sheet",
                expected=f"fits {fmt_num(sl)} x {fmt_num(sw)} mm sheet",
                actual=f"{fmt_num(length)} x {fmt_num(width)} mm",
                files=["bom", "library"],
            ))
    return out


def r12_machine_limits(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    if not pkg.programs:  # fail closed: a job with no G-code cannot pass
        return [finding(pkg, "R12", None, "no G-code programs found in job",
                        expected="at least one G-code program", actual="none", files=["gcode"])]
    m = library.machine
    tol = cfg.toolpath_tol_mm
    for pid, prog in pkg.programs.items():
        mat = library.materials.get(prog.material) if prog.material else None
        xy_bad: list[tuple[float, float]] = []
        z_bad: list[float] = []
        router_depths: list[float] = []
        for block in prog.blocks:
            tool = library.tools.get(block.tool_no)
            is_router = tool is not None and tool.kind == "router"
            r = tool.diameter_mm / 2.0 if is_router else 0.0
            for mv in block.moves:
                if (mv.x < -r - tol or mv.x > m.bed_x_mm
                        or mv.y < -r - tol or mv.y > m.bed_y_mm):
                    xy_bad.append((mv.x, mv.y))
                if mv.z < -m.max_z_depth_mm:
                    z_bad.append(-mv.z)
                if is_router and mv.z < 0:
                    router_depths.append(-mv.z)
            for hit in block.drills:
                if (hit.x < -tol or hit.x > m.bed_x_mm or hit.y < -tol or hit.y > m.bed_y_mm):
                    xy_bad.append((hit.x, hit.y))
                if hit.depth_mm > m.max_z_depth_mm:
                    z_bad.append(hit.depth_mm)

        if xy_bad:
            fx, fy = xy_bad[0]
            out.append(finding(
                pkg, "R12", pid,
                f"{len(xy_bad)} XY position(s) outside the {fmt_num(m.bed_x_mm)} x {fmt_num(m.bed_y_mm)} mm bed; "
                f"first at {fmt_xy(fx, fy)}",
                expected=f"x in [-r-{fmt_num(tol)}, {fmt_num(m.bed_x_mm)}], y in [-r-{fmt_num(tol)}, {fmt_num(m.bed_y_mm)}]",
                actual=fmt_xy(fx, fy),
                files=["gcode", "library"],
            ))
        if z_bad:
            out.append(finding(
                pkg, "R12", pid,
                f"cut depth {fmt_num(max(z_bad))} mm exceeds machine max {fmt_num(m.max_z_depth_mm)} mm",
                expected=f"<= {fmt_num(m.max_z_depth_mm)} mm",
                actual=f"{fmt_num(max(z_bad))} mm",
                files=["gcode", "library"],
            ))
        if router_depths:
            if mat is None:
                out.append(finding(
                    pkg, "R12", pid,
                    f"program material {prog.material!r} is not in the library; router depth cannot be checked",
                    expected="known material code in MATERIAL header",
                    actual=str(prog.material),
                    files=["gcode", "library"],
                ))
            else:
                limit = mat.thickness_mm + cfg.spoilboard_allowance_mm
                deepest = max(router_depths)
                if deepest > limit:
                    out.append(finding(
                        pkg, "R12", pid,
                        f"router depth {fmt_num(deepest)} mm exceeds {mat.code} thickness "
                        f"{fmt_num(mat.thickness_mm)} mm plus spoilboard {fmt_num(cfg.spoilboard_allowance_mm)} mm",
                        expected=f"<= {fmt_num(limit)} mm",
                        actual=f"{fmt_num(deepest)} mm",
                        files=["gcode", "library"],
                    ))
    return out


def r13_feed_limits(pkg: JobPackage, library: Library, cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    for pid, prog in pkg.programs.items():
        for block in prog.blocks:
            tool = library.tools.get(block.tool_no)
            if tool is None:
                continue  # missing tool is R11's finding
            # G0 rapids ignore F on real controllers, so only cutting moves are checked.
            feeds = [mv.feed for mv in block.moves if mv.code != "G0" and mv.feed is not None]
            feeds += [h.feed for h in block.drills if h.feed is not None]
            over = [f for f in feeds if f > tool.max_feed_mm_min]
            if over:
                out.append(finding(
                    pkg, "R13", pid,
                    f"feed {fmt_num(max(over))} mm/min on T{block.tool_no} exceeds tool max "
                    f"{fmt_num(tool.max_feed_mm_min)} mm/min",
                    expected=f"<= {fmt_num(tool.max_feed_mm_min)} mm/min",
                    actual=f"{fmt_num(max(over))} mm/min",
                    files=["gcode", "library"],
                ))
    return out
