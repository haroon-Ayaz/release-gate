"""Serialise a JobPackage to a job folder: bom.csv, drawings/*.dxf, gcode/*.nc.

The writers faithfully serialise whatever the package holds, including faulty data
(e.g. inch-declared programs are written with G20 and coordinates as stored).
"""
from __future__ import annotations

import csv
import math
from pathlib import Path

import ezdxf

from release_gate.adapters.edging import (
    EDGE_ALIAS_PREFIX,
    EDGE_LAYER_PREFIX,
    edge_segment,
    parse_edging,
)
from release_gate.models import DrawingPart, JobPackage, Program

BOM_HEADER = [
    "part_id", "description", "material", "length_mm", "width_mm", "thickness_mm",
    "quantity", "edging", "grain", "revision",
]
SAFE_Z = 20.0          # matches library machine.safe_z_mm
SPINDLE_RPM = 18000    # router spindle speed used in the header of every router block
DRILL_RETRACT = 5.0    # G81 R plane
LAYER_STYLES = ("default", "alias")


def _num(v: float) -> str:
    """Layer-name number: 12.0 -> '12', 12.5 -> '12.5'."""
    if float(v).is_integer():
        return str(int(v))
    return f"{v:g}"


def hole_layer(diameter_mm: float, depth_mm: float, prefix: str = "DRILL_") -> str:
    """Layer name for a hole, e.g. DRILL_D5_Z12 (or BORE_D5_Z12 with the BORE_ prefix)."""
    return f"{prefix}D{_num(diameter_mm)}_Z{_num(depth_mm)}"


def _n1(v: float) -> str:
    """BOM number with up to one decimal place."""
    if float(v).is_integer():
        return str(int(v))
    return f"{v:.1f}"


def _c(v: float) -> str:
    """G-code coordinate: 3 decimal places, never negative zero."""
    s = f"{v:.3f}"
    return "0.000" if s == "-0.000" else s


def _feed(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:.3f}"


# ---------------------------------------------------------------- bom.csv


