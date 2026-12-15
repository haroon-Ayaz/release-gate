# release-gate — build contract (for workers)

Pre-release checker that cross-validates DXF drawings, BOM/cutting-list CSVs and G-code
for synthetic bespoke-joinery jobs. Python 3.11+. Package `release_gate/`.
`release_gate/models.py` is the shared contract — import from it, never edit it.

## Hard rules for every worker
- Only create/edit the files you own (listed per worker below). If you need something from
  another worker's module, code against the signature in this spec; in tests, build inputs
  yourself (construct models directly or write small fixture files) — do not wait for them.
- Every module gets pytest tests in `tests/test_<area>_*.py`. Tests must pass with
  `pytest -q` from the repo root. Deterministic: fixed seeds, no network.
- No claims of real iMOS, ERP, or manufacturing data anywhere. Synthetic only.
- Keep dependencies to: pydantic, ezdxf, pyyaml, fastapi, uvicorn, httpx, psycopg[binary],
  streamlit, matplotlib, pandas, anthropic, pytest. Standard library otherwise.
- Postgres for tests: `DATABASE_URL=postgresql://postgres@/release_gate?host=/tmp` (running locally).

## Job folder layout
```
jobs/J001/
  manifest.json            # ground truth (Manifest model) — the CHECKER NEVER READS THIS
  bom.csv
  drawings/J001-P01.dxf ...
  gcode/J001-P01.nc ...
```
Part ids: `{job_id}-P{nn:02d}`. Revisions: single uppercase letter, "A".."F".

## File formats (exact)

### bom.csv
Header (this order; adapters must read by column NAME so reordered columns still work):
`part_id,description,material,length_mm,width_mm,thickness_mm,quantity,edging,grain,revision`
Numbers written with up to 1 decimal place. One row per part_id normally.

### DXF (ezdxf, R2010, units mm: `$INSUNITS = 4`)
- Header custom vars (`doc.header.custom_vars`): `PART_ID`, `REVISION`, `QUANTITY`, `JOB_ID`.
- Layer `OUTLINE`: one closed LWPOLYLINE rectangle (0,0)-(L,0)-(L,W)-(0,W).
- Holes: CIRCLE entities (centre = hole position, radius = diameter/2) on layer
  `DRILL_D{diameter}_Z{depth}` with numbers formatted like `DRILL_D5_Z12`, `DRILL_D8_Z12.5`
  (strip trailing ".0").
- Layer `GRAIN`: one LINE whose direction gives grain angle (0° along X, 90° along Y).
  Omitted when the part has grain "N".
- Layer aliases (benign variation, must be accepted): `OUTLINE` == `PROFILE` == `CUT_OUTER`;
  `DRILL_` prefix == `BORE_` prefix. Aliases live in config (`tolerances.yaml` -> `layer_aliases`).

### G-code (.nc), one file per part
```
(JOB J001)
(PART J001-P01)
(REV A)
(MATERIAL MFC18-WHT)
G21 G90
T1 M6
S18000 M3
G0 Z20.000
... profile: G0 to start, G1 plunge to Z-(thickness+0.5), G1/G2/G3 around the part ...
G0 Z20.000
T5 M6
G81 X32.000 Y37.000 Z-12.000 R5.000 F1500
X64.000 Y37.000                 (modal G81 repeat: only X/Y given)
G80
G0 Z20.000
M30
```
- Profile = outside contour offset by router radius r: straight G1 edges with G3 (CCW) quarter
  arcs of radius r at each corner, I/J incremental from arc start. Cut depth = thickness + 0.5
  (spoilboard allowance), cut feed 6000, plunge feed 2000.
- Feeds `F` are modal. Coordinates absolute (G90). `G20` = inch: adapter multiplies X/Y/Z/I/J/F by 25.4
  and sets `units_declared="inch"`.
- Drilling: one tool block per drill diameter. G81 with Z negative depth, R retract, F feed.

