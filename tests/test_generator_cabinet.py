import math

import pytest

from release_gate.adapters.edging import canonical_edging
from release_gate.generator.cabinet import generate_job
from release_gate.library import load_library
from release_gate.models import JobPackage

LIB = load_library()
SEEDS = range(25)


def _pkg(seed: int) -> JobPackage:
    return generate_job("J001", seed, LIB)


def _hole_key(x, y, d, z):
    return (round(x, 3), round(y, 3), round(d, 3), round(z, 3))


def test_determinism_same_seed_identical():
    for seed in (0, 7, 123):
        assert _pkg(seed) == _pkg(seed)
        assert _pkg(seed).model_dump_json() == _pkg(seed).model_dump_json()


def test_different_seeds_differ():
    assert _pkg(1).model_dump_json() != _pkg(2).model_dump_json()


@pytest.mark.parametrize("seed", SEEDS)
def test_part_set_and_views_agree(seed):
    pkg = _pkg(seed)
    n = len(pkg.bom)
    assert 6 <= n <= 10
    assert set(pkg.drawings) == set(pkg.programs) == {r.part_id for r in pkg.bom}
    assert len({r.part_id for r in pkg.bom}) == n  # no duplicate rows from generator
    revisions = {r.revision for r in pkg.bom}
    assert len(revisions) == 1 and revisions <= set("ABC")
    for row in pkg.bom:
        dp = pkg.drawings[row.part_id]
        prog = pkg.programs[row.part_id]
        assert dp.length_mm == row.length_mm and dp.width_mm == row.width_mm
        assert dp.revision == row.revision == prog.revision
        assert dp.quantity == row.quantity == 1
        assert prog.material == row.material
        assert prog.job_id == pkg.job_id
        assert row.part_id.startswith("J001-P") and len(row.part_id) == len("J001-P01")
        expected_grain = None if row.grain == "N" else 0.0
        assert dp.grain_angle_deg == expected_grain


@pytest.mark.parametrize("seed", SEEDS)
def test_parts_fit_their_sheet(seed):
    pkg = _pkg(seed)
    for row in pkg.bom:
        mat = LIB.materials[row.material]
        assert row.thickness_mm == mat.thickness_mm
        L, W = row.length_mm, row.width_mm
        if mat.grained and row.grain == "L":
            assert L <= mat.sheet_length_mm and W <= mat.sheet_width_mm
        else:
            fits = (L <= mat.sheet_length_mm and W <= mat.sheet_width_mm) or \
                   (W <= mat.sheet_length_mm and L <= mat.sheet_width_mm)
            assert fits, row.part_id


@pytest.mark.parametrize("seed", SEEDS)
def test_grain_rules(seed):
    pkg = _pkg(seed)
    for row in pkg.bom:
        mat = LIB.materials[row.material]
        if row.description.startswith(("Side", "Door")) and mat.grained:
            assert row.grain == "L"
        if row.description == "Back panel":
            assert row.material == "HDF3" and row.grain == "N"


@pytest.mark.parametrize("seed", SEEDS)
def test_holes_are_blind_inside_and_clear_of_edges(seed):
    pkg = _pkg(seed)
    for pid, dp in pkg.drawings.items():
        thickness = LIB.materials[next(r.material for r in pkg.bom if r.part_id == pid)].thickness_mm
        for h in dp.holes:
            assert 0 < h.depth_mm < thickness, pid
            assert 10 <= h.x <= dp.length_mm - 10, pid
            assert 10 <= h.y <= dp.width_mm - 10, pid


@pytest.mark.parametrize("seed", SEEDS)
def test_drill_hits_match_drawing_holes(seed):
    pkg = _pkg(seed)
    for pid, dp in pkg.drawings.items():
        prog = pkg.programs[pid]
        drawn = sorted(_hole_key(h.x, h.y, h.diameter_mm, h.depth_mm) for h in dp.holes)
        hits = []
        for block in prog.blocks:
            tool = LIB.tools[block.tool_no]
            assert tool.kind == "drill" or not block.drills
            for hit in block.drills:
                hits.append(_hole_key(hit.x, hit.y, tool.diameter_mm, hit.depth_mm))
                assert hit.feed <= tool.max_feed_mm_min
                assert hit.depth_mm <= tool.max_depth_mm
        assert sorted(hits) == drawn, pid


@pytest.mark.parametrize("seed", SEEDS)
def test_drill_tool_matches_hole_diameter(seed):
    pkg = _pkg(seed)
    for prog in pkg.programs.values():
        for block in prog.blocks:
            for hit in block.drills:
                assert LIB.tools[block.tool_no].diameter_mm in (5, 8, 10, 35)
            if block.drills:
                assert LIB.tools[block.tool_no].kind == "drill"


