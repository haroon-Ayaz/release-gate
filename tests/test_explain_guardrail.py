from types import SimpleNamespace

from release_gate import explain as ex
from release_gate.models import Finding


def _finding() -> Finding:
    return Finding(
        job_id="J001",
        part_id="J001-P03",
        rule_id="R01",
        rule_name="drawing_bom_dimensions",
        message="Outline length 600.0 mm differs from BOM 610.0 mm",
        expected="610.0",
        actual="600.0",
        files=["dxf", "bom"],
    )


class FakeClient:
    def __init__(self, text: str):
        self.calls = []
        self._text = text
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self._text)])


class RaisingClient:
    messages = SimpleNamespace(create=lambda **kw: (_ for _ in ()).throw(RuntimeError("down")))


def _enable(monkeypatch):
    monkeypatch.setenv("RELEASE_GATE_LLM", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")


def test_numbers_extraction_ignores_part_and_job_ids():
    assert ex.numbers_in_text("Part J001-P03 is 12.5 mm") == [12.5]
    assert ex.numbers_in_text("J001-P03 and P07 and T35") == []
    assert ex.numbers_in_text("1,200 mm by 2.0") == [1200.0, 2.0]
    assert ex.numbers_in_text("") == []


def test_twelve_equals_twelve_point_zero(monkeypatch):
    _enable(monkeypatch)
    f = Finding(job_id="J001", part_id="J001-P01", rule_id="R05", rule_name="x",
                message="Thickness 12.0 mm", expected="12", actual="18.0")
    client = FakeClient("Board is 12 mm but the library says 18 mm.")
    exp = ex.explain(f, client=client)
    assert exp.source == "llm"
    assert exp.guardrail_ok is True
    assert exp.violations == []
    assert exp.text.startswith("Board is 12 mm")
    assert client.calls[0]["max_tokens"] == 200
    assert client.calls[0]["model"] == "claude-haiku-5-5"
    assert "do not invent numbers" in client.calls[0]["system"].lower()


def test_invented_number_falls_back_to_template(monkeypatch):
    _enable(monkeypatch)
    client = FakeClient("The outline is 999 mm off, so stop the job.")
    exp = ex.explain(_finding(), client=client)
    assert exp.source == "template"
    assert exp.guardrail_ok is False
    assert exp.violations == ["999"]
    assert "999" not in exp.text
    assert "Expected 610.0, found 600.0." in exp.text


def test_part_id_digits_do_not_trigger_violation(monkeypatch):
    _enable(monkeypatch)
    client = FakeClient("Part J001-P03 is 600.0 mm against the BOM figure of 610.0 mm.")
    exp = ex.explain(_finding(), client=client)
    assert exp.source == "llm"
    assert exp.guardrail_ok is True


def test_api_exception_falls_back_to_template(monkeypatch):
    _enable(monkeypatch)
    exp = ex.explain(_finding(), client=RaisingClient())
    assert exp.source == "template"
    assert exp.guardrail_ok is True


def test_guardrail_report_counts(monkeypatch):
    _enable(monkeypatch)
    findings = [_finding(), _finding()]
    report = ex.guardrail_report(findings, client=FakeClient("Off by 42 mm."))
    assert report["total"] == 2
    assert report["violations"] == 2
    assert report["template"] == 2
    assert report["llm"] == 0
    assert report["details"][0]["violations"] == ["42"]

    ok = ex.guardrail_report(findings, client=FakeClient("Lengths differ: 600.0 against 610.0."))
    assert ok["llm"] == 2 and ok["violations"] == 0
