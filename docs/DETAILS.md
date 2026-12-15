# release-gate

A pre-release checker that cross-validates DXF drawings, cutting lists and CNC programs for synthetic bespoke-joinery jobs, with revision traceability.

## Results first

Measured on 640 synthetic jobs (seed 2026), from `eval/results.json` and `eval/RESULTS.md`. A job is flagged when any blocking finding is raised. "Cross" runs all 15 rules; "single" runs only the rules that read one file kind.

| Measure | Cross-file (all rules) | Single-file baseline |
|---|---|---|
| False-block rate, clean + benign (180 jobs) | 0/180 (0.0%) | 0/180 (0.0%) |
| Jobs with a warning, clean + benign (180 jobs) | 0/180 (0.0%) | not reported |
| Held-out twin swap, any twin pair (30 jobs) | 4/30 (13.3%) | 0/30 (0.0%) |
| Held-out twin swap, twins whose holes differ (30 jobs) | 30/30 (100.0%) | 0/30 (0.0%) |
| Detection, single-fault jobs (260 jobs) | 260/260 (100.0%) | 63/260 (24.2%) |
| Gap, cross vs single (single-fault jobs) | +75.8 pp | |

Catalogued-fault detection is 100% because the rules were written for those faults on synthetic data; it is not the headline.

## The held-out test

The held-out fault is a twin swap. Two parts with the same material and outline size have their G-code programs swapped, and their headers are relabelled so that each file claims the other's part id. No rule was written for this fault.

The any-pair result is the more realistic measure, because it does not select twins whose programs differ. Across 30 swapped jobs, 26 used identical twins and 4 used differing twins. The checker flagged 0/26 (0.0%) of the identical-twin swaps and 4/4 (100.0%) of the differing-twin swaps, so 4/30 (13.3%) overall. Single-file mode flagged 0/30. The rules that fired across the any-pair set were R09 (drill positions), 48 findings in total (`held_out_any` in `eval/results.json`, `eval/RESULTS.md` section 3b).

The differing-twin set, which the gate uses, was caught in full: 30/30 in cross mode, with R09 firing 288 times across those jobs (`held_out` in `eval/results.json`, `eval/RESULTS.md` section 3). Single-file mode caught none of the 30.

Twin census, clean jobs (`held_out.twin_census` in `eval/results.json`, `eval/RESULTS.md` section 3): 428 twin pairs. 346 (80.8%) have identical hole patterns, and a swap between them is undetectable by any rule here and physically harmless. 82 (19.2%) differ, and those are the swaps the differing-twin test uses.

The checker verifies documents against each other and against the physical libraries, not the job against intent: a swap between identical twins leaves no trace and makes the same part.

This result has further limits:

- A swap between twins that differ only in something no file records, such as edge-band thickness or the edgebander program, would not be caught.

So the differing-twin result shows that the checker notices differences in drill positions between twins. It does not show a general check for twin swaps.

## Hard cases

These are probes, reported separately from the headline metrics. Each has 20 jobs.

| Probe | Expected | Cross outcome | Single outcome |
|---|---|---|---|
| Hole moved inside tolerance | pass | 20/20 passed, 20/20 warned | 20/20 passed |
| Hole moved just outside tolerance | flag, R09 | 20/20 flagged, localised 20/20 | 0/20 flagged |
| Stale revision label, content unchanged | flag, R14 | 20/20 flagged, localised 20/20 | 0/20 flagged |
| BOM entered in inches, drawing still in mm | flag, R01 | 20/20 flagged, localised 20/20 | 0/20 flagged |

- **Hole inside tolerance.** A drill hit moved by 0.2 mm passes, because the hole position tolerance is 0.3 mm (`hole_pos_tol_mm` in `release_gate/data/tolerances.yaml`). The same hit also warns, because 0.2 mm is above `warn_fraction` (0.5) of that tolerance. A warning never fails a job.
- **Hole just outside tolerance.** A drill hit moved just beyond the tolerance is caught by R09 in 20/20 jobs.
- **Stale revision label.** A G-code revision label is changed, and nothing else. R14 blocks it. This is a policy choice. A release gate should not release files whose revision labels disagree, even when the geometry is identical. The alternative is to compare content hashes and raise a warning instead of blocking. That is a reasonable point for discussion, and it is not settled here.
- **BOM in inches.** The BOM dimensions are divided by 25.4 as if they were inches, while the drawing stays in millimetres. R01 catches the mismatch. The value looks plausible on its own, so the cross-file comparison is what finds it.

## Systemic unit error

This is a hypothesised blind spot. A CAM or export bug divides every view of one part by 25.4 at once: the outline, hole positions and diameters, BOM length and width, and the program's X, Y, I and J values all agree with each other. Feeds and depths are unchanged. The expectation was that nothing would fire.

