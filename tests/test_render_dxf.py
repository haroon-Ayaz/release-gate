import ezdxf
import pytest

from release_gate.dashboard.render import markers_from_findings, render_part_png
from release_gate.models import Finding

PNG_MAGIC = b"\x89PNG"


@pytest.fixture
def dxf_path(tmp_path):
    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    doc.layers.add("OUTLINE")
    doc.layers.add("DRILL_D5_Z12")
    doc.layers.add("GRAIN")
    msp.add_lwpolyline([(0, 0), (600, 0), (600, 300), (0, 300)], close=True, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((32, 37), radius=2.5, dxfattribs={"layer": "DRILL_D5_Z12"})
    msp.add_line((100, 150), (200, 150), dxfattribs={"layer": "GRAIN"})
    path = tmp_path / "J001-P01.dxf"
    doc.saveas(path)
    return str(path)


def test_render_returns_png_bytes(dxf_path):
    png = render_part_png(dxf_path)
    assert isinstance(png, bytes)
    assert png.startswith(PNG_MAGIC)


def test_render_with_markers_returns_png(dxf_path):
    png = render_part_png(dxf_path, markers=[(32.0, 37.0), (600.0, 300.0)])
    assert png.startswith(PNG_MAGIC)


def test_render_skips_non_finite_markers(dxf_path):
    png = render_part_png(dxf_path, markers=[(float("nan"), 1.0)])
    assert png.startswith(PNG_MAGIC)


def test_markers_parsed_from_finding_text():
    f = Finding(job_id="J001", part_id="J001-P01", rule_id="R09", rule_name="drill_positions_match",
                message="Hole at (32.0, 37.0) has no drill hit", expected="(32.0, 37.0)",
                actual="(33.5, 37.0)")
    assert sorted(markers_from_findings([f])) == [(32.0, 37.0), (33.5, 37.0)]
    assert markers_from_findings([{"message": "no coordinates here"}]) == []
