from release_gate import explain as ex
from release_gate.models import Finding


def _finding(**kw) -> Finding:
    base = dict(
        job_id="J001",
        part_id="J001-P03",
        rule_id="R01",
        rule_name="drawing_bom_dimensions",
        message="Outline length 600.0 mm differs from BOM 610.0 mm",
        expected="610.0",
        actual="600.0",
        files=["dxf", "bom"],
    )
    base.update(kw)
    return Finding(**base)


def test_template_is_plain_and_built_from_finding(monkeypatch):
    monkeypatch.delenv("RELEASE_GATE_LLM", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    exp = ex.explain(_finding())
    assert exp.source == "template"
    assert exp.guardrail_ok is True
    assert exp.violations == []
    assert "J001" in exp.text and "J001-P03" in exp.text
    assert "drawing bom dimensions" in exp.text
    assert "Expected 610.0, found 600.0." in exp.text
    assert "Check the drawing dimensions" in exp.text  # what to do
    assert "_" not in exp.text.split(".")[0]


def test_template_handles_job_level_and_missing_expected_actual(monkeypatch):
    monkeypatch.delenv("RELEASE_GATE_LLM", raising=False)
    f = _finding(part_id=None, rule_id="R99", rule_name="odd_rule", expected=None, actual="x", message="")
    text = ex.template_text(f)
    assert text.startswith("Job J001 failed the odd rule check.")
    assert "Found x." in text
    assert ex.DEFAULT_ACTION in text


def test_llm_disabled_without_env(monkeypatch):
    class Boom:
        class messages:
            @staticmethod
            def create(**kw):
                raise AssertionError("LLM must not be called")

    monkeypatch.delenv("RELEASE_GATE_LLM", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert ex.llm_enabled() is False
    exp = ex.explain(_finding(), client=Boom())
    assert exp.source == "template"

    monkeypatch.setenv("RELEASE_GATE_LLM", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert ex.llm_enabled() is False
