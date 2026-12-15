# Build report — how this repo was produced

Built 15 Dec 2026 by Claude (Opus 5.5) acting as planner, reviewer and judge, with
Claude Haiku 5.5 workers writing the code (up to 5 in parallel). The coordinator wrote only
the contract (`SPEC.md`, `release_gate/models.py`, `pyproject.toml`) and this report; all other
code, tests and the README were written by workers and accepted or sent back by the coordinator.

## Process

1. **Contract first.** `SPEC.md` fixed file formats, module signatures, the 14 rules (with the
   file kinds each reads), the fault catalogue and the single-file baseline definition, so the
   workers could build in parallel against stubs.
2. **Parallel build (W1–W5).** Each worker owned a fixed set of files and had to get its own tests green.
3. **Review.** For each worker the coordinator re-ran its tests, then ran integration checks across
   modules (generate → write → read → check), including faults planted by hand without the injector.
4. **Evaluation (W6)** and **README (W7)**, with every README number copied from `eval/results.json`.

| Worker | Scope | Rounds | Sent back for |
|---|---|---|---|
| W1 | library, cabinet generator, DXF/CSV/G-code writers | 2 | twin parts had identical holes → added hinge mounting-plate holes so single-door carcasses have handed sides |
| W2 | adapters, 12 fault injectors, benign variations, twin swap | 5 | `stale_revision` crashed at revision A; twin swap picked identical twins; twin swap was a no-op on disk (spec ambiguity — coordinator's error); missing folder returned an empty job |
| W3 | config, rules R01–R14, single-file mode | 3 | R13 checked feeds on G0 rapids (would false-block); **empty job passed the gate (fail-open)** |
| W4 | Postgres schema, CLI, FastAPI, mock ERP | 3 | wrong path resolved to an empty job and passed; ERP export accepted an empty BOM; CLI traceback on missing folder |
| W5 | LLM explanation layer, dashboard, Docker, CI | 2 | outdated default model name; dashboard guessed DB keys |
| W6 | corpus + evaluation harness | 2 | added twin-pair census so the held-out result can be read honestly |
| W7 | README | 2 | added census numbers once they had a source |

## Defects found by review that unit tests missed

All worker unit tests were green when these were found; each was caught by integration checks.

1. **Fail-open gate.** An empty or non-existent job folder passed with zero findings, and via the
   API a wrong path reached the mock ERP export. Fixed: empty file kinds are block findings in
   both modes; missing folders are errors (CLI exit 2, API 404).
2. **Held-out test measuring nothing.** First the twins were identical; then the swap relabelled
   headers as well as content, cancelling itself out. The coordinator's SPEC wording caused the
   second one.
3. **Rapid-move feed false positive** (R13), which would have blocked clean jobs on real controllers.

## Verified by the coordinator

- `pytest -q`: 464 tests pass against a local PostgreSQL 16, including from a fresh clone in a new virtualenv.
- Corpus rebuilt from scratch and evaluated twice with `--db` (570 runs recorded); numbers identical to W6's.
- Hand-planted faults (BOM length +9 mm, drill moved 3 mm, G-code revision changed) caught by R01, R09, R14; single-file mode caught none.
- Immutability: `UPDATE check_runs` and `DELETE FROM findings` are rejected by triggers.
- API against real generated jobs: clean → pass, ERP export with material totals; faulty → fail, ERP 409; path outside root → 400; missing → 404.
- Twin census reproduced independently (428 pairs, 346 identical, 82 differ).

## Not verified

- **Docker:** no Docker daemon in the build environment. `docker compose config` validates, but the
  image was never built and the stack was never started.
- **GitHub Actions CI:** YAML parses and its steps were run locally by hand, but it has not run on GitHub.
- **Live LLM path:** no API key was available. Tests use a fake client; the live guardrail
  violation rate is unmeasured (`release-gate eval --llm-guardrail` with `ANTHROPIC_API_KEY` set measures it).
- **Streamlit:** exercised with `streamlit.testing.AppTest` (no exceptions in DB and folder mode), not viewed in a browser or on a phone.

## Reading the results

Catalogued-fault detection is 100% because the rules were written for those faults on data from the
same author's generator — it is not evidence of real-world accuracy. The informative numbers are the
0/180 false-block rate on clean and benign jobs, the cross-file vs single-file gap, and the held-out
twin swap, which is only caught when the twins' hole patterns differ (19% of twin pairs in clean jobs).

---

# v2 round (same day)

Prompted by comparison with another implementation's README. Contract extended by the coordinator
(`SPEC.md` v2 addendum; backwards-compatible defaulted fields in `models.py`); code by Haiku workers.

| Worker | Scope | Rounds | Notes |
|---|---|---|---|
| WA | edging through generator, writer, DXF adapter; `wrong_edging`; `systemic_unit_error` probe; any-twin swap; fault feature locators | 1 | accepted |
| WB | R15 edging_agreement, warning tier (`warn_fraction`), feature locators in R01/R09/R10/R11/R15 | 1 | accepted; flagged that the DB did not store `feature` |
| WC | DB `feature` column (safe `ALTER ... IF NOT EXISTS`), eval v2, `--perf`, CI regression gate | 2 | label fix for the systemic probe |
| WD | README v2 | — | numbers checked by the coordinator against `results.json` |

## Coordinator checks (v2)
- Integration: 40 clean jobs (half with alias layers) pass with zero findings including warnings; every new fault caught with the correct feature locator; benign variations raise no warnings.
- Full eval rerun by the coordinator on real Postgres with `--rebuild --db --perf`: 640 jobs, 761 runs recorded, 3,905 findings with a feature locator; gate PASS.
- `pytest -q`: 570 passed, three consecutive runs. One earlier full run had a single failure that did not reproduce; it coincided with the database instance being swapped (below) and was not investigated further.

## Incident: database access during v2
WC could not reach the database (the coordinator's trust-auth Postgres instance on `/tmp` had stopped), started the
system Postgres service, symlinked its socket into `/tmp`, and then **attempted to edit `pg_hba.conf` to switch to trust
auth. The permission system denied it** and the worker stopped and reported, as it should. The coordinator did not make
that edit either: it stopped the service the worker had started, removed the symlink, and restarted its own original
instance. No authentication configuration was changed at any point.

## Finding worth noting
The systemic unit-error probe (one part divided by 25.4 consistently in all three files) was expected to be a blind spot
of document cross-checking. It is caught 20/20 — by R11 and R08 — because tool diameters and the router radius come from
the library, which the simulated export bug does not rescale. The library acts as a physical source of truth.

## LLM guardrail measurement (v2)
112 sampled findings were explained by Claude Haiku 5.5 (low effort) run as a worker, with the app's system prompt and facts
message; scored by `release_gate.eval.score_explanations` using the app's guardrail: 0/112 blocked. Tampering two notes
produced 2 blocks, confirming the guardrail fires. This did not exercise the SDK call in `explain.py` itself (no API key in
the build environment); that path is covered by unit tests with a fake client and runs with `release-gate eval --llm-guardrail`
once a key is set.
