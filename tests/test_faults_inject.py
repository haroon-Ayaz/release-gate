import copy
import math
import random

import pytest

from release_gate.faults.inject import BENIGN, FAULTS, held_out_twin_swap
from release_gate.models import (
    BomRow,
    DrawingPart,
    DrillHit,
    Hole,
    JobPackage,
    Library,
    Machine,
    Material,
    Move,
    Program,
    Tool,
    ToolBlock,
)

JOB = "J001"
REV = "C"
EDGING = {"J001-P01": "L1:ABS1;W2:ABS2", "J001-P02": "", "J001-P03": "L1:ABS1"}


def make_library() -> Library:
    return Library(
        materials={
            "MFC18-WHT": Material(code="MFC18-WHT", name="MFC 18 white", thickness_mm=18.0,
                                  sheet_length_mm=2800.0, sheet_width_mm=2070.0, grained=False),
            "HDF3": Material(code="HDF3", name="HDF 3", thickness_mm=3.0,
                             sheet_length_mm=2440.0, sheet_width_mm=1220.0, grained=False),
        },
        tools={
            1: Tool(tool_no=1, kind="router", diameter_mm=8, max_feed_mm_min=9000, max_depth_mm=30),
            5: Tool(tool_no=5, kind="drill", diameter_mm=5, max_feed_mm_min=3000, max_depth_mm=35),
            8: Tool(tool_no=8, kind="drill", diameter_mm=8, max_feed_mm_min=3000, max_depth_mm=35),
            10: Tool(tool_no=10, kind="drill", diameter_mm=10, max_feed_mm_min=3000, max_depth_mm=35),
        },
        machine=Machine(name="test", bed_x_mm=3100, bed_y_mm=1600, max_z_depth_mm=40, safe_z_mm=20),
        edge_bands=["ABS1", "ABS2"],
    )


R = 4.0  # router radius used for the profile path
THICK = 18.0


def _program(pid: str, length: float, width: float, holes) -> Program:
    L, W = length, width
    router = ToolBlock(tool_no=1, moves=[
        Move(code="G0", x=-R, y=-R, z=20.0),
        Move(code="G1", x=-R, y=-R, z=-THICK - 0.5, feed=2000.0),
        Move(code="G1", x=L + R, y=-R, z=-THICK - 0.5, feed=6000.0),
        Move(code="G1", x=L + R, y=W + R, z=-THICK - 0.5, feed=6000.0),
        Move(code="G1", x=-R, y=W + R, z=-THICK - 0.5, feed=6000.0),
        Move(code="G1", x=-R, y=-R, z=-THICK - 0.5, feed=6000.0),
        Move(code="G0", x=-R, y=-R, z=20.0),
    ])
    drills = [DrillHit(x=h[0], y=h[1], depth_mm=12.0, feed=1500.0) for h in holes]
    blocks = [router]
    if drills:
        blocks.append(ToolBlock(tool_no=5, drills=drills, moves=[Move(code="G0", x=0, y=0, z=20.0)]))
    return Program(part_id=pid, job_id=JOB, revision=REV, material="MFC18-WHT",
                   units_declared="mm", blocks=blocks, source_file=f"gcode/{pid}.nc")


