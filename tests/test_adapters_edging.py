"""Edging: canonical strings, DXF EDGE_/EDGEBAND_ lines, and generate -> write -> load round trip."""
import ezdxf
import pytest

from release_gate.adapters import load_job
from release_gate.adapters.dxf_adapter import read_drawing
from release_gate.adapters.edging import (
    canonical_edging,
    edge_for_segment,
    format_edging,
    parse_edging,
)
from release_gate.generator.cabinet import generate_job
from release_gate.generator.writers import write_job
from release_gate.library import load_library

LIB = load_library()


def test_format_is_sorted_and_parse_is_order_insensitive():
    assert format_edging({"W2": "PVC05", "L1": "ABS1"}) == "L1:ABS1;W2:PVC05"
    assert format_edging({}) == ""
    assert parse_edging("W2:PVC05;L1:ABS1") == parse_edging("L1:ABS1;W2:PVC05")
    assert canonical_edging("W2:PVC05;L1:ABS1") == "L1:ABS1;W2:PVC05"


def test_malformed_edging_is_rejected():
    with pytest.raises(ValueError):
        parse_edging("L3:ABS1")
    with pytest.raises(ValueError):
        parse_edging("L1:ABS1;L1:ABS2")
    with pytest.raises(ValueError):
        parse_edging("L1")


@pytest.mark.parametrize("seg,name", [
    ((0, 0, 700, 0), "L1"), ((0, 300, 700, 300), "L2"),
    ((0, 0, 0, 300), "W1"), ((700, 0, 700, 300), "W2"),
    ((10, 10, 300, 10), None), ((0.3, 0, 0.3, 300), "W1"),
])
def test_edge_from_segment_position(seg, name):
    assert edge_for_segment(*seg, 700.0, 300.0) == name


@pytest.mark.parametrize("layer_style", ["default", "alias"])
@pytest.mark.parametrize("seed", range(8))
def test_edging_round_trip_generate_write_load(tmp_path, layer_style, seed):
    pkg = generate_job("J001", seed, LIB)
    write_job(pkg, str(tmp_path), layer_style=layer_style)
    loaded = load_job(str(tmp_path))
    for pid, dp in pkg.drawings.items():
        assert loaded.drawings[pid].edging == dp.edging
    for row in pkg.bom:
        loaded_row = next(r for r in loaded.bom if r.part_id == row.part_id)
        assert loaded_row.edging == row.edging


def test_edge_layers_sit_on_outline_and_use_prefix(tmp_path):
    pkg = generate_job("J001", 3, LIB)
    door = next(pid for pid, dp in pkg.drawings.items() if dp.edging.count(";") == 3)
    write_job(pkg, str(tmp_path), layer_style="alias")
    doc = ezdxf.readfile(str(tmp_path / "drawings" / f"{door}.dxf"))
    lines = [e for e in doc.modelspace() if e.dxftype() == "LINE" and e.dxf.layer.startswith("EDGEBAND_")]
    assert len(lines) == 4
    dp = pkg.drawings[door]
    found = {read_drawing(tmp_path / "drawings" / f"{door}.dxf")[0].edging}
    assert found == {dp.edging}
    for e in lines:
        assert edge_for_segment(e.dxf.start.x, e.dxf.start.y, e.dxf.end.x, e.dxf.end.y,
                                dp.length_mm, dp.width_mm) is not None


def test_default_style_uses_edge_prefix_and_alias_style_loads_too(tmp_path):
    doc = ezdxf.new("R2010")
    doc.header.custom_vars.append("PART_ID", "J001-P01")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (700, 0), (700, 300), (0, 300)], close=True,
                       dxfattribs={"layer": "OUTLINE"})
    msp.add_line((0, 0), (700, 0), dxfattribs={"layer": "EDGE_ABS1"})
    msp.add_line((0, 300), (700, 300), dxfattribs={"layer": "EDGEBAND_PVC05"})
    msp.add_line((5, 5), (50, 5), dxfattribs={"layer": "EDGE_ABS2"})   # not on an edge: ignored
    path = tmp_path / "e.dxf"
    doc.saveas(path)
    part, _ = read_drawing(path)
    assert part.edging == "L1:ABS1;L2:PVC05"
