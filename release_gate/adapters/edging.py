"""Canonical edging strings and edge geometry (SPEC.md, v2 addendum: Edging).

Edge names: L1 = long edge at y=0, L2 = long edge at y=W, W1 = short edge at x=0,
W2 = short edge at x=L. A canonical edging string holds `EDGE:CODE` tokens joined by
";" sorted by edge name, e.g. "L1:ABS1;W2:PVC05"; "" means no edging.
"""
from __future__ import annotations

from typing import Mapping

EDGE_NAMES = ("L1", "L2", "W1", "W2")
EDGE_LAYER_PREFIX = "EDGE_"
EDGE_ALIAS_PREFIX = "EDGEBAND_"
EDGE_GEOM_TOL_MM = 0.5


def format_edging(bands: Mapping[str, str]) -> str:
    """Canonical string from {edge name: code}; empty codes are dropped."""
    unknown = set(bands) - set(EDGE_NAMES)
    if unknown:
        raise ValueError(f"unknown edge name(s) {sorted(unknown)}; expected {EDGE_NAMES}")
    return ";".join(f"{name}:{bands[name]}" for name in EDGE_NAMES if bands.get(name))


def parse_edging(text: str) -> dict[str, str]:
    """Parse an edging string into {edge name: code}. Order-insensitive; "" gives {}.

    Raises ValueError on malformed tokens, unknown edge names or a repeated edge name.
    """
    bands: dict[str, str] = {}
    for token in (text or "").split(";"):
        token = token.strip()
        if not token:
            continue
        name, sep, code = token.partition(":")
        name, code = name.strip().upper(), code.strip()
        if not sep or not code:
            raise ValueError(f"malformed edging token {token!r}; expected NAME:CODE")
        if name not in EDGE_NAMES:
            raise ValueError(f"unknown edge name {name!r} in edging {text!r}")
        if name in bands:
            raise ValueError(f"edge {name} listed twice in edging {text!r}")
        bands[name] = code
    return bands


def canonical_edging(text: str) -> str:
    """Re-render any edging string in canonical order."""
    return format_edging(parse_edging(text))


def edge_segment(name: str, length: float, width: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """Start and end point of the outline edge `name` for an L x W panel."""
    segments = {
        "L1": ((0.0, 0.0), (length, 0.0)),
        "L2": ((0.0, width), (length, width)),
        "W1": ((0.0, 0.0), (0.0, width)),
        "W2": ((length, 0.0), (length, width)),
    }
    if name not in segments:
        raise ValueError(f"unknown edge name {name!r}")
    return segments[name]


def edge_for_segment(x1: float, y1: float, x2: float, y2: float,
                     length: float, width: float, tol: float = EDGE_GEOM_TOL_MM) -> str | None:
    """Name of the outline edge a segment lies on (both ends within tol), or None."""
    if abs(y1) <= tol and abs(y2) <= tol:
        return "L1"
    if abs(y1 - width) <= tol and abs(y2 - width) <= tol:
        return "L2"
    if abs(x1) <= tol and abs(x2) <= tol:
        return "W1"
    if abs(x1 - length) <= tol and abs(x2 - length) <= tol:
        return "W2"
    return None
