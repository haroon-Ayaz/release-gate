"""Tolerances and thresholds for the checker. Rules read every threshold from here."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field

DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "tolerances.yaml"


def _default_aliases() -> dict[str, list[str]]:
    return {"OUTLINE": ["PROFILE", "CUT_OUTER"], "DRILL_": ["BORE_"], "EDGE_": ["EDGEBAND_"]}


class Config(BaseModel):
    dim_tol_mm: float = 0.5
    # Deviations above warn_fraction * tolerance (and within tolerance) are warnings, not blocks.
    warn_fraction: float = 0.5
    hole_pos_tol_mm: float = 0.3
    depth_tol_mm: float = 0.2
    toolpath_tol_mm: float = 0.5
    spoilboard_allowance_mm: float = 1.0
    # Not in SPEC's default list: drill diameter must match the drawn hole to this tolerance (R11).
    diameter_tol_mm: float = 0.05
    # Grain angle tolerance for R07 (degrees).
    angle_tol_deg: float = 5.0
    layer_aliases: dict[str, list[str]] = Field(default_factory=_default_aliases)


def load_config(path: Optional[str] = None) -> Config:
    """Load tolerances from YAML; defaults to release_gate/data/tolerances.yaml."""
    target = Path(path) if path else DEFAULT_PATH
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{target}: expected a mapping at top level")
    return Config(**data)
