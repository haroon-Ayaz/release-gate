"""Seeded evaluation corpus: clean, benign, single/multi-fault, held-out and hard-case probes.

build_corpus() writes one folder per job (E0001, E0002, ...) holding the usual job files
plus manifest.json (ground truth). The checker never reads manifest.json. Every random
choice comes from a seed derived from (corpus seed, job id, tag, attempt), so a rebuild
with the same seed produces the same bytes.

Composition counts are module-level constants so tests can shrink the corpus.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import shutil
from pathlib import Path

from release_gate.faults.inject import BENIGN, FAULTS, PROBES as INJECT_PROBES
from release_gate.faults.inject import held_out_any_twin_swap, held_out_twin_swap
from release_gate.generator.cabinet import generate_job
from release_gate.generator.writers import write_job
from release_gate.library import load_library
from release_gate.models import InjectedFault, JobPackage, Library, Manifest

CLEAN_COUNT = 120
BENIGN_PER_TYPE = 20
SINGLE_PER_FAULT = 20
MULTI_COUNT = 40            # alternating 2- and 3-fault jobs
HELD_OUT_COUNT = 30
HELD_OUT_ANY_COUNT = 30     # any twin pair, identical programs included (category held_out_any)
PROBE_PER_TYPE = 20
MAX_ATTEMPTS = 200          # generator/injector retries per job before giving up

INDEX_FILE = "corpus_index.json"
JOB_DIR_RE = re.compile(r"^E\d{4}$")

BENIGN_LAYER_STYLE = {"layer_aliases": "alias"}

# Hard-case probes: (fault_type, expected rules). Empty expected_rules = must PASS.
PROBE_TYPES: dict[str, list[str]] = {
    "moved_hole_inside_tol": [],
    "moved_hole_just_outside_tol": ["R09"],
    "stale_label_unchanged_content": ["R14"],
    "unit_error_plausible": ["R01"],
    # Known blind spot: a consistent 25.4x error in every view of one part. Nothing is expected to fire.
    "systemic_unit_error": [],
}


def _derive(seed: int, *parts: object) -> int:
    text = ":".join(str(p) for p in (seed, *parts))
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12], 16)


class _Stats:
    """Counts injector ValueErrors that forced a retry, per fault name."""

    def __init__(self) -> None:
        self.retries: dict[str, int] = {}

    def retry(self, name: str) -> None:
        self.retries[name] = self.retries.get(name, 0) + 1


def _pick(rng: random.Random, items: list):
    if not items:
        raise ValueError("no suitable target for this probe in the job")
    return items[rng.randrange(len(items))]


# ---------------------------------------------------------------- hard-case probes


def _probe_moved_hole(pkg: JobPackage, rng: random.Random, library: Library,
                      name: str, shift: float) -> InjectedFault:
    options = []
    for pid in sorted(pkg.programs):
        if pid not in pkg.drawings or not pkg.drawings[pid].holes:
            continue
        for block in pkg.programs[pid].blocks:
            for hit in block.drills:
                options.append((pid, hit))
    pid, hit = _pick(rng, options)
    sign = rng.choice([-1, 1])
    old_x = hit.x
    hit.x = round(hit.x + sign * shift, 3)
    return InjectedFault(
        fault_type=name,
        part_id=pid,
        expected_rules=list(PROBE_TYPES[name]),
        detail=f"drill hit at ({old_x:.3f},{hit.y:.3f}) moved in X by {sign * shift:+.1f} mm to {hit.x:.3f}",
    )


def _probe_moved_inside(pkg, rng, library):
    return _probe_moved_hole(pkg, rng, library, "moved_hole_inside_tol", 0.2)


def _probe_moved_outside(pkg, rng, library):
    return _probe_moved_hole(pkg, rng, library, "moved_hole_just_outside_tol", 0.4)


def _probe_stale_label(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    pid = _pick(rng, sorted(pkg.programs))
    prog = pkg.programs[pid]
    old = prog.revision
    new = chr(ord(old) + 1) if old < "F" else chr(ord(old) - 1)
    prog.revision = new
    return InjectedFault(
        fault_type="stale_label_unchanged_content",
        part_id=pid,
        expected_rules=list(PROBE_TYPES["stale_label_unchanged_content"]),
        detail=f"G-code REV {old} -> {new} for {pid}; geometry and all other content unchanged",
    )


def _probe_unit_plausible(pkg: JobPackage, rng: random.Random, library: Library) -> InjectedFault:
    row = _pick(rng, list(pkg.bom))
    old_l, old_w = row.length_mm, row.width_mm
    row.length_mm = round(old_l / 25.4, 1)
    row.width_mm = round(old_w / 25.4, 1)
    return InjectedFault(
        fault_type="unit_error_plausible",
        part_id=row.part_id,
        expected_rules=list(PROBE_TYPES["unit_error_plausible"]),
        detail=(f"BOM length {old_l:.1f} -> {row.length_mm:.1f}, width {old_w:.1f} -> "
                f"{row.width_mm:.1f} (values divided by 25.4 as if inches)"),
    )


PROBES = {
    "moved_hole_inside_tol": _probe_moved_inside,
    "moved_hole_just_outside_tol": _probe_moved_outside,
    "stale_label_unchanged_content": _probe_stale_label,
    "unit_error_plausible": _probe_unit_plausible,
    **INJECT_PROBES,
}


# ---------------------------------------------------------------- job builders


def _emit(root: Path, manifest: Manifest, pkg: JobPackage, layer_style: str = "default") -> None:
    job_dir = root / manifest.job_id
    write_job(pkg, str(job_dir), layer_style=layer_style)
    (job_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")


def _single_fault_job(job_id: str, seed: int, library: Library, name: str, fn, stats: _Stats):
    """Generate a job and inject one fault, regenerating with the next seed on ValueError."""
    for attempt in range(MAX_ATTEMPTS):
        gen_seed = _derive(seed, "gen", job_id, attempt)
        pkg = generate_job(job_id, gen_seed, library)
        rng = random.Random(_derive(seed, "inject", job_id, attempt))
        try:
            fault = fn(pkg, rng, library)
        except ValueError:
            stats.retry(name)
            continue
        return pkg, gen_seed, [fault]
    raise RuntimeError(f"could not inject {name} into {job_id} in {MAX_ATTEMPTS} attempts")


def _multi_fault_job(job_id: str, seed: int, library: Library, k: int, stats: _Stats):
    """Inject k faults of distinct types on distinct parts. Combos that fail are skipped."""
    names = sorted(FAULTS)
    for attempt in range(MAX_ATTEMPTS):
        gen_seed = _derive(seed, "gen", job_id, attempt)
        work = generate_job(job_id, gen_seed, library)
        rng = random.Random(_derive(seed, "multi", job_id, attempt))
        order = rng.sample(names, len(names))
        chosen: list[InjectedFault] = []
        used_parts: set[str] = set()
        for name in order:
            if len(chosen) == k:
                break
            candidate = work.model_copy(deep=True)
            try:
                fault = FAULTS[name](candidate, rng, library)
            except ValueError:
                stats.retry(name)
                continue
            if fault.part_id is None or fault.part_id in used_parts:
                continue
            used_parts.add(fault.part_id)
            chosen.append(fault)
            work = candidate
        if len(chosen) == k:
            return work, gen_seed, chosen
    raise RuntimeError(f"could not build a {k}-fault job for {job_id} in {MAX_ATTEMPTS} attempts")


# ---------------------------------------------------------------- entry point


def _clear_old(root: Path) -> None:
    if not root.is_dir():
        return
    for child in root.iterdir():
        if child.is_dir() and JOB_DIR_RE.match(child.name):
            shutil.rmtree(child)
    (root / INDEX_FILE).unlink(missing_ok=True)


def build_corpus(out_dir: str, seed: int = 2026) -> list[Manifest]:
    """Write every job folder plus corpus_index.json under out_dir. Returns the manifests."""
    library = load_library()
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    _clear_old(root)
    stats = _Stats()
    manifests: list[Manifest] = []
    counter = [0]

    def next_id() -> str:
        counter[0] += 1
        return f"E{counter[0]:04d}"

    def record(job_id, gen_seed, category, pkg, faults, benign=(), layer_style="default"):
        manifest = Manifest(
            job_id=job_id, seed=gen_seed, category=category,
            benign_variations=list(benign), faults=list(faults),
        )
        _emit(root, manifest, pkg, layer_style=layer_style)
        manifests.append(manifest)

    # clean
    for _ in range(CLEAN_COUNT):
        job_id = next_id()
        gen_seed = _derive(seed, "gen", job_id, 0)
        pkg = generate_job(job_id, gen_seed, library)
        record(job_id, gen_seed, "clean", pkg, [])

    # benign
    for name in sorted(BENIGN):
        for _ in range(BENIGN_PER_TYPE):
            job_id = next_id()
            gen_seed = _derive(seed, "gen", job_id, 0)
            pkg = generate_job(job_id, gen_seed, library)
            rng = random.Random(_derive(seed, "benign", job_id))
            desc = BENIGN[name](pkg, rng)
            record(job_id, gen_seed, "benign", pkg, [], benign=[desc],
                   layer_style=BENIGN_LAYER_STYLE.get(name, "default"))

    # single faults
    for name in sorted(FAULTS):
        for _ in range(SINGLE_PER_FAULT):
            job_id = next_id()
            pkg, gen_seed, faults = _single_fault_job(job_id, seed, library, name, FAULTS[name], stats)
            record(job_id, gen_seed, "fault", pkg, faults)

    # multi faults (2 and 3 faults alternating)
    for i in range(MULTI_COUNT):
        job_id = next_id()
        k = 2 if i % 2 == 0 else 3
        pkg, gen_seed, faults = _multi_fault_job(job_id, seed, library, k, stats)
        record(job_id, gen_seed, "multi_fault", pkg, faults)

    # held-out twin swap
    for _ in range(HELD_OUT_COUNT):
        job_id = next_id()
        pkg, gen_seed, faults = _single_fault_job(
            job_id, seed, library, "twin_swap", held_out_twin_swap, stats)
        record(job_id, gen_seed, "held_out", pkg, faults)

    # hard-case probes (reported separately from the headline metrics)
    for name in PROBE_TYPES:
        for _ in range(PROBE_PER_TYPE):
            job_id = next_id()
            pkg, gen_seed, faults = _single_fault_job(job_id, seed, library, name, PROBES[name], stats)
            record(job_id, gen_seed, "fault", pkg, faults)

    # held-out, any twin pair (identical programs allowed)
    for _ in range(HELD_OUT_ANY_COUNT):
        job_id = next_id()
        pkg, gen_seed, faults = _single_fault_job(
            job_id, seed, library, "twin_swap_any", held_out_any_twin_swap, stats)
        record(job_id, gen_seed, "held_out_any", pkg, faults)

    counts: dict[str, int] = {}
    for m in manifests:
        counts[m.category] = counts.get(m.category, 0) + 1
    index = {
        "seed": seed,
        "jobs": len(manifests),
        "counts_by_category": counts,
        "injector_retries": stats.retries,
    }
    (root / INDEX_FILE).write_text(json.dumps(index, indent=2), encoding="utf-8")
    return manifests