@pytest.mark.parametrize("seed", SEEDS)
def test_profile_geometry_and_feeds(seed):
    pkg = _pkg(seed)
    r = LIB.tools[1].diameter_mm / 2
    for row in pkg.bom:
        prog = pkg.programs[row.part_id]
        router = prog.blocks[0]
        assert router.tool_no == 1 and not router.drills
        cut_z = -(row.thickness_mm + 0.5)
        arcs = [m for m in router.moves if m.code in ("G2", "G3")]
        assert len(arcs) == 4
        for m in router.moves:
            assert m.feed is None or m.feed <= LIB.tools[1].max_feed_mm_min
            if m.code != "G0":
                assert m.z == pytest.approx(cut_z)
        for a in arcs:
            assert math.hypot(a.i, a.j) == pytest.approx(r)
        cut = [m for m in router.moves if m.code != "G0"]
        xs = [m.x for m in cut]
        ys = [m.y for m in cut]
        assert min(xs) == pytest.approx(-r) and max(xs) == pytest.approx(row.length_mm + r)
        assert min(ys) == pytest.approx(-r) and max(ys) == pytest.approx(row.width_mm + r)
        assert (cut[-1].x, cut[-1].y) == pytest.approx((0.0, -r))


@pytest.mark.parametrize("seed", SEEDS)
def test_program_feeds_and_depths_within_limits(seed):
    pkg = _pkg(seed)
    for prog in pkg.programs.values():
        for block in prog.blocks:
            tool = LIB.tools[block.tool_no]
            for m in block.moves:
                assert m.feed is None or m.feed <= tool.max_feed_mm_min
                assert -m.z <= tool.max_depth_mm
                assert abs(m.x) <= LIB.machine.bed_x_mm and abs(m.y) <= LIB.machine.bed_y_mm
            for hit in block.drills:
                assert hit.feed in (1500, 1000)


def test_shelf_and_door_counts_and_hinge_drill_feed():
    seen_shelves, seen_doors = set(), set()
    for seed in range(60):
        pkg = _pkg(seed)
        descs = [r.description for r in pkg.bom]
        seen_shelves.add(sum(d.startswith("Shelf") for d in descs))
        seen_doors.add(sum(d.startswith("Door") for d in descs))
        assert sum(d.startswith("Side") for d in descs) == 2
        assert descs.count("Top panel") == 1 and descs.count("Bottom panel") == 1
        assert descs.count("Back panel") == 1
        for pid, prog in pkg.programs.items():
            for block in prog.blocks:
                if block.tool_no == 35:
                    assert all(h.feed == 1000 for h in block.drills)
    assert seen_shelves == {1, 2, 3}
    assert seen_doors == {0, 1, 2}


def _hole_set(dp):
    return sorted((h.x, h.y, h.diameter_mm, h.depth_mm) for h in dp.holes)


def _door_count(pkg):
    return sum(r.description.startswith("Door") for r in pkg.bom)


def test_single_door_job_has_handed_sides():
    checked = 0
    hinge_sides = set()
    for seed in range(200):
        pkg = _pkg(seed)
        if _door_count(pkg) != 1:
            continue
        checked += 1
        side1, side2 = pkg.drawings["J001-P01"], pkg.drawings["J001-P02"]
        assert _hole_set(side1) != _hole_set(side2), seed
        door_len = next(r.length_mm for r in pkg.bom if r.description.startswith("Door"))
        cup_xs = (100.0, door_len - 100.0)
        expected = {(x, y) for x in cup_xs for y in (37.0, 69.0)}
        plates = [
            {(h.x, h.y) for h in d.holes
             if h.diameter_mm == 5.0 and h.depth_mm == 12.0 and h.x in cup_xs and h.y in (37.0, 69.0)}
            for d in (side1, side2)
        ]
        assert [p == expected for p in plates].count(True) == 1, seed
        hinge_sides.add(0 if plates[0] == expected else 1)
    assert checked >= 5
    assert hinge_sides == {0, 1}  # seeded choice gives both hinge sides


def test_mounting_holes_clear_pins_and_stay_inside():
    for seed in range(60):
        pkg = _pkg(seed)
        for pid, dp in pkg.drawings.items():
            for h in dp.holes:
                assert 10 <= h.x <= dp.length_mm - 10 and 10 <= h.y <= dp.width_mm - 10, (pid, seed)
            mounts = [h for h in dp.holes if h.diameter_mm == 5.0 and h.depth_mm == 12.0 and h.y in (37.0, 69.0)]
            pins = [h for h in dp.holes if h.diameter_mm == 5.0 and h.y in (37.0, dp.width_mm - 37.0)]
            for p in pins:
                for m in mounts:
                    if (p.x, p.y) != (m.x, m.y):
                        assert ((p.x - m.x) ** 2 + (p.y - m.y) ** 2) ** 0.5 >= 10, (pid, seed)


@pytest.mark.parametrize("seed", SEEDS)
def test_edging_by_panel_kind_and_views_agree(seed):
    pkg = _pkg(seed)
    for row in pkg.bom:
        dp = pkg.drawings[row.part_id]
        assert row.edging == dp.edging
        kind = row.description.split()[0].lower()
        names = {tok.split(":")[0] for tok in row.edging.split(";") if tok}
        if kind == "door":
            assert names == {"L1", "L2", "W1", "W2"}
        elif kind == "back":
            assert names == set()
        else:
            assert names == {"L1"}
        codes = {tok.split(":")[1] for tok in row.edging.split(";") if tok}
        assert codes <= set(LIB.edge_bands) and len(codes) <= 1
        assert row.edging == canonical_edging(row.edging)
