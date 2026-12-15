import csv
import re

import ezdxf
import pytest

from release_gate.generator.cabinet import generate_job
from release_gate.generator.writers import render_gcode, write_job
from release_gate.library import load_library
from release_gate.models import JobPackage, Program

LIB = load_library()


@pytest.fixture
def pkg() -> JobPackage:
    return generate_job("J001", 11, LIB)


def test_write_default_creates_expected_files(tmp_path, pkg):
    write_job(pkg, str(tmp_path))
    assert (tmp_path / "bom.csv").is_file()
    for pid in pkg.drawings:
        assert (tmp_path / "drawings" / f"{pid}.dxf").is_file()
        assert (tmp_path / "gcode" / f"{pid}.nc").is_file()
    assert not (tmp_path / "manifest.json").exists()


def test_bom_csv_header_and_rows(tmp_path, pkg):
    write_job(pkg, str(tmp_path))
    with open(tmp_path / "bom.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0].keys()) == [
        "part_id", "description", "material", "length_mm", "width_mm", "thickness_mm",
        "quantity", "edging", "grain", "revision",
    ]
    assert [r["part_id"] for r in rows] == [b.part_id for b in pkg.bom]
    first = pkg.bom[0]
    assert float(rows[0]["length_mm"]) == first.length_mm


def test_bom_writes_duplicate_rows_as_stored(tmp_path, pkg):
    dup = pkg.bom[0].model_copy()
    pkg.bom.append(dup)
    write_job(pkg, str(tmp_path))
    with open(tmp_path / "bom.csv", newline="", encoding="utf-8") as fh:
        ids = [r["part_id"] for r in csv.DictReader(fh)]
    assert ids.count(dup.part_id) == 2


def test_dxf_reopens_with_expected_contents(tmp_path, pkg):
    write_job(pkg, str(tmp_path))
    for pid, dp in pkg.drawings.items():
        doc = ezdxf.readfile(str(tmp_path / "drawings" / f"{pid}.dxf"))
        assert doc.header["$INSUNITS"] == 4
        cv = {k: v for k, v in doc.header.custom_vars}
        assert cv["PART_ID"] == pid
        assert cv["REVISION"] == dp.revision
        assert cv["QUANTITY"] == str(dp.quantity)
        assert cv["JOB_ID"] == pkg.job_id
        msp = doc.modelspace()
        outlines = [e for e in msp if e.dxf.layer == "OUTLINE"]
        assert len(outlines) == 1 and outlines[0].dxftype() == "LWPOLYLINE"
        pts = list(outlines[0].get_points("xy"))[:4]
        assert pts == [(0, 0), (dp.length_mm, 0), (dp.length_mm, dp.width_mm), (0, dp.width_mm)]
        assert outlines[0].is_closed
        circles = [e for e in msp if e.dxftype() == "CIRCLE"]
        assert len(circles) == len(dp.holes)
        for c in circles:
            assert re.fullmatch(r"DRILL_D\d+(\.\d+)?_Z\d+(\.\d+)?", c.dxf.layer)
        grains = [e for e in msp if e.dxf.layer == "GRAIN"]
        assert len(grains) == (0 if dp.grain_angle_deg is None else 1)


def test_dxf_layer_names_match_spec_examples(tmp_path, pkg):
    write_job(pkg, str(tmp_path))
    layers = set()
    for pid in pkg.drawings:
        doc = ezdxf.readfile(str(tmp_path / "drawings" / f"{pid}.dxf"))
        layers |= {e.dxf.layer for e in doc.modelspace() if e.dxftype() == "CIRCLE"}
    assert {"DRILL_D5_Z12", "DRILL_D35_Z13", "DRILL_D8_Z12"} & layers


def test_alias_layer_style_uses_profile_and_bore(tmp_path, pkg):
    write_job(pkg, str(tmp_path), layer_style="alias")
    doc = ezdxf.readfile(str(tmp_path / "drawings" / "J001-P01.dxf"))
    layers = {e.dxf.layer for e in doc.modelspace()}
    assert "PROFILE" in layers and "OUTLINE" not in layers
    circle_layers = {e.dxf.layer for e in doc.modelspace() if e.dxftype() == "CIRCLE"}
    assert all(name.startswith("BORE_") for name in circle_layers)