## Library (`release_gate/data/library.yaml`, loaded by `release_gate.library.load_library(path=None) -> Library`)
Materials (at least): `MFC18-WHT` 18mm 2800x2070 grained=False, `MFC18-OAK` 18mm 2800x2070
grained=True, `MDF18` 18mm 2440x1220 False, `MDF12` 12mm 2440x1220 False, `PLY15-BIR` 15mm
2440x1220 True, `HDF3` 3mm 2440x1220 False (backs).
Tools: T1 router 8mm (feed max 9000, depth max 30), T2 router 12mm (9000, 30),
T5 drill 5mm (3000, 35), T8 drill 8mm (3000, 35), T35 drill 35mm hinge cup (2000, 14),
T10 drill 10mm (3000, 35). Machine: bed 3100 x 1600, max_z_depth 40, safe_z 20.
Edge bands: `ABS1`, `ABS2`, `PVC05`.

## Config (`release_gate/data/tolerances.yaml`, `release_gate.config.load_config(path=None) -> Config`)
Pydantic `Config` (defined in `release_gate/config.py`) with defaults:
`dim_tol_mm: 0.5`, `hole_pos_tol_mm: 0.3`, `depth_tol_mm: 0.2`, `toolpath_tol_mm: 0.5`,
`spoilboard_allowance_mm: 1.0`, `layer_aliases: {OUTLINE: [PROFILE, CUT_OUTER], DRILL_: [BORE_]}`.
Tolerances live in config, never hard-coded in rules.

## Module signatures (code against these)
- `release_gate.library.load_library(path: str|None=None) -> Library`
- `release_gate.config.load_config(path: str|None=None) -> Config`
- `release_gate.generator.cabinet.generate_job(job_id: str, seed: int, library: Library) -> JobPackage`
  (internally consistent; 6–10 parts: 2 sides, top, bottom, back (HDF3), 1–3 shelves, 0–2 doors)