def _write_bom(pkg: JobPackage, path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(BOM_HEADER)
        for row in pkg.bom:
            writer.writerow([
                row.part_id, row.description, row.material,
                _n1(row.length_mm), _n1(row.width_mm), _n1(row.thickness_mm),
                row.quantity, row.edging, row.grain, row.revision,
            ])


# ---------------------------------------------------------------- DXF


def _ensure_layer(doc: ezdxf.document.Drawing, name: str) -> None:
    if not doc.layers.has_entry(name):
        doc.layers.add(name)


def _write_dxf(job_id: str, dp: DrawingPart, path: Path, layer_style: str) -> None:
    alias = layer_style == "alias"
    outline_layer = "PROFILE" if alias else "OUTLINE"
    drill_prefix = "BORE_" if alias else "DRILL_"

    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    doc.header["$INSUNITS"] = 4
    cv = doc.header.custom_vars
    cv.append("PART_ID", dp.part_id)
    cv.append("REVISION", dp.revision)
    cv.append("QUANTITY", str(dp.quantity))
    cv.append("JOB_ID", job_id)

    msp = doc.modelspace()
    L, W = dp.length_mm, dp.width_mm

    _ensure_layer(doc, outline_layer)
    msp.add_lwpolyline([(0.0, 0.0), (L, 0.0), (L, W), (0.0, W)], close=True,
                       dxfattribs={"layer": outline_layer})

    for hole in dp.holes:
        layer = hole_layer(hole.diameter_mm, hole.depth_mm, drill_prefix)
        _ensure_layer(doc, layer)
        msp.add_circle((hole.x, hole.y), radius=hole.diameter_mm / 2.0,
                       dxfattribs={"layer": layer})

    edge_prefix = EDGE_ALIAS_PREFIX if alias else EDGE_LAYER_PREFIX
    for name, code in parse_edging(dp.edging).items():
        layer = f"{edge_prefix}{code}"
        _ensure_layer(doc, layer)
        (x1, y1), (x2, y2) = edge_segment(name, L, W)
        msp.add_line((x1, y1), (x2, y2), dxfattribs={"layer": layer})

    if dp.grain_angle_deg is not None:
        _ensure_layer(doc, "GRAIN")
        angle = math.radians(dp.grain_angle_deg)
        half = min(L, W) / 4.0
        cx, cy = L / 2.0, W / 2.0
        dx, dy = math.cos(angle) * half, math.sin(angle) * half
        msp.add_line((cx - dx, cy - dy), (cx + dx, cy + dy), dxfattribs={"layer": "GRAIN"})

    doc.saveas(str(path))


# ---------------------------------------------------------------- G-code


def _move_line(mv, last_feed):
    """Render one Move; returns (line, updated modal feed)."""
    if mv.code == "G0":
        return f"G0 X{_c(mv.x)} Y{_c(mv.y)} Z{_c(mv.z)}", last_feed
    if mv.code == "G1":
        text = f"G1 X{_c(mv.x)} Y{_c(mv.y)} Z{_c(mv.z)}"
    else:  # G2 / G3
        text = (f"{mv.code} X{_c(mv.x)} Y{_c(mv.y)} Z{_c(mv.z)} "
                f"I{_c(mv.i or 0.0)} J{_c(mv.j or 0.0)}")
    if mv.feed is not None and mv.feed != last_feed:
        text += f" F{_feed(mv.feed)}"
        last_feed = mv.feed
    return text, last_feed


def render_gcode(prog: Program) -> str:
    """Render one Program as G-code text in the SPEC layout."""
    safe = _c(SAFE_Z)
    lines = [f"(JOB {prog.job_id})", f"(PART {prog.part_id})", f"(REV {prog.revision})"]
    if prog.material is not None:
        lines.append(f"(MATERIAL {prog.material})")
    lines.append("G20 G90" if prog.units_declared == "inch" else "G21 G90")

    last_feed = None
    for idx, block in enumerate(prog.blocks):
        is_drill = bool(block.drills)
        if not is_drill:
            # router block: retract, tool change, spindle on, retract again before moves
            if idx > 0:
                lines.append(f"G0 Z{safe}")
            lines.append(f"T{block.tool_no} M6")
            lines.append(f"S{SPINDLE_RPM} M3")
            lines.append(f"G0 Z{safe}")
        elif idx > 0:
            lines.append(f"G0 Z{safe}")
            lines.append(f"T{block.tool_no} M6")
        else:
            lines.append(f"T{block.tool_no} M6")

        for mv in block.moves:
            text, last_feed = _move_line(mv, last_feed)
            lines.append(text)

        if is_drill:
            prev = None
            for hit in block.drills:
                if prev is None or hit.depth_mm != prev.depth_mm or hit.feed != prev.feed:
                    text = f"G81 X{_c(hit.x)} Y{_c(hit.y)} Z{_c(-hit.depth_mm)} R{_c(DRILL_RETRACT)}"
                    if hit.feed is not None:
                        text += f" F{_feed(hit.feed)}"
                        last_feed = hit.feed
                else:
                    text = f"X{_c(hit.x)} Y{_c(hit.y)}"
                lines.append(text)
                prev = hit
            lines.append("G80")

    lines.append(f"G0 Z{safe}")
    lines.append("M30")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- entry point


def write_job(pkg: JobPackage, out_dir: str, layer_style: str = "default") -> None:
    """Write bom.csv, drawings/<part_id>.dxf and gcode/<part_id>.nc under out_dir."""
    if layer_style not in LAYER_STYLES:
        raise ValueError(f"unknown layer_style {layer_style!r}; expected one of {LAYER_STYLES}")
    out = Path(out_dir)
    (out / "drawings").mkdir(parents=True, exist_ok=True)
    (out / "gcode").mkdir(parents=True, exist_ok=True)

    _write_bom(pkg, out / "bom.csv")
    for part_id, dp in pkg.drawings.items():
        _write_dxf(pkg.job_id, dp, out / "drawings" / f"{part_id}.dxf", layer_style)
    for part_id, prog in pkg.programs.items():
        (out / "gcode" / f"{part_id}.nc").write_text(render_gcode(prog), encoding="utf-8")