Measured (`systemic_unit_error` in `eval/results.json`, `eval/RESULTS.md` section 6b): 20/20 flagged in cross mode (100.0%), 0/20 in single mode. Rules that fired in cross mode: R08 (20 findings) and R11 (463 findings).

The material and tool library (`release_gate/data/library.yaml`) is a source of truth that the export bug cannot rescale. A 5 mm drill is checked against a 0.197 mm hole, and the router radius taken from the library disagrees with the rescaled toolpath.

The limit: a systemic error that also rescaled the tool table would not be caught, and nor would a plausible-size error that keeps holes realistic.

## Warnings

Config `warn_fraction: 0.5` in `release_gate/data/tolerances.yaml`. R01 (per dimension) and R09 (per matched hole) emit severity `warn` when the deviation is above `warn_fraction` times the tolerance and not above the tolerance itself. Warnings never fail a job; `passed` ignores them.

Cross mode (`eval/RESULTS.md` section 1b):

- Clean and benign jobs with at least one warning: 0/180 (0.0%).
- Fault category: 20/360 jobs (5.6%) carried at least one warning.
- Held-out and any-pair held-out jobs: 0/30 each.
- Probe "hole moved inside tolerance": passed 20/20 (100.0%) and warned 20/20 (100.0%).

## Localisation

Part level: a block finding on the faulted part with an expected rule. In cross mode, every single-fault type was localised on 20/20 jobs. Multi-fault jobs localised 100/100 faults. The differing-twin held-out set localised 30/30 (either swapped part).

Feature level: a block finding whose `feature` equals the injected feature. Five fault types carry a feature: `drill_through_blind`, `moved_hole`, `transposed_digit`, `wrong_edging` and `wrong_tool`. Each was feature-localised on 20/20 jobs in cross mode, 100 jobs in total. Feature strings are `hole@(x,y)` for R09, R10 and R11 (using the drawing hole position), `edge:<name>` for R15, and `dim:length` or `dim:width` for R01.

## What it checks

The 15 rules are listed in SPEC.md. The file kinds each rule reads are shown here.

| ID | Name | Files read |
|---|---|---|
| R01 | drawing_bom_dimensions | dxf, bom |
| R02 | part_set_agreement | dxf, bom, gcode |
| R03 | bom_duplicates_quantity | dxf, bom |
| R04 | bom_material_exists | bom, library |
| R05 | bom_thickness_matches_material | bom, library |
| R06 | part_fits_sheet | bom, library |
| R07 | grain_agreement | dxf, bom |
| R08 | toolpath_within_outline | gcode, dxf |
| R09 | drill_positions_match | gcode, dxf |
| R10 | drill_depth | gcode, dxf, bom |
| R11 | tool_matches_hole | gcode, dxf, library |
| R12 | machine_limits | gcode, library |
| R13 | feed_limits | gcode, library |
| R14 | revision_agreement | dxf, bom, gcode |
| R15 | edging_agreement | dxf, bom |

R15 compares the edge banding recorded on the drawing with the BOM, one finding per differing edge. Edges are named by position: `L1` is the long edge at y=0, `L2` the long edge at y=W, `W1` the short edge at x=0 and `W2` the short edge at x=L. In the DXF, each banded edge is one LINE on a layer named `EDGE_<CODE>` (for example `EDGE_ABS1`) lying on that edge. The BOM `edging` column uses tokens such as `L1:ABS1;W2:PVC05`. Comparison is order-insensitive.

Tolerances are kept in `release_gate/data/tolerances.yaml`, not in code. Rules read them from the config. The file also lists the layer aliases that the DXF adapters accept.

The single-file baseline (`--mode single`) runs only the rules whose file list contains exactly one of dxf, bom or gcode. The library and the machine definition may be used alongside. R12 is included because it reads the material thickness from the program's own header. This makes the baseline fair: it is the best that a checker looking at one file at a time could do with the same rules.

## Architecture

- **Model.** `release_gate/models.py` holds the shared pydantic model for a job.
- **Adapters.** One adapter per format reads a file into the model: `dxf_adapter.py`, `bom_adapter.py` and `gcode_adapter.py`. The checker never reads `manifest.json`, which holds the ground truth used only by the evaluation.
- **Rules engine.** `release_gate/rules/` runs the rules and returns findings. Each finding names the job, the part, the rule, and the expected and actual values.
- **Persistence.** PostgreSQL stores check runs. Check runs are append-only: triggers reject UPDATE, DELETE and TRUNCATE on the run tables. Each file is recorded with its SHA-256 hash. The `released_snapshot` query answers three questions: what was released, at which revision, and what was checked.
- **API.** FastAPI in `release_gate/api.py`. `/check` runs a check, `/jobs` lists jobs, `/runs/{id}` returns a run's snapshot, and `/erp/export/{job_id}` returns material requirements. The ERP export is a mock. It is served only for a job whose latest run passed and whose files have not changed since that run.
- **Dashboard.** A Streamlit app in `release_gate/dashboard/app.py`.
- **Explanations.** An optional layer described below.

