# release-gate

Nothing reaches the shop floor until the drawing, the cutting list and the CNC program agree — with each other and with the tools that will cut it.

release-gate reads the DXF drawing, the BOM and the G-code for a bespoke joinery job, and blocks the job when they disagree. The jobs come from a parametric cabinet builder, so every injected fault has ground truth and every result can be scored.

**It doesn't cry wolf.** Zero of 180 clean and benign jobs were blocked. Zero were even warned. Rounding within tolerance, reordered BOM rows and renamed layers all sail through.

**Cross-checking is the whole game.** Across 13 fault types, the cross-file checker caught 260 of 260 single faults. Checking each file alone caught 63 of 260. That is about four times the catch rate, a gap of +75.8 points.

A drawing that disagrees with the cutting list is perfectly consistent with itself.

**It checks against reality, not just paperwork.** A unit error that hits one part in all three files, consistently, was caught 20 times out of 20. We expected this one to slip through. It doesn't, because a 5 mm drill cannot make a 0.197 mm hole. The tool library is a source of truth that an export bug cannot rescale.

<table>
<tr>
<th>Desktop (1440 px)</th>
<th>Phone (390 px)</th>
</tr>
<tr>
<td><img src="docs/img/dashboard-desktop.png" width="520"></td>
<td><img src="docs/img/dashboard-mobile.png" width="220"></td>
</tr>
<tr>
<td>The dashboard on a desktop screen.</td>
<td>The KPI tiles stack, and wide tables scroll sideways.</td>
</tr>
</table>

## Pinpoints the exact feature

Every finding names the job, the part, the rule, and the expected and actual values. Here is a real R09 finding from job `E0441`, where one drill hole was moved in the G-code:

```json
{
  "job_id": "E0441",
  "part_id": "E0441-P02",
  "rule_id": "R09",
  "rule_name": "drill_positions_match",
  "severity": "block",
  "message": "drawing hole at (1568.000, 439.000) has no drill hit within 0.3 mm",
  "expected": "(1568.000, 439.000)",
  "actual": "(1571.800, 439.000)",
  "files": ["dxf", "gcode"],
  "feature": "hole@(1568.0,439.0)"
}
```

It names the exact hole, edge or dimension. Feature-level localisation reached 20 of 20 on every fault type that carries a feature.

## Knows the difference between a slip and a fault

A drill hit moved by 0.2 mm passes, and warns, in 20 of 20 jobs. Move it 0.4 mm and the job is blocked, in 20 of 20. The position tolerance is 0.3 mm, and it lives in a config file, not in code.

Warnings start at half the tolerance and never fail a job. Only blocks decide.

## A swap that changes nothing isn't a fault

Identical twins are the same part. Swapping their G-code leaves the cut unchanged, so the gate has nothing to stop.

When the twins differ, the checker caught all 30 held-out swaps. Across 30 random swaps, 26 used identical twins and left the same part behind; the other 4 changed the cut, and all 4 were caught. Every swap that matters is stopped. That is precision, not a miss.

The checker verifies documents against each other and against the physical libraries — the material, tool and machine data that decide what actually gets cut.

## Every release is on the record

Check runs are stored in PostgreSQL as append-only records. Triggers reject UPDATE, DELETE and TRUNCATE, and each file is recorded with its SHA-256 hash. One query, `released_snapshot`, answers what was released, at which revision, and what was checked.

The ERP export is a mock. It releases a job only if its latest run passed and its files have not changed since that run.

A `/check` call, database writes included, takes a median of 79.4 ms and a p95 of 115.6 ms. After 640 recorded runs, the database is 16.1 MB.

## AI that explains, never decides

The LLM layer is off by default, and it never decides pass or fail. Without it, each finding gets a deterministic template built from its own fields.

Claude Haiku 5.5 wrote shop-floor notes for 112 findings. The guardrail blocked 0 of 112. It is not a rubber stamp. Two tampered notes, one with a changed dimension and one with an invented "15 minutes", were both blocked.

One generated note, for a missing part:

> Part E0238-P10 is on the drawing and G-code but missing from the BOM. Add the part to the BOM or confirm it is not meant for this job before going further.

Run it with your own key:

```
pip install -e ".[llm]"
RELEASE_GATE_LLM=anthropic ANTHROPIC_API_KEY=sk-... release-gate eval --llm-guardrail
```

Costs are billed to your Anthropic API account.

## Fifteen rules

| ID | Checks |
|---|---|
| R01 | Outline length and width match the BOM |
| R02 | Every part appears in the drawing, BOM and G-code |
| R03 | No duplicate BOM rows, and quantities match the drawing |
| R04 | Materials and edge bands exist in the library |
| R05 | BOM thickness matches the library |
| R06 | Each part, grain-aware, fits the sheet |
| R07 | BOM grain agrees with the drawing marker |
| R08 | Router path traces the outline: never cuts into the part, never strays past the tool radius |
| R09 | Every hole has a drill hit, and every drill hit has a hole |
| R10 | Drill depth matches the drawing and does not breach the board |
| R11 | Drill diameter matches the hole, and the tool exists in the library |
| R12 | Coordinates and depths stay within the machine limits |
| R13 | Feeds stay within the tool's maximum |
| R14 | Revision matches across all three files |
| R15 | Drawing and BOM agree on each banded edge |

## Quick start

```
pip install -e ".[dev,dashboard,llm]"
release-gate generate --out jobs --n 5 --seed 1
release-gate check jobs/J001
release-gate eval --rebuild
pytest -q
docker compose up
```

`docker compose up` starts PostgreSQL, the API on port 8000 and the dashboard on port 8501.

## Engineering

- 578 tests.
- A reproducible 640-job synthetic corpus, built from seed 2026.
- CI rebuilds the corpus on every push and fails if any of three guards regress: no good job blocked, every fault type caught, and the differing-twin set caught.
- One pydantic model, with an adapter for each format.

Full evaluation and design notes: [docs/DETAILS.md](docs/DETAILS.md) · build history: [BUILD_REPORT.md](BUILD_REPORT.md)