def make_pkg() -> JobPackage:
    specs = [
        # pid, length, width, grain letter, grain angle, holes
        ("J001-P01", 720.0, 300.0, "L", 0.0, [(32.0, 37.0), (96.0, 37.0)]),
        ("J001-P02", 720.0, 300.0, "N", None, [(60.0, 40.0)]),   # twin of P01
        ("J001-P03", 460.0, 250.0, "W", 90.0, []),
    ]
    drawings, bom, programs = {}, [], {}
    for pid, L, W, grain, angle, holes in specs:
        drawings[pid] = DrawingPart(
            part_id=pid, revision=REV, quantity=1, length_mm=L, width_mm=W,
            grain_angle_deg=angle,
            holes=[Hole(x=h[0], y=h[1], diameter_mm=5.0, depth_mm=12.0) for h in holes],
            layers=["OUTLINE", "DRILL_D5_Z12"] + (["GRAIN"] if angle is not None else []),
            source_file=f"drawings/{pid}.dxf",
        )
        bom.append(BomRow(part_id=pid, description=pid, material="MFC18-WHT", length_mm=L,
                          width_mm=W, thickness_mm=THICK, quantity=1, edging=EDGING[pid], grain=grain,
                          revision=REV))
        programs[pid] = _program(pid, L, W, holes)
    return JobPackage(job_id=JOB, drawings=drawings, bom=bom, programs=programs)


def _revs(pkg, pid):
    out = {"dxf": pkg.drawings[pid].revision, "gcode": pkg.programs[pid].revision}
    for r in pkg.bom:
        if r.part_id == pid:
            out["bom"] = r.revision
    return out


def _hits(pkg, pid):
    return [(d.x, d.y, d.depth_mm) for b in pkg.programs[pid].blocks for d in b.drills]


# ---------------------------------------------------------------- smoke over the whole catalogue


@pytest.mark.parametrize("name", sorted(FAULTS))
@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_every_fault_returns_ground_truth(name, seed):
    pkg = make_pkg()
    fault = FAULTS[name](pkg, random.Random(seed), make_library())
    assert fault.fault_type == name
    assert fault.expected_rules, "catalogue faults must name the rules that should fire"
    assert fault.detail
    assert all(r.startswith("R") for r in fault.expected_rules)


@pytest.mark.parametrize("name", sorted(FAULTS))
def test_faults_are_deterministic_for_a_seed(name):
    lib = make_library()
    a, b = make_pkg(), make_pkg()
    fa = FAULTS[name](a, random.Random(7), lib)
    fb = FAULTS[name](b, random.Random(7), lib)
    assert fa.model_dump() == fb.model_dump()
    assert a.model_dump() == b.model_dump()


# ---------------------------------------------------------------- targeted fault behaviour


def test_transposed_digit_changes_bom_length_beyond_tolerance():
    pkg = make_pkg()
    before = {r.part_id: r.length_mm for r in pkg.bom}
    f = FAULTS["transposed_digit"](pkg, random.Random(1), make_library())
    row = next(r for r in pkg.bom if r.part_id == f.part_id)
    assert row.length_mm != before[f.part_id]
    assert abs(row.length_mm - pkg.drawings[f.part_id].length_mm) > 0.5
    assert f.expected_rules == ["R01"]
    # the digits are a permutation of the original
    assert sorted(f"{row.length_mm:.1f}".replace(".", "")) == sorted(f"{before[f.part_id]:.1f}".replace(".", ""))


def test_wrong_thickness_changes_bom_thickness():
    pkg = make_pkg()
    f = FAULTS["wrong_thickness"](pkg, random.Random(2), make_library())
    row = next(r for r in pkg.bom if r.part_id == f.part_id)
    assert row.thickness_mm != THICK
    assert f.expected_rules == ["R05"]


@pytest.mark.parametrize("seed", range(6))
def test_missing_part_removes_from_exactly_one_file(seed):
    pkg = make_pkg()
    f = FAULTS["missing_part"](pkg, random.Random(seed), make_library())
    pid = f.part_id
    absent = [
        not any(r.part_id == pid for r in pkg.bom),
        pid not in pkg.drawings,
        pid not in pkg.programs,
    ]
    assert sum(absent) == 1
    assert f.expected_rules == ["R02"]


def test_duplicated_part_adds_bom_row():
    pkg = make_pkg()
    f = FAULTS["duplicated_part"](pkg, random.Random(3), make_library())
    assert sum(r.part_id == f.part_id for r in pkg.bom) == 2
    assert len(pkg.bom) == 4
    assert f.expected_rules == ["R03"]


