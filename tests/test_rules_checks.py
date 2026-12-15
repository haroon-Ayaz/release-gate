"""Rule tests: a hand-built consistent job (clean) and one violating mutation per rule."""
from __future__ import annotations

import copy

import pytest

from release_gate.config import Config, load_config
from release_gate.models import (
    BomRow,
    DrawingPart,
    DrillHit,
    Finding,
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
from release_gate.rules import engine
from release_gate.rules.engine import RULES, run_checks


# ---------------------------------------------------------------- fixture


def make_library() -> Library:
    return Library(
        materials={
            "MFC18-WHT": Material(code="MFC18-WHT", name="White melamine", thickness_mm=18,
                                  sheet_length_mm=2800, sheet_width_mm=2070, grained=False),
            "MFC18-OAK": Material(code="MFC18-OAK", name="Oak melamine", thickness_mm=18,
                                  sheet_length_mm=2800, sheet_width_mm=2070, grained=True),
        },
        tools={
            1: Tool(tool_no=1, kind="router", diameter_mm=8, max_feed_mm_min=9000, max_depth_mm=30),
            5: Tool(tool_no=5, kind="drill", diameter_mm=5, max_feed_mm_min=3000, max_depth_mm=35),
            8: Tool(tool_no=8, kind="drill", diameter_mm=8, max_feed_mm_min=3000, max_depth_mm=35),
        },
        machine=Machine(name="test", bed_x_mm=3100, bed_y_mm=1600, max_z_depth_mm=40, safe_z_mm=20),
        edge_bands=["ABS1", "ABS2", "PVC05"],
    )


def router_profile(length: float, width: float, r: float, z: float = -18.5, feed: float = 6000.0) -> list[Move]:
    """Rectangle path offset outward by the router radius r, as G0/G1 moves."""
    corners = [(-r, -r), (length + r, -r), (length + r, width + r), (-r, width + r), (-r, -r)]
    moves = [Move(code="G0", x=-r, y=-r, z=20.0),
             Move(code="G1", x=-r, y=-r, z=z, feed=2000.0)]
    moves += [Move(code="G1", x=x, y=y, z=z, feed=feed) for x, y in corners[1:]]
    moves.append(Move(code="G0", x=-r, y=-r, z=20.0))
    return moves


def make_package() -> JobPackage:
    drawings = {
        "J001-P01": DrawingPart(
            part_id="J001-P01", revision="B", quantity=1, length_mm=600, width_mm=300,
            grain_angle_deg=None,
            holes=[Hole(x=30, y=30, diameter_mm=5, depth_mm=12),
                   Hole(x=300, y=150, diameter_mm=8, depth_mm=12)],
            layers=["OUTLINE", "DRILL_D5_Z12", "DRILL_D8_Z12", "EDGE_ABS1"],
            edging="L1:ABS1;L2:ABS1",
        ),
        "J001-P02": DrawingPart(
            part_id="J001-P02", revision="B", quantity=1, length_mm=400, width_mm=200,
            grain_angle_deg=0.0, layers=["OUTLINE", "GRAIN", "EDGE_ABS2"],
            edging="L1:ABS2",
        ),
    }
    bom = [
        BomRow(part_id="J001-P01", description="Side", material="MFC18-WHT", length_mm=600,
               width_mm=300, thickness_mm=18, quantity=1, edging="L1:ABS1;L2:ABS1", grain="N", revision="B"),
        BomRow(part_id="J001-P02", description="Shelf", material="MFC18-OAK", length_mm=400,
               width_mm=200, thickness_mm=18, quantity=1, edging="L1:ABS2", grain="L", revision="B"),
    ]
    programs = {
        "J001-P01": Program(
            part_id="J001-P01", job_id="J001", revision="B", material="MFC18-WHT", units_declared="mm",
            blocks=[
                ToolBlock(tool_no=1, moves=router_profile(600, 300, 4.0)),
                ToolBlock(tool_no=5, drills=[DrillHit(x=30, y=30, depth_mm=12, feed=1500)]),
                ToolBlock(tool_no=8, drills=[DrillHit(x=300, y=150, depth_mm=12, feed=1500)]),
            ],
        ),
        "J001-P02": Program(
            part_id="J001-P02", job_id="J001", revision="B", material="MFC18-OAK", units_declared="mm",
            blocks=[ToolBlock(tool_no=1, moves=router_profile(400, 200, 4.0))],
        ),
    }
    return JobPackage(job_id="J001", drawings=drawings, bom=bom, programs=programs)


P01 = "J001-P01"
P02 = "J001-P02"


def run_rule(rule_id: str, pkg: JobPackage, cfg: Config | None = None) -> list[Finding]:
    spec = next(s for s in RULES if s.rule_id == rule_id)
    return spec.func(pkg, make_library(), cfg or Config())


# ---------------------------------------------------------------- clean case


def test_clean_package_has_no_findings():
    res = run_checks(make_package(), make_library(), Config())
    assert res.passed is True
    assert res.findings == []
    assert res.rules_run == [s.rule_id for s in RULES]


@pytest.mark.parametrize("rule_id", [s.rule_id for s in RULES])
def test_each_rule_clean_on_consistent_package(rule_id):
    assert run_rule(rule_id, make_package()) == []


# ---------------------------------------------------------------- one violating case per rule


def _mut_r01(pkg):
    pkg.bom[0].length_mm = 630  # drawing says 600


def _mut_r02(pkg):
    del pkg.programs[P02]  # gcode missing for P02


def _mut_r03(pkg):
    pkg.bom.append(copy.deepcopy(pkg.bom[0]))  # duplicate BOM row


def _mut_r03_qty(pkg):
    pkg.drawings[P01].quantity = 2  # drawing QUANTITY differs from BOM


def _mut_r04(pkg):
    pkg.bom[0].material = "NOT-A-MATERIAL"


def _mut_r04_edge(pkg):
    pkg.bom[0].edging = "L1:XYZ"


def _mut_r05(pkg):
    pkg.bom[0].thickness_mm = 16


def _mut_r06(pkg):
    # Oak is grained; grain W means length runs across the sheet width (2070), so 2100 cannot fit.
    pkg.bom[1].grain = "W"
    pkg.bom[1].length_mm = 2100
    pkg.drawings[P02].length_mm = 2100


def _mut_r07(pkg):
    pkg.bom[1].grain = "W"  # drawing GRAIN is along X (0 deg)


def _mut_r08(pkg):
    for mv in pkg.programs[P01].blocks[0].moves:
        mv.x += 5  # profile shifted 5 mm in X


def _mut_r09(pkg):
    pkg.programs[P01].blocks[1].drills[0].x += 2  # hole moved 2 mm, beyond 0.3 mm


def _mut_r10_depth(pkg):
    pkg.programs[P01].blocks[1].drills[0].depth_mm = 10  # drawn 12


def _mut_r10_breakthrough(pkg):
    pkg.programs[P01].blocks[1].drills[0].depth_mm = 20  # through 18 mm board


def _mut_r11(pkg):
    # 5 mm holes drilled with the 8 mm drill block
    pkg.programs[P01].blocks[1].tool_no = 8


def _mut_r11_missing(pkg):
    pkg.programs[P01].blocks[1].tool_no = 99


def _mut_r12_xy(pkg):
    pkg.programs[P01].blocks[0].moves[2].x = 3150  # beyond 3100 mm bed


def _mut_r12_depth(pkg):
    pkg.programs[P01].blocks[0].moves[2].z = -19.5  # 18 mm + 1 mm spoilboard = 19


def _mut_r13(pkg):
    pkg.programs[P01].blocks[0].moves[2].feed = 9500  # T1 max 9000


def _mut_r14(pkg):
    pkg.programs[P01].revision = "C"


def _mut_r15(pkg):
    pkg.bom[0].edging = "L1:ABS2;L2:ABS1"  # drawing says L1 is ABS1


VIOLATIONS = [
    ("R01", _mut_r01, P01),
    ("R02", _mut_r02, P02),
    ("R03", _mut_r03, P01),
    ("R03", _mut_r03_qty, P01),
    ("R04", _mut_r04, P01),
    ("R04", _mut_r04_edge, P01),
    ("R05", _mut_r05, P01),
    ("R06", _mut_r06, P02),
    ("R07", _mut_r07, P02),
    ("R08", _mut_r08, P01),
    ("R09", _mut_r09, P01),
    ("R10", _mut_r10_depth, P01),
    ("R10", _mut_r10_breakthrough, P01),
    ("R11", _mut_r11, P01),
    ("R11", _mut_r11_missing, P01),
    ("R12", _mut_r12_xy, P01),
    ("R12", _mut_r12_depth, P01),
    ("R13", _mut_r13, P01),
    ("R14", _mut_r14, P01),
    ("R15", _mut_r15, P01),
]


@pytest.mark.parametrize("rule_id,mutate,part_id", VIOLATIONS, ids=[f"{r}-{m.__name__}" for r, m, _ in VIOLATIONS])
def test_each_rule_flags_violation(rule_id, mutate, part_id):
    pkg = make_package()
    mutate(pkg)
    found = [f for f in run_rule(rule_id, pkg) if f.rule_id == rule_id]
    assert found, f"{rule_id} did not fire"
    assert any(f.part_id == part_id for f in found)
    for f in found:
        assert f.job_id == "J001"
        assert f.severity == "block"
        assert f.rule_name == next(s.name for s in RULES if s.rule_id == rule_id)


def empty_package() -> JobPackage:
    return JobPackage(job_id="J000", drawings={}, bom=[], programs={})


@pytest.mark.parametrize("mode", ["cross", "single"])
def test_empty_job_fails_closed(mode):
    res = run_checks(empty_package(), make_library(), Config(), mode=mode)
    assert res.passed is False
    assert any(f.rule_id == "R02" and f.part_id is None and f.severity == "block" for f in res.findings)


def test_single_mode_blocks_job_without_dxf():
    pkg = make_package()
    pkg.drawings = {}
    res = run_checks(pkg, make_library(), Config(), mode="single")
    assert res.passed is False
    assert any(f.rule_id == "R02" and f.part_id is None for f in res.findings)


def test_r13_ignores_g0_rapid_feed_but_flags_g1():
    pkg = make_package()
    moves = pkg.programs[P01].blocks[0].moves
    moves[0].feed = 9500  # G0 rapid carrying an over-limit modal feed
    assert run_rule("R13", pkg) == []
    moves[0].code = "G1"  # same feed on a cutting move is a violation
    found = run_rule("R13", pkg)
    assert len(found) == 1 and found[0].part_id == P01


def test_r02_reports_missing_part_once_without_cascade():
    pkg = make_package()
    _mut_r02(pkg)
    res = run_checks(pkg, make_library(), Config())
    assert [f.rule_id for f in res.findings] == ["R02"]
    assert res.findings[0].part_id == P02
    assert res.passed is False


def test_r09_reports_both_unmatched_hole_and_hit():
    pkg = make_package()
    _mut_r09(pkg)
    found = run_rule("R09", pkg)
    assert len(found) == 2
    assert {f.part_id for f in found} == {P01}
    assert any(f.expected == "(30.000, 30.000)" for f in found)


def test_r10_depth_mismatch_and_breakthrough_both_reported():
    pkg = make_package()
    _mut_r10_breakthrough(pkg)
    msgs = [f.message for f in run_rule("R10", pkg)]
    assert any("breakthrough" in m for m in msgs)
    assert any("differs from drawn" in m for m in msgs)


# ---------------------------------------------------------------- engine behaviour


def test_single_mode_runs_only_single_file_rules():
    res = run_checks(make_package(), make_library(), Config(), mode="single")
    assert res.mode == "single"
    assert res.rules_run == ["R04", "R05", "R06", "R12", "R13"]
    assert res.passed is True


def test_single_mode_excludes_cross_file_rules():
    pkg = make_package()
    _mut_r08(pkg)  # caught only by R08, a cross-file rule
    _mut_r01(pkg)  # caught only by R01, a cross-file rule
    res = run_checks(pkg, make_library(), Config(), mode="single")
    assert all(f.rule_id not in {"R01", "R08"} for f in res.findings)
    assert res.passed is True


def test_single_mode_still_catches_single_file_violation():
    pkg = make_package()
    _mut_r05(pkg)
    res = run_checks(pkg, make_library(), Config(), mode="single")
    assert {f.rule_id for f in res.findings} == {"R05"}
    assert res.passed is False


def test_invalid_mode_rejected():
    with pytest.raises(ValueError):
        run_checks(make_package(), make_library(), Config(), mode="bogus")


def test_crashing_rule_becomes_block_finding(monkeypatch):
    spec = next(s for s in RULES if s.rule_id == "R01")

    def boom(pkg, library, cfg):
        raise KeyError("malformed")

    monkeypatch.setattr(spec, "func", boom)
    res = run_checks(make_package(), make_library(), Config())
    crash = [f for f in res.findings if f.rule_id == "R01"]
    assert len(crash) == 1
    assert crash[0].severity == "block"
    assert crash[0].message.startswith("rule error:")
    assert res.passed is False
    assert "R14" in res.rules_run  # other rules still ran


def test_thresholds_come_from_config():
    pkg = make_package()
    _mut_r01(pkg)  # 30 mm off
    assert run_rule("R01", pkg)
    # With a 50 mm tolerance the 30 mm deviation is inside tolerance but above the 25 mm warning
    # threshold, so it is a warning and never a block.
    loose = run_rule("R01", pkg, Config(dim_tol_mm=50.0))
    assert [f.severity for f in loose] == ["warn"]
    assert run_rule("R01", pkg, Config(dim_tol_mm=50.0, warn_fraction=1.0)) == []


def test_default_config_matches_spec():
    cfg = load_config()
    assert cfg.dim_tol_mm == 0.5
    assert cfg.hole_pos_tol_mm == 0.3
    assert cfg.depth_tol_mm == 0.2
    assert cfg.toolpath_tol_mm == 0.5
    assert cfg.spoilboard_allowance_mm == 1.0
    assert cfg.warn_fraction == 0.5
    assert cfg.layer_aliases == {"OUTLINE": ["PROFILE", "CUT_OUTER"], "DRILL_": ["BORE_"],
                                 "EDGE_": ["EDGEBAND_"]}


def test_rule_registry_order_and_single_classification():
    assert [s.rule_id for s in engine.RULES] == [f"R{n:02d}" for n in range(1, 16)]
    singles = {s.rule_id for s in RULES if s.is_single}
    assert singles == {"R04", "R05", "R06", "R12", "R13"}


# ---------------------------------------------------------------- R15 edging agreement


def test_r15_reordered_and_padded_tokens_are_clean():
    pkg = make_package()
    pkg.bom[0].edging = "L2:ABS1 ; L1:ABS1"  # same edges, other order and whitespace
    pkg.drawings[P01].edging = "  L1:ABS1;L2:ABS1;"
    assert run_rule("R15", pkg) == []


def test_r15_empty_edging_on_both_sides_is_clean():
    pkg = make_package()
    pkg.bom[1].edging = ""
    pkg.drawings[P02].edging = ""
    assert run_rule("R15", pkg) == []


def test_r15_wrong_code_reports_edge_with_both_codes():
    pkg = make_package()
    _mut_r15(pkg)
    found = run_rule("R15", pkg)
    assert len(found) == 1
    f = found[0]
    assert f.part_id == P01
    assert f.feature == "edge:L1"
    assert f.expected == "ABS2" and f.actual == "ABS1"
    assert "L1" in f.message and "ABS1" in f.message and "ABS2" in f.message
    assert f.severity == "block"
    assert f.files == ["dxf", "bom"]


def test_r15_one_finding_per_differing_edge():
    pkg = make_package()
    pkg.bom[0].edging = "L1:ABS2;L2:ABS2"  # both long edges differ
    found = run_rule("R15", pkg)
    assert [f.feature for f in found] == ["edge:L1", "edge:L2"]


def test_r15_edge_banded_in_drawing_but_not_bom():
    pkg = make_package()
    pkg.bom[0].edging = "L1:ABS1"  # BOM forgot L2
    found = run_rule("R15", pkg)
    assert len(found) == 1
    assert found[0].feature == "edge:L2"
    assert found[0].expected == "none"
    assert found[0].actual == "ABS1"


def test_r15_edge_banded_in_bom_but_not_drawing_fails_run():
    pkg = make_package()
    pkg.drawings[P02].edging = ""  # BOM says L1:ABS2, drawing has no banding
    res = run_checks(pkg, make_library(), Config())
    assert res.passed is False
    assert [(f.rule_id, f.feature) for f in res.findings] == [("R15", "edge:L1")]


def test_r15_skips_parts_missing_from_either_view():
    pkg = make_package()
    pkg.bom = [row for row in pkg.bom if row.part_id != P01]
    assert run_rule("R15", pkg) == []


# ---------------------------------------------------------------- warning tier


@pytest.mark.parametrize("drawn_length,expected", [
    (600.2, []),                 # 0.2 mm: below 0.25 mm warning threshold, no finding
    (600.25, []),                # exactly at the threshold is not above it
    (600.4, ["warn"]),           # between threshold and tolerance
    (600.5, ["warn"]),           # exactly at tolerance is still inside it
    (600.6, ["block"]),         # above tolerance
])
def test_r01_warning_tier_boundaries(drawn_length, expected):
    pkg = make_package()
    pkg.drawings[P01].length_mm = drawn_length
    found = run_rule("R01", pkg)
    assert [f.severity for f in found] == expected


def test_r01_warning_does_not_fail_job_but_block_does():
    pkg = make_package()
    pkg.drawings[P01].length_mm = 600.4
    res = run_checks(pkg, make_library(), Config())
    assert [f.severity for f in res.findings] == ["warn"]
    assert res.passed is True

    pkg.drawings[P01].length_mm = 600.6
    res = run_checks(pkg, make_library(), Config())
    assert res.passed is False


def test_r01_warn_message_and_feature():
    pkg = make_package()
    pkg.drawings[P01].width_mm = 300.4
    (f,) = run_rule("R01", pkg)
    assert f.severity == "warn"
    assert f.feature == "dim:width"
    assert "within tolerance but above warning threshold" in f.message


def test_r01_block_reports_each_dimension_separately():
    pkg = make_package()
    pkg.drawings[P01].length_mm = 601
    pkg.drawings[P01].width_mm = 300.4
    found = run_rule("R01", pkg)
    assert {(f.feature, f.severity) for f in found} == {("dim:length", "block"), ("dim:width", "warn")}


@pytest.mark.parametrize("offset,expected", [
    (0.1, []),                       # 0.1 mm: below 0.15 mm warning threshold
    (0.2, ["warn"]),                 # between threshold and tolerance
    (0.4, ["block", "block"]),       # beyond tolerance: hole and hit both unmatched
])
def test_r09_warning_tier_boundaries(offset, expected):
    pkg = make_package()
    pkg.programs[P01].blocks[1].drills[0].x += offset  # hole at x=30
    found = run_rule("R09", pkg)
    assert [f.severity for f in found] == expected


def test_r09_warning_passes_job():
    pkg = make_package()
    pkg.programs[P01].blocks[1].drills[0].x += 0.2
    res = run_checks(pkg, make_library(), Config())
    assert [(f.rule_id, f.severity) for f in res.findings] == [("R09", "warn")]
    assert res.passed is True
    assert res.findings[0].feature == "hole@(30.0,30.0)"


# ---------------------------------------------------------------- feature locators


def test_r09_features_use_drawing_hole_and_unmatched_hit_position():
    pkg = make_package()
    _mut_r09(pkg)  # drill at (30,30) moved to (32,30)
    found = run_rule("R09", pkg)
    features = {f.feature for f in found}
    assert features == {"hole@(30.0,30.0)", "hole@(32.0,30.0)"}
    hole_finding = next(f for f in found if "no drill hit" in f.message)
    assert hole_finding.feature == "hole@(30.0,30.0)"
    hit_finding = next(f for f in found if "matches no drawing hole" in f.message)
    assert hit_finding.feature == "hole@(32.0,30.0)"


def test_r10_depth_and_breakthrough_features_use_drawing_hole():
    pkg = make_package()
    _mut_r10_depth(pkg)
    (f,) = run_rule("R10", pkg)
    assert f.feature == "hole@(30.0,30.0)"

    pkg = make_package()
    _mut_r10_breakthrough(pkg)
    feats = {f.feature for f in run_rule("R10", pkg)}
    assert feats == {"hole@(30.0,30.0)"}


def test_r11_feature_names_the_mis_drilled_hole():
    pkg = make_package()
    _mut_r11(pkg)  # 5 mm hole at (30,30) drilled with the 8 mm drill
    (f,) = run_rule("R11", pkg)
    assert f.feature == "hole@(30.0,30.0)"
    assert f.expected == "5 mm" and f.actual == "8 mm"


def test_r11_missing_tool_still_carries_a_locator():
    pkg = make_package()
    _mut_r11_missing(pkg)
    (f,) = run_rule("R11", pkg)
    assert f.feature == "hole@(30.0,30.0)"


def test_r14_and_r02_leave_feature_unset():
    pkg = make_package()
    _mut_r14(pkg)
    (f,) = run_rule("R14", pkg)
    assert f.feature is None
