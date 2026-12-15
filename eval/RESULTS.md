# release-gate evaluation results

Corpus: 640 synthetic jobs (seed 2026), categories: benign 60, clean 120, fault 360, held_out 30, held_out_any 30, multi_fault 40. All jobs are synthetic; no real iMOS, ERP or manufacturing data.

Job flagged = `passed` is false (any block finding). `cross` = all rules, `single` = single-file rules only.

## 1. False-block rate (clean + benign, must PASS)

| Set | cross | single |
|---|---|---|
| clean + benign (all) | 0/180 (0.0%) | 0/180 (0.0%) |
| clean only | 0/120 (0.0%) | 0/120 (0.0%) |

| Benign type | cross | single |
|---|---|---|
| layer_aliases | 0/20 (0.0%) | 0/20 (0.0%) |
| reordered_bom_rows | 0/20 (0.0%) | 0/20 (0.0%) |
| rounding_within_tolerance | 0/20 (0.0%) | 0/20 (0.0%) |

## 1b. Warnings (cross mode; warn findings never fail a job)

| Category | n | jobs with >=1 warn | total warn findings |
|---|---|---|---|
| benign | 60 | 0/60 (0.0%) | 0 |
| clean | 120 | 0/120 (0.0%) | 0 |
| fault | 360 | 20/360 (5.6%) | 20 |
| held_out | 30 | 0/30 (0.0%) | 0 |
| held_out_any | 30 | 0/30 (0.0%) | 0 |
| multi_fault | 40 | 0/40 (0.0%) | 0 |

- Clean + benign with >=1 warn: 0/180 (0.0%)
- moved_hole_inside_tol probe (n=20): passed 20/20 (100.0%), warned 20/20 (100.0%)

## 2. Cross vs single gap

Single-fault detection overall: cross 260/260 (100.0%), single 63/260 (24.2%), gap +75.8 pp.

Fault types caught more often by cross: drill_through_blind, duplicated_part, missing_part, moved_hole, rotated_grain, stale_revision, toolpath_off_part, transposed_digit, wrong_edging, wrong_tool.

## 3. Held-out, differing twins (twin_swap, no rule written for it)

- Detected (job flagged): cross 30/30 (100.0%), single 0/30 (0.0%)
- Localised to either swapped part: cross 30/30 (100.0%), single 0/30 (0.0%)
- Rules that fired (cross, all findings): R09 x288.
- Twin census (clean jobs): 428 pairs; 346 (80.8%) identical hole patterns (swap undetectable and physically harmless); 82 (19.2%) differ (the swaps this test uses).

## 3b. Held-out, any twin pair (identical programs allowed)

- Pairs swapped: 30; identical drawing hole sets: 26; differing: 4
- Detected (job flagged): cross 4/30 (13.3%), single 0/30 (0.0%)
- Detected, identical twins: cross 0/26 (0.0%); differing twins: cross 4/4 (100.0%)
- Rules that fired (cross, all findings): R09 x48.

## 4. Per-fault detection and localisation

| Fault type | n | detected cross | detected single | localised cross | localised single | feature-localised cross (jobs with feature) |
|---|---|---|---|---|---|---|
| drill_through_blind | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) |
| duplicated_part | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | n/a (no feature) |
| missing_part | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | n/a (no feature) |
| moved_hole | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) |
| part_larger_than_sheet | 20 | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | n/a (no feature) |
| rotated_grain | 20 | 20/20 (100.0%) | 1/20 (5.0%) | 20/20 (100.0%) | 0/20 (0.0%) | n/a (no feature) |
| stale_revision | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | n/a (no feature) |
| toolpath_off_part | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | n/a (no feature) |
| transposed_digit | 20 | 20/20 (100.0%) | 2/20 (10.0%) | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) |
| unit_error | 20 | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | n/a (no feature) |
| wrong_edging | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) |
| wrong_thickness | 20 | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | 20/20 (100.0%) | n/a (no feature) |
| wrong_tool | 20 | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) | 0/20 (0.0%) | 20/20 (100.0%) |
| **all single-fault jobs** | 260 | 260/260 (100.0%) | 63/260 (24.2%) |  |  |  |

Part-level localisation: a finding on the faulted part with an expected rule. Feature-level: additionally a block finding whose `feature` equals the injected feature.

## 5. Multi-fault (2 or 3 faults, different parts)

- Job detected: cross 40/40 (100.0%), single 22/40 (55.0%)
- Per injected fault localised: cross 100/100 (100.0%), single 23/100 (23.0%)

## 6. Hard-case probes (reported separately, not in headline metrics)

| Probe | n | expected | cross outcome | single outcome | localised cross | localised single |
|---|---|---|---|---|---|---|
| moved_hole_inside_tol | 20 | pass | 20/20 (100.0%) passed | 20/20 (100.0%) passed | n/a | n/a |
| moved_hole_just_outside_tol | 20 | flag, R09 | 20/20 (100.0%) flagged | 0/20 (0.0%) flagged | 20/20 (100.0%) | 0/20 (0.0%) |
| stale_label_unchanged_content | 20 | flag, R14 | 20/20 (100.0%) flagged | 0/20 (0.0%) flagged | 20/20 (100.0%) | 0/20 (0.0%) |
| unit_error_plausible | 20 | flag, R01 | 20/20 (100.0%) flagged | 0/20 (0.0%) flagged | 20/20 (100.0%) | 0/20 (0.0%) |
| systemic_unit_error | 20 | measure | 0/20 (0.0%) passed | 20/20 (100.0%) passed | n/a | n/a |

systemic_unit_error was hypothesised as a blind spot (all three files agree); it is caught because tool diameters and router radius come from the library, which the export bug cannot rescale.

## 6b. Systemic unit error (known blind spot; expected: nothing fires)

- n=20; detected cross 20/20 (100.0%), single 0/20 (0.0%)
- Rules that fired, cross: R08 x20, R11 x463; single: none.

## 7. Runtime (mean per job)

- load + cross check: 55.2 ms (load 50.9 ms, cross 4.4 ms)
- single check: 0.1 ms

## 8. Performance

- POST /check (mode cross), FastAPI TestClient, in-process: 120 requests over the clean jobs, status codes {'200': 120}, runs recorded in DB: 120
- mean 85.6 ms, p50 79.4 ms, p95 115.6 ms

## Database

- Cross runs recorded: 640
- Database size after the --db run: 16.1 MB