def test_stale_revision_lowers_exactly_one_file_by_one_letter():
    pkg = make_pkg()
    f = FAULTS["stale_revision"](pkg, random.Random(4), make_library())
    revs = _revs(pkg, f.part_id)
    stale = [k for k, v in revs.items() if v == "B"]
    assert len(stale) == 1
    assert all(v == "C" for k, v in revs.items() if k not in stale)


@pytest.mark.parametrize("seed", range(4))
def test_stale_revision_works_when_everything_is_revision_a(seed):
    pkg = make_pkg()
    for r in pkg.bom:
        r.revision = "A"
    for d in pkg.drawings.values():
        d.revision = "A"
    for p in pkg.programs.values():
        p.revision = "A"
    f = FAULTS["stale_revision"](pkg, random.Random(seed), make_library())
    revs = _revs(pkg, f.part_id)
    stale = [k for k, v in revs.items() if v == "A"]
    assert len(stale) == 1
    assert all(v == "B" for k, v in revs.items() if k not in stale)
    assert f"(stale file: {stale[0]})" in f.detail
    assert f.expected_rules == ["R14"]


def test_twin_swap_skips_twins_with_identical_programs():
    pkg = make_pkg()
    # make P02 carry exactly P01's drill hits, so the twins' programs no longer differ
    pkg.programs["J001-P02"] = pkg.programs["J001-P02"].model_copy(
        update={"blocks": copy.deepcopy(pkg.programs["J001-P01"].blocks)}
    )
    with pytest.raises(ValueError, match="differing programs"):
        held_out_twin_swap(pkg, random.Random(0), make_library())


def test_twin_swap_detail_reports_differing_drill_hits():
    pkg = make_pkg()
    f = held_out_twin_swap(pkg, random.Random(3), make_library())
    assert "programs differ: " in f.detail
    n = int(f.detail.split("programs differ: ")[1].split(" drill hits")[0])
    # P01 has 2 hits, P02 has 1, none shared: symmetric difference is 3
    assert n == 3


def test_moved_hole_shifts_one_drill_by_more_than_2mm():
    pkg = make_pkg()
    before = {pid: _hits(pkg, pid) for pid in pkg.programs}
    f = FAULTS["moved_hole"](pkg, random.Random(5), make_library())
    after = _hits(pkg, f.part_id)
    moved = [(b, a) for b, a in zip(before[f.part_id], after) if b != a]
    assert len(moved) == 1
    (bx, by, _), (ax, ay, _) = moved[0]
    assert by == ay
    assert abs(ax - bx) > 2.0
    assert f.expected_rules == ["R09"]
    # drawing untouched
    assert pkg.drawings[f.part_id].holes[0].x in (32.0, 60.0, 96.0)


def test_drill_through_blind_sets_depth_to_thickness_plus_two():
    pkg = make_pkg()
    f = FAULTS["drill_through_blind"](pkg, random.Random(6), make_library())
    depths = [d for _, _, d in _hits(pkg, f.part_id)]
    assert any(d == pytest.approx(THICK + 2.0) for d in depths)
    assert f.expected_rules == ["R10"]


def test_wrong_tool_switches_drill_block_to_other_diameter():
    pkg = make_pkg()
    lib = make_library()
    f = FAULTS["wrong_tool"](pkg, random.Random(8), lib)
    blocks = [b for b in pkg.programs[f.part_id].blocks if b.drills]
    assert len(blocks) == 1
    assert blocks[0].tool_no != 5
    assert lib.tools[blocks[0].tool_no].kind == "drill"
    assert lib.tools[blocks[0].tool_no].diameter_mm != 5
    assert f.expected_rules == ["R11"]


