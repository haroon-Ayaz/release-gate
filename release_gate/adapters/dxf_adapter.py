"""Read one DXF drawing into a DrawingPart (see SPEC.md, DXF section)."""
from __future__ import annotations

import functools
import math
import re
from pathlib import Path

import ezdxf

from release_gate.adapters.edging import (
    EDGE_ALIAS_PREFIX,
    EDGE_LAYER_PREFIX,
    edge_for_segment,
    format_edging,
)
from release_gate.models import DrawingPart, Hole

OUTLINE_LAYER = "OUTLINE"
DRILL_PREFIX = "DRILL_"
GRAIN_LAYER = "GRAIN"

_DEFAULT_ALIASES: dict[str, list[str]] = {
    "OUTLINE": ["PROFILE", "CUT_OUTER"],
    "DRILL_": ["BORE_"],
    "EDGE_": [EDGE_ALIAS_PREFIX],
}

_DRILL_RE = r"D(?P<d>\d+(?:\.\d+)?)_Z(?P<z>-?\d+(?:\.\d+)?)"


@functools.lru_cache(maxsize=None)
def _alias_map() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Layer aliases from config; SPEC defaults if config is not importable."""
    try:
        from release_gate.config import load_config
    except ImportError:
        return tuple((k, tuple(v)) for k, v in _DEFAULT_ALIASES.items())
    try:
        aliases = load_config().layer_aliases
    except (OSError, ValueError):
        aliases = _DEFAULT_ALIASES
    return tuple((k, tuple(v)) for k, v in aliases.items())


def _names_for(canonical: str) -> set[str]:
    """Canonical layer name plus its configured aliases."""
    names = {canonical}
    for key, alts in _alias_map():
        if key == canonical:
            names.update(alts)
    return names


def _drill_prefixes() -> list[str]:
    # DRILL_ is the canonical drill prefix; BORE_ comes in as its alias.
    prefixes = _names_for(DRILL_PREFIX)
    return sorted(prefixes, key=len, reverse=True)


def _outline_layers() -> set[str]:
    return _names_for(OUTLINE_LAYER)


def _edge_prefixes() -> list[str]:
    """EDGE_ plus its aliases from config (layer_aliases key EDGE_); default EDGEBAND_."""
    alts = dict(_alias_map()).get(EDGE_LAYER_PREFIX) or [EDGE_ALIAS_PREFIX]
    return sorted({EDGE_LAYER_PREFIX, *alts}, key=len, reverse=True)


def _read_edging(msp, length: float, width: float) -> str:
    """Canonical edging from EDGE_<CODE> lines lying on the outline; the edge name comes from position."""
    prefixes = _edge_prefixes()
    bands: dict[str, str] = {}
    for e in msp.query("LINE"):
        layer = e.dxf.layer
        prefix = next((p for p in prefixes if layer.startswith(p)), None)
        if prefix is None or len(layer) == len(prefix):
            continue
        name = edge_for_segment(
            float(e.dxf.start.x), float(e.dxf.start.y),
            float(e.dxf.end.x), float(e.dxf.end.y),
            length, width,
        )
        if name is not None:
            bands.setdefault(name, layer[len(prefix):])   # first line wins if an edge is doubled
    return format_edging(bands)


def _parse_drill_layer(layer: str) -> tuple[float, float]:
    """Return (diameter_mm, depth_mm) from a layer like DRILL_D8_Z12.5."""
    alt = "|".join(re.escape(p) for p in _drill_prefixes())
    m = re.fullmatch(rf"(?:{alt}){_DRILL_RE}", layer)
    if not m:
        raise ValueError(f"cannot parse drill layer {layer!r}; expected DRILL_D<dia>_Z<depth>")
    return float(m.group("d")), abs(float(m.group("z")))


def _is_drill_layer(layer: str) -> bool:
    return any(layer.startswith(p) for p in _drill_prefixes())


def _grain_angle(line) -> float:
    sx, sy = float(line.dxf.start.x), float(line.dxf.start.y)
    ex, ey = float(line.dxf.end.x), float(line.dxf.end.y)
    angle = math.degrees(math.atan2(ey - sy, ex - sx)) % 180.0
    if angle >= 180.0:  # float wrap-around guard
        angle = 0.0
    return round(angle, 6)


def read_drawing(path: str | Path, source_file: str | None = None) -> tuple[DrawingPart, str | None]:
    """Parse one DXF. Returns (DrawingPart, JOB_ID custom var or None)."""
    path = Path(path)
    doc = ezdxf.readfile(str(path))
    cv = doc.header.custom_vars
    part_id = cv.get("PART_ID")
    if not part_id:
        raise ValueError(f"{path.name}: missing PART_ID custom variable")
    revision = str(cv.get("REVISION", "") or "")
    quantity = int(cv.get("QUANTITY", 1) or 1)
    job_id = cv.get("JOB_ID")

    msp = doc.modelspace()
    outline_layers = _outline_layers()

    outline = None
    for e in msp.query("LWPOLYLINE"):
        if e.dxf.layer in outline_layers:
            outline = e
            break
    if outline is None:
        raise ValueError(f"{path.name}: no LWPOLYLINE on outline layers {sorted(outline_layers)}")
    pts = [(float(x), float(y)) for x, y in outline.get_points(format="xy")]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    length = round(max(xs) - min(xs), 6)
    width = round(max(ys) - min(ys), 6)

    holes: list[Hole] = []
    for e in msp.query("CIRCLE"):
        layer = e.dxf.layer
        if not _is_drill_layer(layer):
            continue
        dia, depth = _parse_drill_layer(layer)
        holes.append(
            Hole(
                x=float(e.dxf.center.x),
                y=float(e.dxf.center.y),
                diameter_mm=dia,
                depth_mm=depth,
            )
        )

    grain: float | None = None
    for e in msp.query("LINE"):
        if e.dxf.layer == GRAIN_LAYER:
            grain = _grain_angle(e)
            break

    layers = sorted({e.dxf.layer for e in msp})

    edging = _read_edging(msp, length, width)

    part = DrawingPart(
        part_id=str(part_id),
        revision=revision,
        quantity=quantity,
        length_mm=length,
        width_mm=width,
        grain_angle_deg=grain,
        holes=holes,
        layers=layers,
        edging=edging,
        source_file=source_file or path.name,
    )
    return part, (str(job_id) if job_id else None)