- `release_gate.generator.writers.write_job(pkg: JobPackage, out_dir: str, layer_style: str="default") -> None`
  (writes bom.csv, drawings/*.dxf, gcode/*.nc; `layer_style="alias"` uses alias layer names)
- `release_gate.adapters.load_job(job_dir: str) -> JobPackage` (reads the three formats, fills
  `file_hashes` with sha256 of every file read; ignores manifest.json)
- `release_gate.faults.inject.FAULTS: dict[str, Callable[[JobPackage, random.Random, Library], InjectedFault]]`
  (mutates pkg in place, returns ground truth)
- `release_gate.faults.inject.BENIGN: dict[str, Callable[[JobPackage, random.Random], str]]`
- `release_gate.faults.inject.held_out_twin_swap(pkg, rng, library) -> InjectedFault`
- `release_gate.rules.engine.run_checks(pkg: JobPackage, library: Library, config: Config, mode: str="cross") -> CheckResult`
- `release_gate.rules.engine.RULES: list[RuleSpec]` where RuleSpec has `rule_id, name, files: set[str], func`
- `release_gate.db.store`: `connect(url=None)`, `init_schema(conn)`, `record_run(conn, job_dir, pkg, result) -> int`,
  `latest_run(conn, job_id) -> dict|None`, `list_jobs(conn) -> list[dict]`, `run_findings(conn, run_id) -> list[dict]`

## Rules (R01–R14)
`files` = which file kinds the rule reads. **Single-file baseline** (`mode="single"`) runs only
rules whose `files` has exactly one of {dxf,bom,gcode} (library/machine allowed alongside).

| id | name | files | catches |
|---|---|---|---|
| R01 | drawing_bom_dimensions | dxf,bom | outline L/W vs BOM L/W beyond dim_tol |
| R02 | part_set_agreement | dxf,bom,gcode | part in one file but missing from another |
| R03 | bom_duplicates_quantity | dxf,bom | duplicate BOM rows; BOM qty != drawing QUANTITY |
| R04 | bom_material_exists | bom,library | unknown material code; unknown edge band |
| R05 | bom_thickness_matches_material | bom,library | BOM thickness != library thickness |
| R06 | part_fits_sheet | bom,library | part (grain-aware) larger than sheet |
| R07 | grain_agreement | dxf,bom | BOM grain vs drawing GRAIN marker disagree |
| R08 | toolpath_within_outline | gcode,dxf | router path outside outline + r + toolpath_tol, or inside outline (part cut undersize) |
| R09 | drill_positions_match | gcode,dxf | each drawing hole needs a drill hit within hole_pos_tol and vice versa |
| R10 | drill_depth | gcode,dxf,bom | drill depth != drawing depth (depth_tol) or > board thickness (breakthrough on blind hole) |
| R11 | tool_matches_hole | gcode,dxf,library | drill tool diameter != hole diameter; tool not in library |
| R12 | machine_limits | gcode,library | any XY outside bed, any Z deeper than max_z_depth or deeper than thickness+spoilboard for router |
| R13 | feed_limits | gcode,library | feed > tool max |
| R14 | revision_agreement | dxf,bom,gcode | revision differs between the three files for a part |

Note R12 uses material thickness from the program's MATERIAL header (single-file legitimate).
Each Finding names job, part, rule, expected and actual.

## Fault catalogue (W2 implements; `expected_rules` in brackets)
transposed_digit [R01] · wrong_thickness [R05] · missing_part [R02] · duplicated_part [R03] ·
stale_revision [R14] · moved_hole (>2mm, gcode only) [R09] · drill_through_blind (gcode depth > thickness) [R10] ·
wrong_tool (drill block uses a different-diameter drill) [R11] · toolpath_off_part (profile shifted ≥5mm) [R08] ·
rotated_grain (BOM grain L<->W) [R07] · part_larger_than_sheet (consistent across all 3 files) [R06] ·
unit_error (G20 header, numbers left as mm) [R08,R12]
Benign (must PASS): rounding_within_tolerance (BOM dims ±≤0.2, drill XY ±≤0.1),
reordered_bom_rows, layer_aliases (written with layer_style="alias").
Held-out (rules NOT written for it): twin_swap — two parts with the same material and outline
size have their G-code programs swapped (headers relabelled so each file claims the other's part id).

---
# v2 addendum (second build round)

Contract changes in models.py (backwards compatible, all defaulted): `DrawingPart.edging`,
`Finding.feature`, `InjectedFault.feature`, Manifest categories `held_out_any` and `probe`.

## Edging (new)
- Edge names: `L1` = long edge at y=0, `L2` = long edge at y=W, `W1` = short edge at x=0, `W2` = short edge at x=L.
- Canonical edging string: tokens `EDGE:CODE` joined by `;`, sorted by edge name (L1,L2,W1,W2), e.g. `L1:ABS1;W2:PVC05`; "" = none.
  BOM `edging` column uses it. Comparison must parse tokens (order-insensitive), never compare raw strings.
- DXF: one LINE per banded edge on layer `EDGE_<CODE>` (e.g. `EDGE_ABS1`) lying exactly on that edge of the outline.
  Alias (layer_style="alias"): `EDGEBAND_<CODE>`. Config `layer_aliases` gains `EDGE_: [EDGEBAND_]`.
- Adapter derives the edge name from the line's position (on y=0 → L1, y=W → L2, x=0 → W1, x=L → W2, within 0.5 mm) and fills `DrawingPart.edging` canonically.
- Generator: doors all four edges banded; shelves front edge (L1); sides/top/bottom front edge (L1); backs none. Codes from library edge_bands.
- Rule **R15 edging_agreement** (files dxf,bom): per part, drawing edging vs BOM edging; one finding per differing edge, `feature="edge:<name>"`.

## Warning tier (new)
Config `warn_fraction: 0.5`. R01 (per dimension) and R09 (per matched hole) emit severity **"warn"** when the deviation is
> warn_fraction × tolerance and ≤ tolerance. Warnings never fail a job (`passed` ignores them).

## Feature-level localisation (new)
R09/R10/R11 set `feature="hole@(x,y)"` using the DRAWING hole position (1 decimal); R15 sets `edge:<name>`;
R01 sets `dim:length` / `dim:width`. Fault injectors set `InjectedFault.feature` the same way where the fault has a feature.

## New faults / probes
- Fault `wrong_edging` [R15]: change one edge's code in the BOM to another library code, or remove one banded edge from the BOM.
- Probe `systemic_unit_error`: a CAM/export bug — ALL three views of one part divided by 25.4 consistently (outline, holes positions AND diameters, BOM length/width, all program XY/I/J, feeds unchanged, depths unchanged); expected_rules [] — we measure whether anything fires (the known blind spot).
- Held-out `held_out_any_twin_swap(pkg, rng, library)`: like the twin swap but chooses ANY twin pair (identical or not), category `held_out_any`.