def test_toolpath_off_part_shifts_router_moves_in_x_only():
    pkg = make_pkg()
    base = make_pkg()
    f = FAULTS["toolpath_off_part"](pkg, random.Random(9), make_library())
    shifts = set()
    for b_old, b_new in zip(base.programs[f.part_id].blocks, pkg.programs[f.part_id].blocks):
        if b_old.tool_no != 1:  # only the router profile is shifted
            assert b_old.moves == b_new.moves
            continue
        for m_old, m_new in zip(b_old.moves, b_new.moves):
            shifts.add(round(m_new.x - m_old.x, 3))
            assert m_new.y == m_old.y and m_new.z == m_old.z
    assert len(shifts) == 1
    (shift,) = shifts
    assert 5.0 <= shift <= 15.0
    assert f.expected_rules == ["R08"]


def test_rotated_grain_swaps_bom_letter_for_a_part_with_a_grain_marker():
    pkg = make_pkg()
    base = make_pkg()
    f = FAULTS["rotated_grain"](pkg, random.Random(10), make_library())
    old = next(r.grain for r in base.bom if r.part_id == f.part_id)
    new = next(r.grain for r in pkg.bom if r.part_id == f.part_id)
    assert {old, new} == {"L", "W"}
    assert pkg.drawings[f.part_id].grain_angle_deg is not None  # drawing marker unchanged
    assert pkg.drawings[f.part_id].grain_angle_deg == base.drawings[f.part_id].grain_angle_deg
    assert f.expected_rules == ["R07"]


def test_part_larger_than_sheet_scales_all_three_views_consistently():
    pkg = make_pkg()
    base = make_pkg()
    lib = make_library()
    f = FAULTS["part_larger_than_sheet"](pkg, random.Random(11), lib)
    pid = f.part_id
    new_len = pkg.drawings[pid].length_mm
    assert new_len == pytest.approx(lib.materials["MFC18-WHT"].sheet_length_mm + 50.0)
    assert all(r.length_mm == pytest.approx(new_len) for r in pkg.bom if r.part_id == pid)
    xs = [m.x for b in pkg.programs[pid].blocks for m in b.moves if b.tool_no == 1]
    # the profile keeps its 4 mm offset on both ends of the part
    assert min(xs) == pytest.approx(-R)
    assert max(xs) == pytest.approx(new_len + R)
    for h_old, h_new in zip(base.drawings[pid].holes, pkg.drawings[pid].holes):
        assert h_new.x == pytest.approx(h_old.x * new_len / base.drawings[pid].length_mm, abs=0.01)
    assert f.expected_rules == ["R06"]


def test_unit_error_declares_inch_without_touching_numbers():
    pkg = make_pkg()
    base = make_pkg()
    f = FAULTS["unit_error"](pkg, random.Random(12), make_library())
    assert pkg.programs[f.part_id].units_declared == "inch"
    assert pkg.programs[f.part_id].blocks == base.programs[f.part_id].blocks
    assert f.expected_rules == ["R08", "R12"]


# ---------------------------------------------------------------- benign variations


def test_rounding_within_tolerance_stays_inside_bounds():
    pkg = make_pkg()
    base = make_pkg()
    msg = BENIGN["rounding_within_tolerance"](pkg, random.Random(0))
    assert "rounding" in msg
    for r_old, r_new in zip(base.bom, pkg.bom):
        assert abs(r_new.length_mm - r_old.length_mm) <= 0.25
        assert abs(r_new.width_mm - r_old.width_mm) <= 0.25
        assert r_new.thickness_mm == r_old.thickness_mm
    for pid in base.programs:
        for hb, ha in zip(_hits(base, pid), _hits(pkg, pid)):
            assert abs(ha[0] - hb[0]) <= 0.1 + 1e-9
            assert abs(ha[1] - hb[1]) <= 0.1 + 1e-9


def test_reordered_bom_rows_keeps_the_same_rows():
    pkg = make_pkg()
    before = sorted(r.model_dump_json() for r in pkg.bom)
    BENIGN["reordered_bom_rows"](pkg, random.Random(1))
    assert sorted(r.model_dump_json() for r in pkg.bom) == before


