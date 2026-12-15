import ezdxf
import pytest

from release_gate.adapters.dxf_adapter import read_drawing


def _make_dxf(path, *, outline_layer="OUTLINE", length=700.0, width=300.0, grain=None,
              holes=(), part_id="J001-P01", revision="B", quantity=2, job_id="J001"):
    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    doc.header["$INSUNITS"] = 4
    cv = doc.header.custom_vars
    cv.append("PART_ID", part_id)
    cv.append("REVISION", revision)
    cv.append("QUANTITY", str(quantity))
    cv.append("JOB_ID", job_id)
    doc.layers.add(outline_layer)
    doc.layers.add("GRAIN")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (length, 0), (length, width), (0, width)],
                       close=True, dxfattribs={"layer": outline_layer})
    for layer, x, y, r in holes:
        doc.layers.add(layer)
        msp.add_circle((x, y), r, dxfattribs={"layer": layer})
    if grain is not None:
        ang = grain
        import math
        msp.add_line((0, 0), (100 * math.cos(math.radians(ang)), 100 * math.sin(math.radians(ang))),
                     dxfattribs={"layer": "GRAIN"})
    doc.saveas(path)
    return path


def test_outline_holes_grain_and_custom_vars(tmp_path):
    p = _make_dxf(
        tmp_path / "J001-P01.dxf",
        grain=90,
        holes=[("DRILL_D8_Z12.5", 32.0, 37.0, 4.0), ("DRILL_D5_Z12", 64.0, 37.0, 2.5)],
    )
    part, job_id = read_drawing(p, source_file="drawings/J001-P01.dxf")
    assert part.part_id == "J001-P01"
    assert part.revision == "B"
    assert part.quantity == 2
    assert job_id == "J001"
    assert part.length_mm == pytest.approx(700.0)
    assert part.width_mm == pytest.approx(300.0)
    assert part.grain_angle_deg == pytest.approx(90.0)
    assert part.source_file == "drawings/J001-P01.dxf"
    assert {(h.x, h.y, h.diameter_mm, h.depth_mm) for h in part.holes} == {
        (32.0, 37.0, 8.0, 12.5),
        (64.0, 37.0, 5.0, 12.0),
    }
    assert "OUTLINE" in part.layers and "GRAIN" in part.layers
    assert "DRILL_D8_Z12.5" in part.layers


def test_alias_layers_are_accepted(tmp_path):
    p = _make_dxf(
        tmp_path / "a.dxf",
        outline_layer="PROFILE",
        holes=[("BORE_D8_Z12.5", 10.0, 20.0, 4.0)],
    )
    part, _ = read_drawing(p)
    assert part.length_mm == pytest.approx(700.0)
    assert part.width_mm == pytest.approx(300.0)
    assert part.holes[0].diameter_mm == 8.0
    assert part.holes[0].depth_mm == 12.5
    assert part.grain_angle_deg is None


def test_cut_outer_alias(tmp_path):
    p = _make_dxf(tmp_path / "c.dxf", outline_layer="CUT_OUTER")
    part, _ = read_drawing(p)
    assert part.length_mm == pytest.approx(700.0)


def test_grain_angle_normalised_into_0_180(tmp_path):
    doc = ezdxf.new("R2010")
    doc.header.custom_vars.append("PART_ID", "J001-P02")
    msp = doc.modelspace()
    doc.layers.add("OUTLINE")
    doc.layers.add("GRAIN")
    msp.add_lwpolyline([(0, 0), (10, 0), (10, 5), (0, 5)], close=True, dxfattribs={"layer": "OUTLINE"})
    # direction (-1,-1) has atan2 = -135 deg; normalised it is 45
    msp.add_line((5, 5), (4, 4), dxfattribs={"layer": "GRAIN"})
    p = tmp_path / "g.dxf"
    doc.saveas(p)
    part, _ = read_drawing(p)
    assert part.grain_angle_deg == pytest.approx(45.0)


def test_drill_layer_without_depth_is_rejected(tmp_path):
    p = _make_dxf(tmp_path / "bad.dxf", holes=[("DRILL_D8", 10.0, 10.0, 4.0)])
    with pytest.raises(ValueError, match="DRILL_D8"):
        read_drawing(p)


def test_missing_part_id_is_rejected(tmp_path):
    doc = ezdxf.new("R2010")
    doc.layers.add("OUTLINE")
    doc.modelspace().add_lwpolyline([(0, 0), (1, 0), (1, 1), (0, 1)], close=True,
                                    dxfattribs={"layer": "OUTLINE"})
    p = tmp_path / "nopart.dxf"
    doc.saveas(p)
    with pytest.raises(ValueError, match="PART_ID"):
        read_drawing(p)
