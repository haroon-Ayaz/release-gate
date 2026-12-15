import pytest

from release_gate.adapters.gcode_adapter import parse_program

MM_PROGRAM = """(JOB J001)
(PART J001-P01)
(REV A)
(MATERIAL MFC18-WHT)
G21 G90
T1 M6
S18000 M3
G0 Z20.000 (safe height)
G0 X-4.000 Y-4.000
G1 Z-18.500 F2000
G1 X704.000 Y-4.000 F6000
G3 X708.000 Y0.000 I4.000 J0.000
G1 X708.000 Y296.000
G0 Z20.000
T5 M6
G81 X32.000 Y37.000 Z-12.000 R5.000 F1500 (first hole)
X64.000 Y37.000
G80
G0 Z20.000
M30
"""

INCH_PROGRAM = """(JOB J002)
(PART J002-P01)
(REV B)
(MATERIAL MDF18)
G20 G90
T8 M6
G1 Z-0.5 F100
G1 X2.0 Y1.0 F100
G2 X3.0 Y2.0 I0.5 J0.25
G0 Z0.8
T5 M6
G81 X1.0 Y0.5 Z-0.5 R0.2 F100
X2.0
G80
M30
"""


def test_mm_program_headers_blocks_and_modal_state():
    prog = parse_program(MM_PROGRAM, source_file="gcode/J001-P01.nc", default_job_id="X")
    assert prog.part_id == "J001-P01"
    assert prog.job_id == "J001"
    assert prog.revision == "A"
    assert prog.material == "MFC18-WHT"
    assert prog.units_declared == "mm"
    assert prog.source_file == "gcode/J001-P01.nc"
    assert [b.tool_no for b in prog.blocks] == [1, 5]

    router = prog.blocks[0]
    codes = [m.code for m in router.moves]
    assert codes == ["G0", "G0", "G1", "G1", "G3", "G1", "G0"]
    # first move is the Z-only retract; X/Y carried from modal state (0,0 at start)
    assert (router.moves[0].x, router.moves[0].y, router.moves[0].z) == (0.0, 0.0, 20.0)
    plunge = router.moves[2]
    assert (plunge.x, plunge.y, plunge.z) == (-4.0, -4.0, -18.5)
    assert plunge.feed == 2000
    assert router.moves[3].feed == 6000
    arc = router.moves[4]
    assert (arc.x, arc.y, arc.z) == (708.0, 0.0, -18.5)
    assert (arc.i, arc.j) == (4.0, 0.0)
    assert arc.feed == 6000
    assert router.moves[5].i is None and router.moves[5].j is None


def test_g81_modal_repeat_and_depth_from_z_word():
    prog = parse_program(MM_PROGRAM, default_job_id="X")
    drill = prog.blocks[1]
    assert [(d.x, d.y) for d in drill.drills] == [(32.0, 37.0), (64.0, 37.0)]
    assert all(d.depth_mm == pytest.approx(12.0) for d in drill.drills)
    assert all(d.feed == 1500 for d in drill.drills)
    # after G80 the G0 Z20 is a move again, not a drill hit
    assert [m.code for m in drill.moves] == ["G0"]
    assert drill.moves[0].z == 20.0


def test_g20_converts_inches_to_mm():
    prog = parse_program(INCH_PROGRAM, default_job_id="X")
    assert prog.units_declared == "inch"
    assert prog.revision == "B"
    assert prog.material == "MDF18"
    cut = prog.blocks[0]
    assert cut.tool_no == 8
    plunge, edge, arc, _retract = cut.moves
    assert plunge.z == pytest.approx(-12.7)
    assert plunge.feed == pytest.approx(2540.0)
    assert (edge.x, edge.y) == pytest.approx((50.8, 25.4))
    assert (arc.x, arc.y) == pytest.approx((76.2, 50.8))
    assert (arc.i, arc.j) == pytest.approx((12.7, 6.35))
    drill = prog.blocks[1]
    assert drill.drills[0].depth_mm == pytest.approx(12.7)
    assert (drill.drills[0].x, drill.drills[0].y) == pytest.approx((25.4, 12.7))
    assert drill.drills[1].x == pytest.approx(50.8)
    assert drill.drills[1].y == pytest.approx(12.7)


def test_tolerant_parsing_of_spacing_case_and_stray_words():
    text = """(PART J003-P04)
(JOB J003)
(REV C)
(MATERIAL HDF3)
g21 g90 ; inline semicolon comment
t1 m6
m3 s9000
g1 x10 y 20.5 z-3 f1200 (unterminated comment is cut at line end
"""
    prog = parse_program(text, default_job_id="X")
    assert prog.part_id == "J003-P04"
    assert prog.job_id == "J003"
    move = prog.blocks[0].moves[0]
    assert (move.code, move.x, move.y, move.z, move.feed) == ("G1", 10.0, 20.5, -3.0, 1200.0)


def test_missing_part_header_is_rejected():
    with pytest.raises(ValueError, match="PART"):
        parse_program("(JOB J001)\nG21\nG0 Z20\n")
