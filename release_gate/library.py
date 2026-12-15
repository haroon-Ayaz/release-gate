"""Loader for the packaged machine/material library (release_gate/data/library.yaml)."""
from __future__ import annotations

from pathlib import Path

import yaml

from release_gate.models import Library, Machine, Material, Tool

DEFAULT_LIBRARY_PATH = Path(__file__).resolve().parent / "data" / "library.yaml"


def load_library(path: str | None = None) -> Library:
    """Load the library from `path`, or the packaged YAML when `path` is None."""
    source = Path(path) if path is not None else DEFAULT_LIBRARY_PATH
    raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    materials = {
        str(code): Material(code=str(code), **fields)
        for code, fields in (raw.get("materials") or {}).items()
    }
    tools = {
        int(no): Tool(**{**fields, "tool_no": int(no)})
        for no, fields in (raw.get("tools") or {}).items()
    }
    machine = Machine(**raw["machine"])
    edge_bands = [str(code) for code in (raw.get("edge_bands") or [])]
    return Library(materials=materials, tools=tools, machine=machine, edge_bands=edge_bands)
