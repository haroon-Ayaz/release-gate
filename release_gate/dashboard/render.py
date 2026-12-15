"""Render a DXF part to PNG bytes, with optional red markers (pure function, no Streamlit).

The drawing is drawn dark-on-white so it reads on a phone. Edge-band layers
(EDGE_ / EDGEBAND_) are drawn in orange so they stand apart from the outline and holes.
"""
from __future__ import annotations

import io
import math
import re
from typing import Any, Iterable, Optional, Sequence

Marker = tuple[float, float]

INK_COLOUR = "#1a1a1a"
EDGE_COLOUR = "#e67e22"
MARKER_COLOUR = "#d62728"
EDGE_LAYER_PREFIXES = ("EDGE_", "EDGEBAND_")

_POINT_RE = re.compile(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)")
_HOLE_FEATURE_RE = re.compile(r"^\s*hole@\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)\s*$")


def _get(f: Any, key: str) -> Any:
    return f.get(key) if isinstance(f, dict) else getattr(f, key, None)


def markers_from_findings(findings: Iterable) -> list[Marker]:
    """Pull (x, y) points for the drawing from findings.

    A finding whose feature is "hole@(x,y)" gives that point. Any other finding
    falls back to parsing "(x, y)" pairs from expected, actual and message.
    Accepts Finding objects or dicts. Unparseable points are skipped.
    """
    points: list[Marker] = []

    def add(point: Marker) -> None:
        if point not in points:
            points.append(point)

    for f in findings:
        match = _HOLE_FEATURE_RE.match(str(_get(f, "feature") or ""))
        if match:
            add((float(match.group(1)), float(match.group(2))))
            continue
        for key in ("actual", "expected", "message"):
            for x, y in _POINT_RE.findall(str(_get(f, key) or "")):
                add((float(x), float(y)))
    return points


def _is_edge_entity(entity: Any) -> bool:
    layer = str(getattr(entity.dxf, "layer", "") or "").upper()
    return layer.startswith(EDGE_LAYER_PREFIXES)


def render_part_png(dxf_path: str, markers: Optional[Sequence[Marker]] = None) -> bytes:
    """Render the DXF modelspace to a PNG and overlay red markers at (x, y) mm.

    Uses ezdxf's matplotlib backend on a Figure with the Agg canvas, so no
    pyplot state is touched and no display is needed.
    """
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()
    ctx = RenderContext(doc)

    fig = Figure(figsize=(8, 6), dpi=100, facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_axes((0.02, 0.02, 0.96, 0.96), facecolor="white")
    backend = MatplotlibBackend(ax)

    ink_config = Configuration().with_changes(
        color_policy=ColorPolicy.CUSTOM,
        custom_fg_color=INK_COLOUR,
        background_policy=BackgroundPolicy.WHITE,
    )
    edge_config = ink_config.with_changes(custom_fg_color=EDGE_COLOUR)

    # Part outline and holes first, then edge-band lines on top, in their own colour.
    Frontend(ctx, backend, config=ink_config).draw_layout(
        msp, finalize=False, filter_func=lambda e: not _is_edge_entity(e)
    )
    Frontend(ctx, backend, config=edge_config).draw_layout(
        msp, finalize=True, filter_func=_is_edge_entity
    )
    ax.set_aspect("equal")

    pts = [
        (float(x), float(y))
        for x, y in (markers or [])
        if math.isfinite(float(x)) and math.isfinite(float(y))
    ]
    if pts:
        ax.scatter(
            [p[0] for p in pts],
            [p[1] for p in pts],
            c=MARKER_COLOUR,
            s=80,
            marker="o",
            zorder=10,
        )

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, facecolor="white")
    return buf.getvalue()
