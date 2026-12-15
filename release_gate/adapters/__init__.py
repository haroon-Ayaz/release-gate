"""Load a job folder into a JobPackage. manifest.json is never read."""
from __future__ import annotations

import hashlib
from pathlib import Path

from release_gate.adapters.bom_adapter import read_bom
from release_gate.adapters.dxf_adapter import read_drawing
from release_gate.adapters.gcode_adapter import parse_program
from release_gate.models import DrawingPart, JobPackage, Program

__all__ = ["load_job"]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_job(job_dir: str) -> JobPackage:
    root = Path(job_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"job directory not found: {job_dir}")
    file_hashes: dict[str, str] = {}

    def rel(path: Path) -> str:
        return path.relative_to(root).as_posix()

    # Drawings: keyed by PART_ID from file content; first claimant wins, all are hashed.
    drawings: dict[str, DrawingPart] = {}
    job_id: str | None = None
    for path in sorted(root.rglob("*.dxf")):
        data = path.read_bytes()
        file_hashes[rel(path)] = _sha256(data)
        part, file_job = read_drawing(path, source_file=rel(path))
        job_id = job_id or file_job
        drawings.setdefault(part.part_id, part)

    # BOM: optional file; missing means no rows (a rule will report the gap).
    bom = []
    bom_path = root / "bom.csv"
    if bom_path.is_file():
        file_hashes["bom.csv"] = _sha256(bom_path.read_bytes())
        bom = read_bom(bom_path)

    # Programs: keyed by PART header inside the file; first claimant wins.
    raw_programs: list[tuple[str, bytes]] = []
    for path in sorted(root.rglob("*.nc")):
        data = path.read_bytes()
        file_hashes[rel(path)] = _sha256(data)
        raw_programs.append((rel(path), data))

    if job_id is None:
        job_id = root.name
    programs: dict[str, Program] = {}
    for src, data in raw_programs:
        text = data.decode("utf-8", errors="replace")
        prog = parse_program(text, source_file=src, default_job_id=job_id)
        programs.setdefault(prog.part_id, prog)

    return JobPackage(
        job_id=job_id,
        drawings=drawings,
        bom=bom,
        programs=programs,
        file_hashes=file_hashes,
    )
