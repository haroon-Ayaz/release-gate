"""Rule registry and runner. Thresholds come from Config; rules never hard-code tolerances."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from release_gate.config import Config
from release_gate.models import CheckResult, Finding, JobPackage, Library
from release_gate.rules import cross, single
from release_gate.rules.common import RULE_NAMES, finding

FILE_KINDS = {"dxf", "bom", "gcode"}

RuleFunc = Callable[[JobPackage, Library, Config], list[Finding]]


@dataclass
class RuleSpec:
    rule_id: str
    name: str
    files: set[str]
    func: RuleFunc

    @property
    def is_single(self) -> bool:
        """True when the rule reads exactly one of dxf/bom/gcode (library/machine don't count)."""
        return len(self.files & FILE_KINDS) == 1


def _spec(rule_id: str, files: set[str], func: RuleFunc) -> RuleSpec:
    return RuleSpec(rule_id=rule_id, name=RULE_NAMES[rule_id], files=files, func=func)


RULES: list[RuleSpec] = [
    _spec("R01", {"dxf", "bom"}, cross.r01_drawing_bom_dimensions),
    _spec("R02", {"dxf", "bom", "gcode"}, cross.r02_part_set_agreement),
    _spec("R03", {"dxf", "bom"}, cross.r03_bom_duplicates_quantity),
    _spec("R04", {"bom", "library"}, single.r04_bom_material_exists),
    _spec("R05", {"bom", "library"}, single.r05_bom_thickness_matches_material),
    _spec("R06", {"bom", "library"}, single.r06_part_fits_sheet),
    _spec("R07", {"dxf", "bom"}, cross.r07_grain_agreement),
    _spec("R08", {"gcode", "dxf"}, cross.r08_toolpath_within_outline),
    _spec("R09", {"gcode", "dxf"}, cross.r09_drill_positions_match),
    _spec("R10", {"gcode", "dxf", "bom"}, cross.r10_drill_depth),
    _spec("R11", {"gcode", "dxf", "library"}, cross.r11_tool_matches_hole),
    _spec("R12", {"gcode", "library"}, single.r12_machine_limits),
    _spec("R13", {"gcode", "library"}, single.r13_feed_limits),
    _spec("R14", {"dxf", "bom", "gcode"}, cross.r14_revision_agreement),
    _spec("R15", {"dxf", "bom"}, cross.r15_edging_agreement),
]


def run_checks(
    pkg: JobPackage,
    library: Library,
    config: Config,
    mode: str = "cross",
) -> CheckResult:
    """Run rules and return the result. mode="single" runs only single-file rules.

    A rule that raises is reported as a block finding ("rule error: ...") instead of
    aborting the run. passed is True iff there are no block findings.
    """
    if mode not in ("cross", "single"):
        raise ValueError(f"unknown mode {mode!r}; expected 'cross' or 'single'")

    selected = [spec for spec in RULES if mode == "cross" or spec.is_single]
    findings: list[Finding] = []
    ran: list[str] = []
    for spec in selected:
        ran.append(spec.rule_id)
        try:
            produced = list(spec.func(pkg, library, config))
        except Exception as exc:  # malformed input must not crash the whole check
            produced = [Finding(
                job_id=pkg.job_id,
                part_id=None,
                rule_id=spec.rule_id,
                rule_name=spec.name,
                severity="block",
                message=f"rule error: {type(exc).__name__}: {exc}",
                files=sorted(spec.files),
            )]
        findings.extend(produced)

    # R02 is cross-file, so single mode does not run it. Its emptiness check still applies:
    # a job with no DXF must not pass the single-file gate. This finding is not listed in rules_run.
    if mode == "single" and not pkg.drawings:
        findings.append(finding(pkg, "R02", None, "no DXF drawings found in job",
                                expected="at least one dxf file", actual="none", files=["dxf"]))

    passed = not any(f.severity == "block" for f in findings)
    return CheckResult(
        job_id=pkg.job_id,
        passed=passed,
        mode=mode,  # type: ignore[arg-type]
        rules_run=ran,
        findings=findings,
    )