A real iMOS or ERP export would be another adapter; none was built.

## Dashboard

Streamlit, reading the latest run per job from PostgreSQL (or checking a jobs folder live when no database is reachable).
Screenshots taken from this build running against the 640-job evaluation corpus, which is mostly deliberately faulty jobs, so most rows fail.
Job E0441 carries two injected faults: a drill hole moved in the G-code of part P02 (shown as the red marker) and a wrong BOM thickness on P06.
Open the same view with `?job=E0441&part=E0441-P02`.

| Desktop (1440 px) | Phone (390 px) |
|---|---|
| <img src="img/dashboard-desktop.png" width="520"> | <img src="img/dashboard-mobile.png" width="220"> |

On a phone the KPI tiles stack and wide tables scroll sideways; the explanation column is reached by scrolling the findings table.

## LLM layer

The explanation layer is off by default. Without it, each finding gets a deterministic template built only from the finding's fields. It is enabled by setting `RELEASE_GATE_LLM=anthropic` and `ANTHROPIC_API_KEY`. It then calls the Anthropic SDK, with `claude-haiku-5-5` as the default model (`RELEASE_GATE_LLM_MODEL` overrides it).

The LLM never decides pass or fail. A guardrail rejects any explanation that contains a number not present in the finding's message, expected or actual fields, and the template is used instead. Job and part ids are excluded from this check.

**Guardrail result.** 112 findings (8 per rule, every rule that fired on the fault jobs, seed 2026) were explained by Claude Haiku 5.5 at low thinking effort, using the app's system prompt and the same facts message `explain.py` sends. The guardrail blocked **0/112 (0.0%)**. To confirm the guardrail is not passing everything, two notes were tampered with (one changed dimension, one invented "15 minutes"); both were blocked (2/112).

| File | Contents |
|---|---|
| `eval/llm/findings_sample.jsonl` | the 112 findings and the exact facts message for each |
| `eval/llm/explanations_haiku.jsonl` | the generated notes |
| `eval/llm/guardrail_haiku.json` | the guardrail score |

Rescore any set of notes with `python -m release_gate.eval.score_explanations eval/llm/findings_sample.jsonl <notes.jsonl>`.

**Running it with your own key.** `pip install -e ".[llm]"`, then `RELEASE_GATE_LLM=anthropic ANTHROPIC_API_KEY=sk-... release-gate eval --llm-guardrail`. This sends every fault-job finding through the Anthropic API via `explain.py` and adds the counts to `eval/results.json`. Set `RELEASE_GATE_LLM_MODEL` to try another model. Costs are billed to the key's Anthropic API account.

## Quick start

```
pip install -e ".[dev,dashboard,llm]"
release-gate generate --out jobs --n 5 --seed 1
release-gate check jobs/J001
```

`check` exits with 0 when the job passes, 1 when the gate fails, and 2 on an error such as an unreadable job folder. Options:

- `--mode single` runs the single-file baseline.
- `--db` records the run in Postgres. It needs `DATABASE_URL`, for example `postgresql://postgres@/release_gate?host=/tmp`. Without it, `--db` fails.
- `--json` prints the full result.

With Docker, `docker compose up` starts PostgreSQL, the API on port 8000 and the dashboard on port 8501.

`release-gate eval --rebuild` regenerates the 640-job corpus and writes `results.json` and `RESULTS.md` to `eval/`. It should reproduce the figures above. Run the tests with `pytest -q`.

## Evaluation design

Corpus composition, from `eval/results.json` (`corpus.counts_by_category`):

| Set | Jobs | Notes |
|---|---|---|
| Clean | 120 | No injected fault |
| Benign | 60 | 20 each: layer aliases, reordered BOM rows, rounding within tolerance |
| Fault | 360 | 260 single-fault jobs (13 types × 20) plus the 100 hard-case probe jobs, which share this category in `results.json` |
| Multi-fault | 40 | 2 faults (20 jobs) or 3 faults (20 jobs); 100 faults in total |
| Held-out, differing twins | 30 | Twin swap, twins whose holes differ |
| Held-out, any twin pair | 30 | Twin swap, any pair: 26 identical, 4 differing |
| Total | 640 | |

Hard-case probes (5 probes, 20 jobs each, 100 jobs; offsets 0.2 mm and 0.4 mm set in `release_gate/eval/corpus.py`) are inside the Fault row above but are reported separately and never counted in the headline metrics.

