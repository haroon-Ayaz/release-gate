import pytest

from release_gate.adapters.bom_adapter import read_bom

# Columns deliberately in a different order from SPEC; read by name.
REORDERED = """revision,grain,edging,quantity,thickness_mm,width_mm,length_mm,material,description,part_id
A,L,"L1:ABS1;L2:ABS1",1,18,300.0,700.5,MFC18-WHT,Side left,J001-P01
B,N,,2,18,600,720,MFC18-WHT,Shelf,J001-P02
A,W,,1,3,400,600,HDF3,Back,J001-P03
B,N,,2,18,600,720,MFC18-WHT,Shelf,J001-P02
"""


def test_reads_by_column_name_and_keeps_order_and_duplicates(tmp_path):
    p = tmp_path / "bom.csv"
    p.write_text(REORDERED, encoding="utf-8")
    rows = read_bom(p)
    assert [r.part_id for r in rows] == ["J001-P01", "J001-P02", "J001-P03", "J001-P02"]
    side = rows[0]
    assert side.length_mm == pytest.approx(700.5)
    assert side.width_mm == pytest.approx(300.0)
    assert side.thickness_mm == pytest.approx(18.0)
    assert side.quantity == 1
    assert side.edging == "L1:ABS1;L2:ABS1"
    assert side.grain == "L"
    assert side.revision == "A"
    assert rows[1].edging == ""
    assert rows[1].description == "Shelf"
    assert rows[2].material == "HDF3"
    assert rows[2].grain == "W"


def test_missing_column_is_rejected(tmp_path):
    p = tmp_path / "bom.csv"
    p.write_text("part_id,length_mm\nJ001-P01,700\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing columns"):
        read_bom(p)


def test_bad_grain_is_rejected(tmp_path):
    header = "part_id,description,material,length_mm,width_mm,thickness_mm,quantity,edging,grain,revision\n"
    p = tmp_path / "bom.csv"
    p.write_text(header + "J001-P01,x,MFC18-WHT,700,300,18,1,,X,A\n", encoding="utf-8")
    with pytest.raises(ValueError, match="grain"):
        read_bom(p)
