"""Tolerant G-code reader for one part program (SPEC.md, G-code section).

Converts everything to mm: with G20 the X/Y/Z/I/J/F numbers are multiplied by 25.4
and units_declared is "inch". Modal state (motion, X/Y/Z, F, canned-cycle depth) is
tracked across lines.
"""
from __future__ import annotations

import re


from release_gate.models import DrillHit, Move, Program, ToolBlock

INCH_TO_MM = 25.4

_COMMENT_RE = re.compile(r"\([^)]*\)")
_HEADER_RE = re.compile(r"\(\s*(JOB|PART|REV|MATERIAL)\s+([^)]*?)\s*\)", re.IGNORECASE)
_WORD_RE = re.compile(r"([A-Za-z])\s*([+-]?(?:\d+\.?\d*|\.\d+))")


def _strip_comments(line: str) -> str:
    line = _COMMENT_RE.sub("", line)
    line = line.split(";", 1)[0]
    if "(" in line:  # unterminated comment runs to end of line
        line = line.split("(", 1)[0]
    return line


def parse_program(text: str, source_file: str | None = None, default_job_id: str = "") -> Program:
    headers: dict[str, str] = {}
    body_lines: list[str] = []
    for raw in text.splitlines():
        for key, value in _HEADER_RE.findall(raw):
            headers.setdefault(key.upper(), value.strip())
        body_lines.append(_strip_comments(raw))

    part_id = headers.get("PART")
    if not part_id:
        raise ValueError(f"{source_file or 'program'}: missing (PART ...) header")

    scale = 1.0
    units = "mm"
    blocks: list[ToolBlock] = []
    block: ToolBlock | None = None

    # modal state
    motion: int | None = None          # 0,1,2,3, 81, or None after G80
    x = y = z = 0.0
    drill_z = 0.0                      # G81 depth word is modal and does not move Z
    feed: float | None = None

    def current_block() -> ToolBlock:
        nonlocal block
        if block is None:
            block = ToolBlock(tool_no=0)
            blocks.append(block)
        return block

    for line in body_lines:
        words = [(m.group(1).upper(), m.group(2)) for m in _WORD_RE.finditer(line)]
        if not words:
            continue

        g_codes: list[int] = []
        tool_no: int | None = None
        has_m6 = False
        for letter, val in words:
            if letter == "G":
                g_codes.append(int(round(float(val))))
            elif letter == "T":
                tool_no = int(round(float(val)))
            elif letter == "M" and int(round(float(val))) == 6:
                has_m6 = True

        # units and motion modes first, so this line's numbers use the right scale
        for g in g_codes:
            if g == 20:
                scale, units = INCH_TO_MM, "inch"
            elif g == 21:
                scale, units = 1.0, "mm"
            elif g in (0, 1, 2, 3, 81):
                motion = g
            elif g == 80:
                motion = None

        if has_m6 and tool_no is not None:
            block = ToolBlock(tool_no=tool_no)
            blocks.append(block)

        coords: dict[str, float] = {}
        for letter, val in words:
            if letter in ("X", "Y", "Z", "I", "J", "F"):
                coords[letter] = float(val) * scale

        if "X" in coords:
            x = coords["X"]
        if "Y" in coords:
            y = coords["Y"]
        if "F" in coords:
            feed = coords["F"]
        if "Z" in coords:
            if motion == 81:
                drill_z = coords["Z"]
            else:
                z = coords["Z"]

        has_xy = "X" in coords or "Y" in coords
        has_axis = has_xy or "Z" in coords or "I" in coords or "J" in coords

        if motion == 81 and has_xy:
            current_block().drills.append(
                DrillHit(x=x, y=y, depth_mm=abs(drill_z), feed=feed)
            )
        elif motion in (0, 1, 2, 3) and has_axis:
            is_arc = motion in (2, 3)
            current_block().moves.append(
                Move(
                    code=f"G{motion}",  # type: ignore[arg-type]
                    x=x,
                    y=y,
                    z=z,
                    i=coords.get("I", 0.0) if is_arc else None,
                    j=coords.get("J", 0.0) if is_arc else None,
                    feed=feed,
                )
            )

    return Program(
        part_id=part_id,
        job_id=headers.get("JOB", default_job_id),
        revision=headers.get("REV", ""),
        material=headers.get("MATERIAL") or None,
        units_declared=units,  # type: ignore[arg-type]
        blocks=blocks,
        source_file=source_file,
    )