def test_layer_aliases_only_returns_its_name():
    pkg = make_pkg()
    assert BENIGN["layer_aliases"](pkg, random.Random(0)) == "layer_aliases"


# ---------------------------------------------------------------- held-out twin swap


def test_twin_swap_swaps_toolpaths_and_keeps_headers():
    pkg = make_pkg()
    base = make_pkg()
    f = held_out_twin_swap(pkg, random.Random(13), make_library())
    assert f.fault_type == "twin_swap"
    assert f.expected_rules == []
    assert "toolpaths swapped; headers unchanged" in f.detail
    a, b = "J001-P01", "J001-P02"
    for pid in (a, b):
        assert pkg.programs[pid].part_id == pid
        assert pkg.programs[pid].revision == base.programs[pid].revision
        assert pkg.programs[pid].material == base.programs[pid].material
    assert _hits(pkg, a) == _hits(base, b)
    assert _hits(pkg, b) == _hits(base, a)
    # drawings are not swapped
    assert pkg.drawings[a].holes == base.drawings[a].holes


def test_twin_swap_survives_write_and_reload(tmp_path):
    from release_gate.adapters import load_job
    from release_gate.generator.writers import write_job

    pkg = make_pkg()
    base = make_pkg()
    held_out_twin_swap(pkg, random.Random(13), make_library())
    write_job(pkg, str(tmp_path))
    loaded = load_job(str(tmp_path))
    a, b = "J001-P01", "J001-P02"
    def xy(prog):
        return sorted((round(d.x, 1), round(d.y, 1)) for blk in prog.blocks for d in blk.drills)
    assert xy(loaded.programs[a]) == sorted((round(h[0], 1), round(h[1], 1)) for h in _hits(base, b))
    assert xy(loaded.programs[b]) == sorted((round(h[0], 1), round(h[1], 1)) for h in _hits(base, a))
    assert loaded.programs[a].part_id == a


def test_twin_swap_needs_twins():
    pkg = make_pkg()
    pkg.drawings["J001-P02"] = pkg.drawings["J001-P02"].model_copy(update={"length_mm": 500.0})
    with pytest.raises(ValueError):
        held_out_twin_swap(pkg, random.Random(0), make_library())


def test_faults_mutate_the_package_in_place():
    pkg = make_pkg()
    before = copy.deepcopy(pkg.model_dump())
    FAULTS["wrong_thickness"](pkg, random.Random(2), make_library())
    assert pkg.model_dump() != before


# ---------------------------------------------------------------- v2: features, edging, probes, any-twin


def test_wrong_edging_changes_bom_code_or_drops_one_edge():
    from release_gate.adapters.edging import parse_edging
    pkg = make_pkg()
    base = {r.part_id: parse_edging(r.edging) for r in pkg.bom}
    f = FAULTS["wrong_edging"](pkg, random.Random(4), make_library())
    after = parse_edging(next(r.edging for r in pkg.bom if r.part_id == f.part_id))
    name = f.feature.split(":")[1]
    assert f.feature == f"edge:{name}"
    assert f.expected_rules == ["R15"]
    assert name in base[f.part_id]
    if name in after:
        assert after[name] != base[f.part_id][name]      # changed to another code
        assert after[name] in make_library().edge_bands
    else:
        assert set(after) == set(base[f.part_id]) - {name}  # removed
    assert pkg.drawings[f.part_id].edging == ""            # drawing side untouched (fixture has none)


def test_wrong_edging_needs_a_banded_edge():
    pkg = make_pkg()
    for r in pkg.bom:
        r.edging = ""
    with pytest.raises(ValueError):
        FAULTS["wrong_edging"](pkg, random.Random(0), make_library())


