import random

import pytest

from release_gate.faults.inject import FAULTS
from release_gate.generator.cabinet import generate_job
from release_gate.library import load_library


@pytest.fixture(scope="module")
def library():
    return load_library()


@pytest.mark.parametrize("seed", range(1, 31))
def test_stale_revision_on_generated_jobs(seed, library):
    pkg = generate_job("J001", seed, library)
    f = FAULTS["stale_revision"](pkg, random.Random(seed), library)
    pid = f.part_id
    views = {"dxf": pkg.drawings[pid].revision, "gcode": pkg.programs[pid].revision}
    bom_revs = {r.revision for r in pkg.bom if r.part_id == pid}
    assert len(bom_revs) == 1
    views["bom"] = bom_revs.pop()
    values = list(views.values())
    stale = [k for k, v in views.items() if values.count(v) == 1]
    assert len(stale) == 1, views
    assert f"(stale file: {stale[0]})" in f.detail
    assert f.expected_rules == ["R14"]
