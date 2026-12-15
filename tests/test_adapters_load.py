import hashlib

import ezdxf
import pytest

from release_gate.adapters import load_job
from release_gate.models import JobPackage


def _dxf(path, part_id, length, width, layer="OUTLINE", holes=()):
    doc = ezdxf.new("R2010")
    doc.header.custom_vars.append("PART_ID", part_id)
    doc.header.custom_vars.append("REVISION", "A")
    doc.header.custom_vars.append("QUANTITY", "1")
    doc.header.custom_vars.append("JOB_ID", "J009")
    doc.layers.add(layer)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (length, 0), (length, width), (0, width)], close=True,
                       dxfattribs={"layer": layer})
    for x, y in holes:
        doc.layers.add("DRILL_D5_Z12")
        msp.add_circle((x, y), 2.5, dxfattribs={"layer": "DRILL_D5_Z12"})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)


NC = """(JOB J009)
(PART J009-P01)
(REV A)
(MATERIAL MFC18-WHT)
G21 G90
T1 M6
G0 Z20.000
G0 X0.000 Y0.000
G1 Z-18.500 F2000
G1 X700.000 Y0.000 F6000
M30
"""


@pytest.fixture
def job(tmp_path):
    root = tmp_path / "J009"
    _dxf(root / "drawings" / "J009-P01.dxf", "J009-P01", 700.0, 300.0, holes=[(10.0, 10.0)])
    # second file claims the same part id; sorted after the first, so it must lose
    _dxf(root / "drawings" / "z-dup.dxf", "J009-P01", 999.0, 300.0)
    _dxf(root / "drawings" / "J009-P02.dxf", "J009-P02", 500.0, 200.0, layer="PROFILE")
    (root / "gcode").mkdir()
    (root / "gcode" / "J009-P01.nc").write_text(NC, encoding="utf-8")
    (root / "gcode" / "z-dup.nc").write_text(NC.replace("G1 X700.000", "G1 X999.000"), encoding="utf-8")
    (root / "bom.csv").write_text(
        "part_id,description,material,length_mm,width_mm,thickness_mm,quantity,edging,grain,revision\n"
        "J009-P01,Side,MFC18-WHT,700,300,18,1,,N,A\n"
        "J009-P02,Shelf,MFC18-WHT,500,200,18,1,,N,A\n",
        encoding="utf-8",
    )
    (root / "manifest.json").write_text('{"job_id": "J009", "category": "fault"}', encoding="utf-8")
    return root


def test_load_job_builds_package(job):
    pkg = load_job(str(job))
    assert isinstance(pkg, JobPackage)
    assert pkg.job_id == "J009"
    assert sorted(pkg.drawings) == ["J009-P01", "J009-P02"]
    assert pkg.drawings["J009-P01"].length_mm == pytest.approx(700.0)
    assert pkg.drawings["J009-P01"].source_file == "drawings/J009-P01.dxf"
    assert pkg.drawings["J009-P02"].layers == ["PROFILE"]
    assert [r.part_id for r in pkg.bom] == ["J009-P01", "J009-P02"]
    assert sorted(pkg.programs) == ["J009-P01"]
    assert pkg.programs["J009-P01"].blocks[0].moves[-1].x == pytest.approx(700.0)
    assert pkg.programs["J009-P01"].job_id == "J009"


def test_file_hashes_cover_every_read_file_and_not_manifest(job):
    pkg = load_job(str(job))
    expected = {
        "drawings/J009-P01.dxf",
        "drawings/z-dup.dxf",
        "drawings/J009-P02.dxf",
        "gcode/J009-P01.nc",
        "gcode/z-dup.nc",
        "bom.csv",
    }
    assert set(pkg.file_hashes) == expected
    assert "manifest.json" not in pkg.file_hashes
    raw = (job / "bom.csv").read_bytes()
    assert pkg.file_hashes["bom.csv"] == hashlib.sha256(raw).hexdigest()


def test_manifest_content_is_never_used(job):
    (job / "manifest.json").write_text('{"job_id": "WRONG", "faults": [{"x": 1}]}', encoding="utf-8")
    pkg = load_job(str(job))
    assert pkg.job_id == "J009"
    assert not any("manifest" in k for k in pkg.file_hashes)


def test_missing_bom_and_gcode_are_tolerated(tmp_path):
    root = tmp_path / "J010"
    _dxf(root / "drawings" / "J010-P01.dxf", "J010-P01", 100.0, 50.0)
    pkg = load_job(str(root))
    assert pkg.bom == []
    assert pkg.programs == {}
    assert pkg.job_id == "J009"  # taken from the JOB_ID custom variable
    assert set(pkg.file_hashes) == {"drawings/J010-P01.dxf"}


def test_nonexistent_job_dir_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_job(str(tmp_path / "no-such-job"))


def test_empty_existing_dir_loads_with_no_parts(tmp_path):
    pkg = load_job(str(tmp_path))
    assert pkg.drawings == {} and pkg.bom == [] and pkg.programs == {}
