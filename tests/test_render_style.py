import ezdxf
import matplotlib.image as mpimg
import pytest

from release_gate.dashboard.render import markers_from_findings, render_part_png
from release_gate.models import Finding


@pytest.fixture
def styled_dxf(tmp_path):
    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    msp = doc.modelspace()
    doc.layers.add("OUTLINE")
    doc.layers.add("DRILL_D5_Z12")
    doc.layers.add("EDGE_L1")
    msp.add_lwpolyline([(0, 0), (600, 0), (600, 300), (0, 300)], close=True, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((96, 37), radius=2.5, dxfattribs={"layer": "DRILL_D5_Z12"})
    msp.add_line((0, 0), (600, 0), dxfattribs={"layer": "EDGE_L1"})
    path = tmp_path / "J001-P01.dxf"
    doc.saveas(path)
    return str(path)


def _pixels(png: bytes, tmp_path):
    path = tmp_path / "out.png"
    path.write_bytes(png)
    return mpimg.imread(str(path))[..., :3]


def test_feature_hole_locator_is_preferred_over_text():
    f = Finding(job_id="J001", part_id="J001-P01", rule_id="R09", rule_name="drill_positions_match",
                message="Hole at (1.0, 2.0) has no drill hit", feature="hole@(96.0,37.0)")
    assert markers_from_findings([f]) == [(96.0, 37.0)]


def test_text_parsing_still_used_without_hole_feature():
    f = Finding(job_id="J001", part_id="J001-P01", rule_id="R01", rule_name="x",
                message="at (32.0, 37.0)", feature="edge:L2")
    assert markers_from_findings([f]) == [(32.0, 37.0)]


def test_render_is_light_background_with_orange_edge_band(styled_dxf, tmp_path):
    rgb = _pixels(render_part_png(styled_dxf), tmp_path)
    # Corner pixels are the white background.
    assert rgb[0, 0].min() > 0.95 and rgb[-1, -1].min() > 0.95
    # Some pixels are orange (edge band) and some are dark (outline/holes).
    orange = (rgb[..., 0] > 0.8) & (rgb[..., 1] > 0.3) & (rgb[..., 1] < 0.7) & (rgb[..., 2] < 0.3)
    dark = rgb.max(axis=2) < 0.3
    assert orange.any()
    assert dark.any()


def test_render_with_hole_marker_keeps_signature(styled_dxf):
    png = render_part_png(styled_dxf, markers=[(96.0, 37.0)])
    assert png.startswith(b"\x89PNG")