The corpus uses seed 2026. The checker never reads `manifest.json`, so the ground truth is used only for scoring.

Per-fault detection from `eval/RESULTS.md` section 4:

| Fault type | n | Detected, cross | Detected, single |
|---|---|---|---|
| drill_through_blind | 20 | 20/20 (100.0%) | 0/20 (0.0%) |
| duplicated_part | 20 | 20/20 (100.0%) | 0/20 (0.0%) |
| missing_part | 20 | 20/20 (100.0%) | 0/20 (0.0%) |
| moved_hole | 20 | 20/20 (100.0%) | 0/20 (0.0%) |
| part_larger_than_sheet | 20 | 20/20 (100.0%) | 20/20 (100.0%) |
| rotated_grain | 20 | 20/20 (100.0%) | 1/20 (5.0%) |
| stale_revision | 20 | 20/20 (100.0%) | 0/20 (0.0%) |
| toolpath_off_part | 20 | 20/20 (100.0%) | 0/20 (0.0%) |
| transposed_digit | 20 | 20/20 (100.0%) | 2/20 (10.0%) |
| unit_error | 20 | 20/20 (100.0%) | 20/20 (100.0%) |
| wrong_edging | 20 | 20/20 (100.0%) | 0/20 (0.0%) |
| wrong_thickness | 20 | 20/20 (100.0%) | 20/20 (100.0%) |
| wrong_tool | 20 | 20/20 (100.0%) | 0/20 (0.0%) |

Multi-fault jobs: cross detected 40/40 (100.0%) of jobs and localised 100/100 (100.0%) of faults. Single detected 22/40 (55.0%) of jobs and localised 23/100 (23.0%) of faults.

## Performance

Measured on the machine that produced `eval/results.json` (`runtime_ms` and `performance`).

| Measure | Result |
|---|---|
| Load plus cross check, mean per job (640 jobs) | 55.2 ms (load 50.9 ms, cross 4.4 ms) |
| Single check, mean per job | 0.1 ms (0.09 ms) |
| `POST /check` (mode cross), in-process FastAPI TestClient, 120 requests, each run recorded in the database | mean 85.6 ms, p50 79.4 ms, p95 115.6 ms; status 200 for 120/120 |
| Database size after the `--db` run | 16.1 MB |
| Cross runs recorded in the database | 640 (run ids 1 to 640) |

The API timings include database writes: the 120 `/check` requests recorded 120 runs.

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request. It starts PostgreSQL 16, installs the package, initialises the database, and runs `pytest -q`. It then runs `release-gate eval --rebuild` on the synthetic corpus and `python -m release_gate.eval.gate eval/results.json`, which checks three regression guards:

- No clean or benign job is blocked in cross mode (allowed: 0).
- Every single-fault type is detected in cross mode at 100%.
- The differing-twin held-out set is detected in cross mode at 100%.

These guards check for regressions against known behaviour. They are not quality claims, and they say nothing about performance on real jobs. The workflow also generates three sample jobs and runs a check on one of them.

## Limitations

- The data is synthetic, from one parametric generator. The rules and the generator share the author's assumptions, so the results show consistency with those assumptions, not performance on real jobs.
- 2D only. Rectangular panels only.
- The G-code is a simplified dialect: G0, G1, G2, G3 and G81 only, with no canned cycles beyond G81 and no tool radius compensation (G41/G42).
- There is no iMOS format and no real ERP. The ERP export is a mock.
- There is no nesting or sheet optimisation. The estimated sheet count in the mock ERP export uses a fixed utilisation factor.
- Edging is checked between drawing and BOM only; edge-band thickness and the edgebander program are not modelled.
- The tolerances are illustrative, not taken from a real shop.

## What this project is

A small pre-release checker built on synthetic joinery data. It is not iMOS experience or manufacturing experience.

## Repository layout

```
release-gate/
├── .github/workflows/ci.yml
├── eval/
│   ├── corpus/            # generated synthetic jobs and corpus_index.json
│   ├── RESULTS.md
│   └── results.json
├── release_gate/
│   ├── adapters/          # DXF, BOM and G-code readers
│   ├── dashboard/         # Streamlit app
│   ├── data/              # library.yaml, tolerances.yaml
│   ├── db/                # schema.sql, store.py
│   ├── eval/              # corpus builder, evaluation harness and gate.py
│   ├── faults/            # fault injectors and benign variants
│   ├── generator/         # cabinet job generator and file writers
│   ├── rules/             # R01-R15 and the engine
│   ├── api.py
│   ├── cli.py
│   ├── config.py
│   ├── explain.py
│   ├── library.py
│   └── models.py
├── tests/                 # pytest suite
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
├── SPEC.md
└── .env.example
```
