from pathlib import Path

from release_gate.library import load_library


def test_default_library_matches_spec():
    lib = load_library()
    assert set(lib.materials) >= {"MFC18-WHT", "MFC18-OAK", "MDF18", "MDF12", "PLY15-BIR", "HDF3"}
    assert lib.materials["MFC18-WHT"].thickness_mm == 18
    assert lib.materials["MFC18-WHT"].sheet_length_mm == 2800
    assert lib.materials["MFC18-WHT"].sheet_width_mm == 2070
    assert lib.materials["MFC18-WHT"].grained is False
    assert lib.materials["MFC18-OAK"].grained is True
    assert lib.materials["HDF3"].thickness_mm == 3
    assert lib.materials["PLY15-BIR"].thickness_mm == 15


def test_default_tools_and_machine():
    lib = load_library()
    assert lib.tools[1].kind == "router" and lib.tools[1].diameter_mm == 8
    assert (lib.tools[1].max_feed_mm_min, lib.tools[1].max_depth_mm) == (9000, 30)
    assert (lib.tools[2].diameter_mm, lib.tools[2].max_feed_mm_min) == (12, 9000)
    assert (lib.tools[5].kind, lib.tools[5].diameter_mm, lib.tools[5].max_depth_mm) == ("drill", 5, 35)
    assert (lib.tools[8].diameter_mm, lib.tools[8].max_feed_mm_min) == (8, 3000)
    assert (lib.tools[35].diameter_mm, lib.tools[35].max_feed_mm_min, lib.tools[35].max_depth_mm) == (35, 2000, 14)
    assert lib.tools[10].diameter_mm == 10
    assert (lib.machine.bed_x_mm, lib.machine.bed_y_mm) == (3100, 1600)
    assert lib.machine.max_z_depth_mm == 40
    assert lib.machine.safe_z_mm == 20
    assert set(lib.edge_bands) == {"ABS1", "ABS2", "PVC05"}


def test_load_from_explicit_path(tmp_path: Path):
    yaml_path = tmp_path / "lib.yaml"
    yaml_path.write_text(
        "materials:\n"
        "  X18: {name: x, thickness_mm: 18, sheet_length_mm: 2440, sheet_width_mm: 1220, grained: false}\n"
        "tools:\n"
        "  1: {kind: router, diameter_mm: 8, max_feed_mm_min: 9000, max_depth_mm: 30}\n"
        "machine: {name: m, bed_x_mm: 1000, bed_y_mm: 1000, max_z_depth_mm: 40, safe_z_mm: 20}\n"
        "edge_bands: [E1]\n",
        encoding="utf-8",
    )
    lib = load_library(str(yaml_path))
    assert list(lib.materials) == ["X18"]
    assert lib.materials["X18"].code == "X18"
    assert lib.tools[1].tool_no == 1
    assert lib.edge_bands == ["E1"]
