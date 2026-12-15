"""Parametric carcass generator for synthetic joinery jobs.

Coordinates are per panel: (0,0) is the bottom-left corner of the finished part,
X runs along the part length, Y along the width. Every part gets a DrawingPart, a
BomRow and a Program built from the same geometry, so the three views agree.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from release_gate.adapters.edging import EDGE_LAYER_PREFIX, format_edging, parse_edging
from release_gate.generator.writers import hole_layer
from release_gate.models import (
    BomRow,
    DrawingPart,
    DrillHit,
    Hole,
    JobPackage,
    Library,
    Move,
    Program,
    ToolBlock,
)

ROUTER_TOOL = 1                       # T1 router, 8mm -> outside profile radius 4mm
DRILL_TOOL_BY_DIAMETER = {5.0: 5, 8.0: 8, 10.0: 10, 35.0: 35}
DRILL_FEED = 1500.0
CUP_FEED = 1000.0
PLUNGE_FEED = 2000.0
CUT_FEED = 6000.0
SPOILBOARD_EXTRA_MM = 0.5             # cut depth = thickness + 0.5
DRILL_RETRACT_MM = 5.0

# hole recipes (diameter, depth) and placement
PIN_DIA, PIN_DEPTH = 5.0, 12.0
PIN_FRONT_Y = 37.0                    # shelf-pin rows, measured from front and back edges
PIN_PITCH = 32.0
PIN_FIRST_X = 96.0                    # first pin clear of the top/bottom dowel zone
DOWEL_DIA, DOWEL_DEPTH = 8.0, 12.0
DOWEL_INSET = 32.0
CUP_DIA, CUP_DEPTH = 35.0, 13.0
CUP_EDGE_Y = 22.5                     # cup centre distance from the hinge edge
CUP_INSET_X = 100.0                   # cup distance from door top/bottom
MOUNT_Y = (37.0, 69.0)                # hinge mounting-plate holes on the hinge-side panel
MOUNT_DIA, MOUNT_DEPTH = 5.0, 12.0
MOUNT_CLEARANCE = 10.0                # shelf-pin holes closer than this to a mounting hole are dropped

CARCASS_CHOICES = ("MFC18-WHT", "MFC18-OAK", "MDF18")
RARE_CARCASS = "PLY15-BIR"
RARE_CARCASS_PROB = 0.2
BACK_MATERIAL = "HDF3"
SHELF_SETBACK = 10                    # shelf depth is panel depth minus this


@dataclass
class _Panel:
    kind: str                         # side | top | bottom | back | shelf | door
    description: str
    material: str
    length: float
    width: float
    grain: str                        # L | W | N
    edging: str
    holes: list[Hole] = field(default_factory=list)


def _fits(length: float, width: float, grain: str, grained: bool,
          sheet_len: float, sheet_wid: float) -> bool:
    if grained and grain == "L":
        return length <= sheet_len and width <= sheet_wid
    return (length <= sheet_len and width <= sheet_wid) or (length <= sheet_wid and width <= sheet_len)


def _mount_holes(cup_xs: tuple[float, float]) -> list[Hole]:
    """Hinge mounting-plate holes: one at each cup height and each of MOUNT_Y."""
    return [Hole(x=x, y=y, diameter_mm=MOUNT_DIA, depth_mm=MOUNT_DEPTH)
            for x in cup_xs for y in MOUNT_Y]


def _side_holes(height: float, depth: float, mount: list[Hole]) -> list[Hole]:
    holes: list[Hole] = []
    for y in (PIN_FRONT_Y, depth - PIN_FRONT_Y):
        x = PIN_FIRST_X
        while x <= height - PIN_FIRST_X:
            clash = any(((x - m.x) ** 2 + (y - m.y) ** 2) ** 0.5 < MOUNT_CLEARANCE for m in mount)
            if not clash:
                holes.append(Hole(x=x, y=y, diameter_mm=PIN_DIA, depth_mm=PIN_DEPTH))
            x += PIN_PITCH
    for x in (DOWEL_INSET, height - DOWEL_INSET):
        holes.append(Hole(x=x, y=depth / 2.0, diameter_mm=DOWEL_DIA, depth_mm=DOWEL_DEPTH))
    return holes + list(mount)


def _top_holes(width: float, depth: float) -> list[Hole]:
    return [Hole(x=x, y=depth / 2.0, diameter_mm=DOWEL_DIA, depth_mm=DOWEL_DEPTH)
            for x in (DOWEL_INSET, width - DOWEL_INSET)]


def _door_holes(door_len: float, door_wid: float, hinge_on_right: bool) -> list[Hole]:
    y = door_wid - CUP_EDGE_Y if hinge_on_right else CUP_EDGE_Y
    return [Hole(x=x, y=y, diameter_mm=CUP_DIA, depth_mm=CUP_DEPTH)
            for x in (CUP_INSET_X, door_len - CUP_INSET_X)]


def _profile_moves(length: float, width: float, radius: float, z: float, safe_z: float) -> list[Move]:
    """Outside offset of the outline by `radius`: straight G1 edges, G3 quarter arcs at corners."""
    L, W, r = length, width, radius
    moves = [Move(code="G0", x=0.0, y=-r, z=safe_z)]
    moves.append(Move(code="G1", x=0.0, y=-r, z=z, feed=PLUNGE_FEED))

    # (kind, end_x, end_y, arc_centre) following CCW order starting at (0,-r)
    path = [
        ("G1", L, -r, None),
        ("G3", L + r, 0.0, (L, 0.0)),
        ("G1", L + r, W, None),
        ("G3", L, W + r, (L, W)),
        ("G1", 0.0, W + r, None),
        ("G3", -r, W, (0.0, W)),
        ("G1", -r, 0.0, None),
        ("G3", 0.0, -r, (0.0, 0.0)),
    ]
    sx, sy = 0.0, -r
    for code, ex, ey, centre in path:
        if code == "G1":
            moves.append(Move(code="G1", x=ex, y=ey, z=z, feed=CUT_FEED))
        else:
            cx, cy = centre
            moves.append(Move(code="G3", x=ex, y=ey, z=z,
                              i=cx - sx, j=cy - sy, feed=CUT_FEED))
        sx, sy = ex, ey
    return moves


def _drill_blocks(holes: list[Hole]) -> list[ToolBlock]:
    by_dia: dict[float, list[Hole]] = {}
    for h in holes:
        by_dia.setdefault(h.diameter_mm, []).append(h)
    blocks: list[ToolBlock] = []
    for dia in sorted(by_dia):
        if dia not in DRILL_TOOL_BY_DIAMETER:
            raise ValueError(f"no drill tool for {dia} mm hole")
        feed = CUP_FEED if dia == CUP_DIA else DRILL_FEED
        drills = [DrillHit(x=h.x, y=h.y, depth_mm=h.depth_mm, feed=feed) for h in by_dia[dia]]
        blocks.append(ToolBlock(tool_no=DRILL_TOOL_BY_DIAMETER[dia], drills=drills))
    return blocks


def _layers(panel_grain: str, holes: list[Hole], edging: str) -> list[str]:
    names = ["OUTLINE"]
    if panel_grain == "L":
        names.append("GRAIN")
    drill_names = sorted({hole_layer(h.diameter_mm, h.depth_mm) for h in holes})
    edge_names = sorted(f"{EDGE_LAYER_PREFIX}{code}" for code in set(parse_edging(edging).values()))
    return names + drill_names + edge_names


def generate_job(job_id: str, seed: int, library: Library) -> JobPackage:
    rng = random.Random(seed)

    width = float(rng.randint(300, 1000))
    height = float(rng.randint(400, 2200))
    depth = float(rng.randint(300, 600))

    carcass = RARE_CARCASS if rng.random() < RARE_CARCASS_PROB else rng.choice(CARCASS_CHOICES)
    carcass_mat = library.materials[carcass]
    back_mat = library.materials[BACK_MATERIAL]
    t = carcass_mat.thickness_mm
    grained = carcass_mat.grained

    revision = rng.choice(["A", "B", "C"])
    edge = rng.choice(library.edge_bands)
    n_shelves = rng.randint(1, 3)
    n_doors = rng.randint(0, 2)

    def carcass_grain(forced_long: bool) -> str:
        if forced_long and grained:
            return "L"
        return rng.choice(["L", "N"])

    panels: list[_Panel] = []
    door_len = height - 4.0
    if n_doors == 1:
        door_widths = [width - 4.0]
        door_hinges_right = [rng.random() < 0.5]     # single door: seeded left/right hinge
    elif n_doors == 2:
        door_widths = [float((int(width) - 6) // 2), float((int(width) - 6) // 2)]
        door_hinges_right = [False, True]            # left door on left side, right door on right
    else:
        door_widths, door_hinges_right = [], []
    cup_xs = (CUP_INSET_X, door_len - CUP_INSET_X)
    # side 1 carries mounting plates for left-hinged doors, side 2 for right-hinged doors
    side_mounts = {
        1: [h for right in door_hinges_right if not right for h in _mount_holes(cup_xs)],
        2: [h for right in door_hinges_right if right for h in _mount_holes(cup_xs)],
    }
    for n in (1, 2):
        panels.append(_Panel("side", f"Side panel {n}", carcass, height, depth,
                             carcass_grain(True), format_edging({"L1": edge}),
                             _side_holes(height, depth, side_mounts[n])))
    panels.append(_Panel("top", "Top panel", carcass, width, depth,
                         carcass_grain(False), format_edging({"L1": edge}), _top_holes(width, depth)))
    panels.append(_Panel("bottom", "Bottom panel", carcass, width, depth,
                         carcass_grain(False), format_edging({"L1": edge}), _top_holes(width, depth)))
    panels.append(_Panel("back", "Back panel", BACK_MATERIAL, height, width, "N", "", []))
    for n in range(1, n_shelves + 1):
        panels.append(_Panel("shelf", f"Shelf {n}", carcass, width - 2 * t, depth - SHELF_SETBACK,
                             carcass_grain(False), format_edging({"L1": edge}), []))

    for n, (door_wid, hinge_right) in enumerate(zip(door_widths, door_hinges_right), start=1):
        panels.append(_Panel("door", f"Door {n}", carcass, door_len, door_wid,
                             carcass_grain(True), format_edging({n: edge for n in ("L1", "L2", "W1", "W2")}),
                             _door_holes(door_len, door_wid, hinge_right)))

    pkg_drawings: dict[str, DrawingPart] = {}
    pkg_bom: list[BomRow] = []
    pkg_programs: dict[str, Program] = {}

    radius = library.tools[ROUTER_TOOL].diameter_mm / 2.0
    for idx, panel in enumerate(panels, start=1):
        part_id = f"{job_id}-P{idx:02d}"
        mat = library.materials[panel.material]
        thickness = mat.thickness_mm
        grain = "N" if panel.kind == "back" else panel.grain
        if not _fits(panel.length, panel.width, grain, mat.grained,
                     mat.sheet_length_mm, mat.sheet_width_mm):
            raise ValueError(f"{part_id} ({panel.length}x{panel.width}) does not fit a "
                             f"{panel.material} sheet")
        for h in panel.holes:
            if h.depth_mm >= thickness:
                raise ValueError(f"{part_id}: blind hole depth {h.depth_mm} >= {thickness}")

        grain_angle = 0.0 if grain == "L" else None
        pkg_drawings[part_id] = DrawingPart(
            part_id=part_id,
            revision=revision,
            quantity=1,
            length_mm=panel.length,
            width_mm=panel.width,
            grain_angle_deg=grain_angle,
            holes=list(panel.holes),
            edging=panel.edging,
            layers=_layers(grain, panel.holes, panel.edging),
        )
        pkg_bom.append(BomRow(
            part_id=part_id,
            description=panel.description,
            material=panel.material,
            length_mm=panel.length,
            width_mm=panel.width,
            thickness_mm=thickness,
            quantity=1,
            edging=panel.edging,
            grain=grain,
            revision=revision,
        ))

        cut_z = -(thickness + SPOILBOARD_EXTRA_MM)
        router = ToolBlock(
            tool_no=ROUTER_TOOL,
            moves=_profile_moves(panel.length, panel.width, radius, cut_z, library.machine.safe_z_mm),
        )
        pkg_programs[part_id] = Program(
            part_id=part_id,
            job_id=job_id,
            revision=revision,
            material=panel.material,
            units_declared="mm",
            blocks=[router] + _drill_blocks(panel.holes),
        )

    return JobPackage(
        job_id=job_id,
        drawings=pkg_drawings,
        bom=pkg_bom,
        programs=pkg_programs,
        file_hashes={},
    )
