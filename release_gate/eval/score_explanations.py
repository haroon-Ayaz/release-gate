"""Score LLM-written explanations with the same number guardrail the app uses.

Usage: python -m release_gate.eval.score_explanations eval/llm/findings_sample.jsonl eval/llm/explanations_haiku.jsonl
Input 1: lines {"id", "finding"} (Finding JSON). Input 2: lines {"id", "text"}.
Writes a JSON summary to stdout.
"""
from __future__ import annotations

import json
import sys
from collections import Counter

from release_gate.explain import _check_guardrail
from release_gate.models import Finding


def score(findings_path: str, texts_path: str) -> dict:
    findings = {r["id"]: Finding(**r["finding"]) for r in map(json.loads, open(findings_path))}
    texts = {r["id"]: r["text"] for r in map(json.loads, open(texts_path))}
    bad, by_rule, examples = 0, Counter(), []
    for i, f in findings.items():
        text = texts.get(i)
        violations = ["<missing>"] if text is None else _check_guardrail(text, f)
        if violations:
            bad += 1
            by_rule[f.rule_id] += 1
            if len(examples) < 5:
                examples.append({"id": i, "rule": f.rule_id, "violations": violations, "text": text})
    n = len(findings)
    return {"explanations": n, "blocked_by_guardrail": bad, "rate": round(bad / n, 4) if n else None,
            "blocked_by_rule": dict(sorted(by_rule.items())), "examples": examples}


if __name__ == "__main__":
    print(json.dumps(score(sys.argv[1], sys.argv[2]), indent=2))
