"""Shared internal model. THIS FILE IS THE CONTRACT. Workers must not change it.

All lengths are millimetres unless a field says otherwise. Coordinates: panel origin
(0,0) is the bottom-left corner of the finished part, X along length, Y along width,
Z=0 at the top face of the board, cutting depths are negative Z in G-code.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------- library


class Material(BaseModel):
    code: str                      # e.g. "MFC18-WHT"
    name: str
    thickness_mm: float
    sheet_length_mm: float         # along the sheet's grain (if grained)
    sheet_width_mm: float
    grained: bool                  # True => grain runs along sheet_length


class Tool(BaseModel):
    tool_no: int
    kind: Literal["router", "drill"]
    diameter_mm: float
    max_feed_mm_min: float
    max_depth_mm: float


class Machine(BaseModel):
    name: str
    bed_x_mm: float
    bed_y_mm: float
    max_z_depth_mm: float          # deepest allowed cut below Z=0 (positive number)
    safe_z_mm: float


class Library(BaseModel):
    materials: dict[str, Material]     # keyed by code
    tools: dict[int, Tool]             # keyed by tool_no
    machine: Machine
    edge_bands: list[str]              # allowed edging codes, e.g. ["ABS1", "ABS2"]


# ---------------------------------------------------------------- per-file views


class Hole(BaseModel):
    x: float
    y: float
    diameter_mm: float
    depth_mm: float                # positive number


class DrawingPart(BaseModel):
    """What the DXF says about one panel."""
    part_id: str                   # e.g. "J001-P03"
    revision: str                  # e.g. "B"
    quantity: int = 1
    length_mm: float               # outline extent in X
    width_mm: float                # outline extent in Y
    grain_angle_deg: Optional[float] = None   # 0 = along X/length, 90 = along Y; None = no grain marker
    holes: list[Hole] = Field(default_factory=list)
    layers: list[str] = Field(default_factory=list)   # raw layer names seen in the file
    edging: str = ""               # canonical edging from EDGE_<CODE> layers, same format as BomRow.edging (v2)
    source_file: Optional[str] = None


class BomRow(BaseModel):
    """One row of the cutting list CSV."""
    part_id: str
    description: str
    material: str                  # material code
    length_mm: float
    width_mm: float
    thickness_mm: float
    quantity: int
    edging: str                    # e.g. "L1:ABS1;L2:ABS1" or "" for none
    grain: Literal["L", "W", "N"]  # L = grain along part length, W = along width, N = none/free
    revision: str


class Move(BaseModel):
    code: Literal["G0", "G1", "G2", "G3"]
    x: float
    y: float
    z: float
    i: Optional[float] = None      # arc centre offset (G2/G3 only)
    j: Optional[float] = None
    feed: Optional[float] = None   # modal feed in effect, mm/min (after unit conversion)


class DrillHit(BaseModel):
    x: float
    y: float
    depth_mm: float                # positive number = |Z| of G81
    feed: Optional[float] = None


class ToolBlock(BaseModel):
    tool_no: int
    moves: list[Move] = Field(default_factory=list)
    drills: list[DrillHit] = Field(default_factory=list)


class Program(BaseModel):
    """What the G-code for one panel says, converted to mm by the adapter."""
    part_id: str
    job_id: str
    revision: str
    material: Optional[str] = None          # from (MATERIAL ...) header comment
    units_declared: Literal["mm", "inch"]   # from G21 / G20
    blocks: list[ToolBlock] = Field(default_factory=list)
    source_file: Optional[str] = None


class JobPackage(BaseModel):
    job_id: str                                     # e.g. "J001"
    drawings: dict[str, DrawingPart]                # keyed by part_id
    bom: list[BomRow]                               # order as in file; duplicates allowed (they are a fault)
    programs: dict[str, Program]                    # keyed by part_id
    file_hashes: dict[str, str] = Field(default_factory=dict)   # relative path -> sha256 hex


# ---------------------------------------------------------------- results


class Finding(BaseModel):
    job_id: str
    part_id: Optional[str]          # None for job-level findings
    rule_id: str                    # "R01".."R14"
    rule_name: str                  # e.g. "drawing_bom_dimensions"
    severity: Literal["block", "warn"] = "block"
    message: str                    # short human sentence, numbers included
    expected: Optional[str] = None  # stringified expected value
    actual: Optional[str] = None    # stringified actual value
    files: list[str] = Field(default_factory=list)   # which file kinds: "dxf", "bom", "gcode", "library"
    feature: Optional[str] = None   # v2: feature-level locator, e.g. "hole@(96.0,37.0)" or "edge:L2"


class CheckResult(BaseModel):
    job_id: str
    passed: bool                    # True iff no finding with severity "block"
    mode: Literal["cross", "single"] = "cross"
    rules_run: list[str]
    findings: list[Finding]


# ---------------------------------------------------------------- evaluation ground truth


class InjectedFault(BaseModel):
    fault_type: str                 # name from the fault catalogue in SPEC.md
    part_id: Optional[str]
    expected_rules: list[str]       # rule ids that SHOULD fire for this fault
    feature: Optional[str] = None   # v2: feature changed, same locator format as Finding.feature
    detail: str                     # what was changed, with numbers


class Manifest(BaseModel):
    """Written as manifest.json in every generated job folder (never read by the checker)."""
    job_id: str
    seed: int
    category: Literal["clean", "benign", "fault", "multi_fault", "held_out", "held_out_any", "probe"]
    benign_variations: list[str] = Field(default_factory=list)
    faults: list[InjectedFault] = Field(default_factory=list)
