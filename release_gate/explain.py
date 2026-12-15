"""Plain-English explanations for findings, with an optional LLM path.

The explanation never decides pass/fail. The default path is a deterministic
template built from the finding. The LLM path is used only when
RELEASE_GATE_LLM=anthropic and ANTHROPIC_API_KEY is set. Any LLM output that
contains a number not present in the finding is rejected and the template is used.
"""
from __future__ import annotations

import os
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from release_gate.models import Finding

DEFAULT_MODEL = "claude-haiku-5-5"
MAX_TOKENS = 200

SYSTEM_PROMPT = (
    "You explain a release-check failure from a joinery job to shop-floor staff. "
    "Write one or two plain sentences. Do not invent numbers: use only numbers "
    "that appear in the facts you are given. Do not decide whether the part passes "
    "or fails, and do not say it is approved or rejected."
)

# Plain-language "what to do" per rule. No digits here: the guardrail only
# checks numbers coming from the LLM, but keeping templates digit-free is clearer.
ACTIONS: dict[str, str] = {
    "R01": "Check the drawing dimensions against the cutting list and correct whichever is wrong before cutting.",
    "R02": "Make sure this part appears in the drawings, the cutting list and the CNC programs alike.",
    "R03": "Remove the duplicate entry, or correct the quantity so it matches the drawing.",
    "R04": "Check the material and edge band codes against the library.",
    "R05": "Confirm the board thickness in the cutting list matches the library material.",
    "R06": "This panel will not fit the sheet; check the size or sheet choice with the designer.",
    "R07": "Check the grain direction on the cutting list against the drawing.",
    "R08": "Check the router path against the part outline before cutting.",
    "R09": "Check the drill positions in the program against the drawing.",
    "R10": "Check the drill depth against the drawing and the board thickness.",
    "R11": "Check the drill bit used in the program against the hole size on the drawing.",
    "R12": "Check the program stays within the machine bed and depth limits.",
    "R13": "Check the feed rate in the program against the tool's maximum.",
    "R14": "Check the revision letter matches across the drawing, the cutting list and the program.",
}
DEFAULT_ACTION = "Hold this part and check it against the drawing before cutting."


class Explanation(BaseModel):
    text: str
    source: Literal["llm", "template"]
    guardrail_ok: bool = True
    violations: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- numbers / guardrail

# Part, job, tool and material ids such as J001, J001-P03, P03, T35, MFC18-WHT.
_ID_RE = re.compile(r"\b[A-Za-z]{1,4}\d+(?:-[A-Za-z]*\d+)*\b")
_NUM_RE = re.compile(r"(?<![A-Za-z_])\d+(?:,\d{3})*(?:\.\d+)?")


def numbers_in_text(text: str) -> list[float]:
    """Return every number in text as a float, after removing id tokens.

    Ids (J001-P03 etc.) are stripped first so their digits are not counted.
    Thousands separators are accepted. Signs are ignored.
    """
    stripped = _ID_RE.sub(" ", text or "")
    return [float(m.replace(",", "")) for m in _NUM_RE.findall(stripped)]


def _finding_text(finding: Finding) -> str:
    return " ".join(
        part for part in (finding.message, finding.expected, finding.actual) if part
    )


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _check_guardrail(text: str, finding: Finding) -> list[str]:
    """Return the numbers in text that do not appear in the finding. Empty list = ok."""
    allowed = {round(n, 6) for n in numbers_in_text(_finding_text(finding))}
    violations: list[str] = []
    for n in numbers_in_text(text):
        if round(n, 6) not in allowed:
            label = _fmt(n)
            if label not in violations:
                violations.append(label)
    return violations


# ---------------------------------------------------------------- template path


def template_text(finding: Finding) -> str:
    """Deterministic sentence for shop-floor staff, built only from the finding."""
    plain_rule = finding.rule_name.replace("_", " ")
    where = f"Job {finding.job_id}"
    if finding.part_id:
        where += f", part {finding.part_id}"
    sentences = [f"{where} failed the {plain_rule} check."]
    if finding.message:
        sentences.append(finding.message.strip())
    if finding.expected and finding.actual:
        sentences.append(f"Expected {finding.expected}, found {finding.actual}.")
    elif finding.expected:
        sentences.append(f"Expected {finding.expected}.")
    elif finding.actual:
        sentences.append(f"Found {finding.actual}.")
    sentences.append(ACTIONS.get(finding.rule_id, DEFAULT_ACTION))
    return " ".join(sentences)


# ---------------------------------------------------------------- LLM path


def llm_enabled() -> bool:
    return (
        os.environ.get("RELEASE_GATE_LLM", "").strip().lower() == "anthropic"
        and bool(os.environ.get("ANTHROPIC_API_KEY"))
    )


def _default_client() -> Any:
    import anthropic  # lazy: the llm extra is optional

    return anthropic.Anthropic()


def _llm_text(finding: Finding, client: Any) -> str:
    model = os.environ.get("RELEASE_GATE_LLM_MODEL", DEFAULT_MODEL)
    facts = (
        f"Job: {finding.job_id}\n"
        f"Part: {finding.part_id or 'job level'}\n"
        f"Check: {finding.rule_name.replace('_', ' ')}\n"
        f"Message: {finding.message}\n"
        f"Expected: {finding.expected}\n"
        f"Actual: {finding.actual}\n"
        "Explain what is wrong and what the shop floor should do."
    )
    response = client.messages.create(
        model=model,
        max_tokens=MAX_TOKENS,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": facts}],
    )
    parts = []
    for block in getattr(response, "content", []) or []:
        if getattr(block, "type", None) == "text":
            parts.append(block.text)
    text = " ".join(parts).strip()
    if not text:
        raise ValueError("empty LLM response")
    return text


def explain(finding: Finding, client: Any = None) -> Explanation:
    """Explain one finding. Falls back to the template on any problem."""
    template = template_text(finding)
    if not llm_enabled():
        return Explanation(text=template, source="template")
    try:
        if client is None:
            client = _default_client()
        text = _llm_text(finding, client)
    except Exception:
        return Explanation(text=template, source="template")
    violations = _check_guardrail(text, finding)
    if violations:
        return Explanation(
            text=template, source="template", guardrail_ok=False, violations=violations
        )
    return Explanation(text=text, source="llm", guardrail_ok=True)


def guardrail_report(findings: list[Finding], client: Any = None) -> dict:
    """Explain every finding and count how the LLM output fared.

    Returns counts: total, llm (accepted LLM text), template (fallbacks),
    violations (findings whose LLM text broke the number guardrail), and
    details (per-finding violation lists, for findings with violations).
    """
    report: dict[str, Any] = {
        "total": len(findings),
        "llm": 0,
        "template": 0,
        "violations": 0,
        "details": [],
    }
    for finding in findings:
        exp = explain(finding, client=client)
        report["llm" if exp.source == "llm" else "template"] += 1
        if not exp.guardrail_ok:
            report["violations"] += 1
            report["details"].append(
                {
                    "job_id": finding.job_id,
                    "part_id": finding.part_id,
                    "rule_id": finding.rule_id,
                    "violations": exp.violations,
                }
            )
    return report