def test_gcode_header_and_structure(tmp_path, pkg):
    write_job(pkg, str(tmp_path))
    pid = next(p for p in pkg.drawings if pkg.drawings[p].holes)
    text = (tmp_path / "gcode" / f"{pid}.nc").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "(JOB J001)"
    assert lines[1] == f"(PART {pid})"
    assert lines[2] == f"(REV {pkg.programs[pid].revision})"
    assert lines[3] == f"(MATERIAL {pkg.programs[pid].material})"
    assert lines[4] == "G21 G90"
    assert lines[5] == "T1 M6"
    assert lines[6] == "S18000 M3"
    assert lines[7] == "G0 Z20.000"
    assert lines[-1] == "M30"
    assert "G80" in lines and "G0 Z20.000" in lines
    assert any(l.startswith("T5 M6") or l.startswith("T8 M6") or l.startswith("T35 M6") for l in lines)
    assert "G1 X0.000 Y-4.000 Z-18.500 F2000" in lines


def test_gcode_has_g3_arcs_and_modal_g81(tmp_path, pkg):
    write_job(pkg, str(tmp_path))
    for pid in pkg.programs:
        text = (tmp_path / "gcode" / f"{pid}.nc").read_text(encoding="utf-8")
        assert len(re.findall(r"^G3 X", text, flags=re.M)) == 4
        assert re.search(r"^G1 X[-\d.]+ Y[-\d.]+ Z-\d+\.500 F2000$", text, flags=re.M)
        g81 = re.findall(r"^G81 .*$", text, flags=re.M)
        if g81:
            assert all(re.fullmatch(r"G81 X-?\d+\.\d{3} Y-?\d+\.\d{3} Z-\d+\.\d{3} R5\.000 F\d+", l) for l in g81)
        repeats = re.findall(r"^X-?\d+\.\d{3} Y-?\d+\.\d{3}$", text, flags=re.M)
        hits = sum(len(b.drills) for b in pkg.programs[pid].blocks)
        assert len(g81) + len(repeats) == hits  # every hit is a G81 line or a modal X/Y repeat


def test_inch_program_written_with_g20_and_unconverted_numbers():
    pkg = generate_job("J001", 5, LIB)
    pid = next(iter(pkg.programs))
    prog = pkg.programs[pid]
    prog.units_declared = "inch"
    text = render_gcode(prog)
    assert "G20 G90" in text and "G21" not in text
    first_cut = next(m for m in prog.blocks[0].moves if m.code == "G1" and m.feed == 6000)
    assert f"X{first_cut.x:.3f}" in text


def test_writer_serialises_program_without_material_header(tmp_path, pkg):
    pid = next(iter(pkg.programs))
    prog: Program = pkg.programs[pid].model_copy(update={"material": None})
    pkg.programs[pid] = prog
    write_job(pkg, str(tmp_path))
    assert "(MATERIAL" not in (tmp_path / "gcode" / f"{pid}.nc").read_text(encoding="utf-8")


def test_part_in_bom_without_drawing_has_no_dxf(tmp_path, pkg):
    pid = next(iter(pkg.drawings))
    del pkg.drawings[pid]
    write_job(pkg, str(tmp_path))
    assert not (tmp_path / "drawings" / f"{pid}.dxf").exists()
    assert (tmp_path / "gcode" / f"{pid}.nc").exists()


def test_invalid_layer_style_rejected(tmp_path, pkg):
    with pytest.raises(ValueError):
        write_job(pkg, str(tmp_path), layer_style="weird")


@pytest.mark.parametrize("layer_style,prefix", [("default", "EDGE_"), ("alias", "EDGEBAND_")])
def test_edge_lines_written_on_outline_edges(tmp_path, pkg, layer_style, prefix):
    write_job(pkg, str(tmp_path), layer_style=layer_style)
    for pid, dp in pkg.drawings.items():
        doc = ezdxf.readfile(str(tmp_path / "drawings" / f"{pid}.dxf"))
        lines = [e for e in doc.modelspace() if e.dxftype() == "LINE" and e.dxf.layer.startswith(prefix)]
        assert len(lines) == len([t for t in dp.edging.split(";") if t])
        L, W = dp.length_mm, dp.width_mm
        for e in lines:
            on_edge = (
                (e.dxf.start.y == 0 and e.dxf.end.y == 0) or (e.dxf.start.y == W and e.dxf.end.y == W)
                or (e.dxf.start.x == 0 and e.dxf.end.x == 0) or (e.dxf.start.x == L and e.dxf.end.x == L)
            )
            assert on_edge
            assert e.dxf.layer[len(prefix):] in LIB.edge_bands


def test_bom_writes_edging_as_stored(tmp_path, pkg):
    pkg.bom[0] = pkg.bom[0].model_copy(update={"edging": "W2:ABS2;L1:ABS1"})
    write_job(pkg, str(tmp_path))
    with open(tmp_path / "bom.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["edging"] == "W2:ABS2;L1:ABS1"
