"""Read bom.csv into BomRow objects, by column name (SPEC.md, bom.csv section)."""
from __future__ import annotations

import csv
from pathlib import Path

from release_gate.models import BomRow

REQUIRED_COLUMNS = (
    "part_id",
    "description",
    "material",
    "length_mm",
    "width_mm",
    "thickness_mm",
    "quantity",
    "edging",
    "grain",
    "revision",
)


def read_bom(path: str | Path) -> list[BomRow]:
    """Return rows in file order; duplicates are kept on purpose."""
    path = Path(path)
    rows: list[BomRow] = []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path.name}: missing columns {missing}")
        for lineno, raw in enumerate(reader, start=2):
            grain = (raw["grain"] or "").strip().upper()
            if grain not in ("L", "W", "N"):
                raise ValueError(f"{path.name}:{lineno}: grain {raw['grain']!r} not L/W/N")
            try:
                rows.append(
                    BomRow(
                        part_id=raw["part_id"].strip(),
                        description=(raw["description"] or "").strip(),
                        material=raw["material"].strip(),
                        length_mm=float(raw["length_mm"]),
                        width_mm=float(raw["width_mm"]),
                        thickness_mm=float(raw["thickness_mm"]),
                        quantity=int(float(raw["quantity"])),
                        edging=(raw["edging"] or "").strip(),
                        grain=grain,  # type: ignore[arg-type]
                        revision=raw["revision"].strip(),
                    )
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path.name}:{lineno}: {exc}") from exc
    return rows