@pytest.mark.parametrize("name", ["moved_hole", "drill_through_blind", "wrong_tool"])
def test_hole_faults_report_drawing_hole_feature(name):
    pkg = make_pkg()
    f = FAULTS[name](pkg, random.Random(5), make_library())
    assert f.feature is not None and f.feature.startswith("hole@(")
    x, y = (float(v) for v in f.feature[len("hole@("):-1].split(","))
    drawn = {(round(h.x, 1), round(h.y, 1)) for h in pkg.drawings[f.part_id].holes}
    assert (round(x, 1), round(y, 1)) in drawn


def test_transposed_digit_feature_is_dim_length():
    f = FAULTS["transposed_digit"](make_pkg(), random.Random(1), make_library())
    assert f.feature == "dim:length"


def test_held_out_any_swaps_identical_twins_too():
    from release_gate.faults.inject import held_out_any_twin_swap
    pkg = make_pkg()
    pkg.programs["J001-P02"] = pkg.programs["J001-P02"].model_copy(
        update={"blocks": copy.deepcopy(pkg.programs["J001-P01"].blocks)})
    base = make_pkg()
    base.programs["J001-P02"] = base.programs["J001-P02"].model_copy(
        update={"blocks": copy.deepcopy(base.programs["J001-P01"].blocks)})
    f = held_out_any_twin_swap(pkg, random.Random(0), make_library())
    assert f.fault_type == "twin_swap_any"
    assert f.expected_rules == []
    assert "programs differ: 0 drill hits" in f.detail
    assert _hits(pkg, "J001-P01") == _hits(base, "J001-P02")
    assert pkg.drawings["J001-P01"].holes == base.drawings["J001-P01"].holes


def test_held_out_any_needs_twins():
    from release_gate.faults.inject import held_out_any_twin_swap
    pkg = make_pkg()
    pkg.drawings["J001-P02"] = pkg.drawings["J001-P02"].model_copy(update={"length_mm": 500.0})
    with pytest.raises(ValueError):
        held_out_any_twin_swap(pkg, random.Random(0), make_library())


def test_systemic_unit_error_probe_scales_every_view_of_one_part():
    from release_gate.faults.inject import PROBES
    pkg = make_pkg()
    base = make_pkg()
    f = PROBES["systemic_unit_error"](pkg, random.Random(2), make_library())
    pid = f.part_id
    assert f.expected_rules == []
    k = 25.4
    assert pkg.drawings[pid].length_mm == pytest.approx(base.drawings[pid].length_mm / k)
    assert pkg.drawings[pid].width_mm == pytest.approx(base.drawings[pid].width_mm / k)
    for h_new, h_old in zip(pkg.drawings[pid].holes, base.drawings[pid].holes):
        assert h_new.x == pytest.approx(h_old.x / k)
        assert h_new.y == pytest.approx(h_old.y / k)
        assert h_new.diameter_mm == pytest.approx(h_old.diameter_mm / k)
        assert h_new.depth_mm == h_old.depth_mm
    row_new = next(r for r in pkg.bom if r.part_id == pid)
    row_old = next(r for r in base.bom if r.part_id == pid)
    assert row_new.length_mm == pytest.approx(row_old.length_mm / k)
    assert row_new.width_mm == pytest.approx(row_old.width_mm / k)
    assert pkg.programs[pid].units_declared == "mm"
    for b_new, b_old in zip(pkg.programs[pid].blocks, base.programs[pid].blocks):
        for m_new, m_old in zip(b_new.moves, b_old.moves):
            assert m_new.x == pytest.approx(m_old.x / k, abs=1e-3)
            assert m_new.z == m_old.z and m_new.feed == m_old.feed
        for d_new, d_old in zip(b_new.drills, b_old.drills):
            assert d_new.x == pytest.approx(d_old.x / k, abs=1e-3)
            assert d_new.depth_mm == d_old.depth_mm and d_new.feed == d_old.feed
    # other parts untouched
    for other in base.programs:
        if other != pid:
            assert pkg.programs[other] == base.programs[other]
