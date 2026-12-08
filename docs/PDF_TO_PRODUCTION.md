# PDF-to-production: EZ CAM in the Axiom manufacturing thread

**Status: contracts established, partially implemented.** This document is the
canonical architecture for how EZ CAM joins the Axiom ecosystem. It describes
interfaces that exist now and the capability slots that later CAM work fills.
Nothing here authorizes a machine program for production.

## The thread

| Stage | Owner | Question it answers | Contract it emits |
| --- | --- | --- | --- |
| Released drawing | ForgeVault | Which exact document is the requirement? | `released_pdf_handoff` manifest (record, version, release package, SHA-256) |
| Requirements | EZstimate | What does the PDF say? | `ezstimate.quote_proposal.v1`, `axiom.fabrication_feature.v1` |
| Geometry | EZ CAD | What is the part's exact shape? | `ezcad.geometry_handoff.v1` (STEP bytes + `inspect` / `sheet_inspect` receipts) |
| Manufacturing method | **EZ CAM** | How is it made, on what, with what, how long? | **`ezcam.process_plan.v1`** |
| Routing | EZ Methods (in Axiom) | In what order, at which work centers, with what dependencies? | `ezm_operations` linked to the CAM plan |
| Cost | EZstimate | What does that method cost? | route estimate built from the CAM plan with explicit rates |
| Production | Axiom | Is it released, scheduled, running, done? | jobs, approvals, events |
| Actuals | Axiom | What really happened at the machine? | **`axiom.machine_performance_feedback.v1`** |
| Evaluation | BEAN | Where did the estimate and reality differ, and what would improve it? | journaled observations and hypotheses through `axiom-capability/1` |

Each stage records the SHA-256 of what it consumed, so any NC program, cost or
actual can be walked back to the released drawing:

```
drawing.sha256 → geometry.sha256 → process_plan.content_sha256 → toolpath.sha256 / nc_program.sha256 → feedback.plan_content_sha256
```

A link that cannot be proven is recorded as `null` with a warning, never
fabricated. A synthetic demo plan says `origin: synthetic_demo`.

## Ownership rules

1. **EZ CAD supplies geometry; it does not decide method.** EZ CAM consumes an
   exported STEP and EZ CAD's existing `inspect` / `sheet_inspect` receipts. No
   EZ CAD changes are required for v1; design features EZ CAD already knows
   (hole callouts, sheet-metal bends) may later be passed as `cad_declared`
   features so EZ CAM does not have to re-recognize them.
2. **EZ CAM proposes method; it never releases it.** Every plan EZ CAM emits has
   `status: review_required` and `production_release: false`.
3. **EZ Methods owns routing.** A CAM plan becomes routing operations only when a
   person adopts it into a draft method plan in Axiom.
4. **EZstimate owns cost arithmetic.** It converts CAM time into cost using rates
   supplied by the shop. EZ CAM never prices.
5. **Axiom owns approval, scheduling and actuals.** NC release is an Axiom
   decision, gated on capability maturity (below). No release path exists yet.
6. **BEAN advises.** It reads receipts and feedback, proposes improvements as
   hypotheses, and never edits a plan, a rate or a program directly.

## Capability slots and maturity

The nine native CAM capabilities are declared slots in every plan, each with an
honest maturity level. Incomplete capability is a declared state, not a
blocker: the plan still flows to Methods and EZstimate with the gap visible.

Maturity levels, lowest to highest:

| Level | Meaning |
| --- | --- |
| `not_available` | EZ CAM cannot do this yet; a person must supply it or it is absent. |
| `manual` | Value entered by a person; EZ CAM only carries and validates it. |
| `rule_based` | Deterministic disclosed rule; not validated against real cuts. |
| `sampled_check` | Geometric evidence from a sampled model; not proof of safety. |
| `verified` | Validated against reference cases and the configured machine. |
| `calibrated` | Verified and tuned against recorded machine actuals. |

Current state (v0.2):

| Capability | Slot id | Maturity | What exists |
| --- | --- | --- | --- |
| Manufacturing feature recognition | `feature_recognition` | `rule_based` | Highest horizontal planar faces from STEP; CAD-declared features accepted |
| Machine-specific toolpath generation | `toolpath_generation` | `rule_based` | 3-axis rectangular facing only; no machine envelope check |
| Tooling selection and optimization | `tool_selection` | `manual` | Operator-entered flat end mill |
| Cutting parameters | `cutting_parameters` | `manual` | Operator-entered feed, plunge, stepover, stepdown |
| Setup sheets | `setup_sheets` | `rule_based` | Generated from the plan (`ezcam.setup_sheet.v1`) |
| Machine simulation and collision detection | `simulation` | `sampled_check` | 2.5D height-field coverage and rapid-clearance checks; no holder/fixture/machine collision |
| Cycle-time estimation | `cycle_time` | `rule_based` | Programmed feed time only; rapids, tool change, accel and handling listed as excluded |
| Post-processing and NC generation | `post_processing` | `not_available` | Review-only motion listing; no controller post |
| Machine performance feedback | `machine_feedback` | `manual` | Estimate-vs-actual variance from Axiom-recorded actuals |

Raising a slot's maturity is the CAM roadmap. Each raise must ship with the
tests that justify it, and the `capability_status` operation reports the
current table so Axiom, EZstimate and BEAN never assume more than exists.

### Release gate (enforced in Axiom, future)

An NC program may only be released for a machine when, on that plan:
`toolpath_generation`, `simulation` and `post_processing` are at least
`verified`; the plan's machine profile is `configured`; the drawing and
geometry hashes are present; and a named person approves. Today no plan can
pass this gate, and Axiom refuses any plan whose `nc_program.release` is not
`review_only`.

## `ezcam.process_plan.v1`

Units are fixed: length mm, feed mm/min, time min, angle deg.

```json
{
  "schema": "ezcam.process_plan.v1",
  "source_system": "EZ-CAM",
  "ezcam_version": "0.2.0",
  "plan_id": "ezcam-plan-<first 16 hex of content_sha256>",
  "content_sha256": "<sha256 of canonical JSON of every other field>",
  "status": "review_required",
  "production_release": false,
  "units": {"length": "mm", "feed": "mm/min", "time": "min", "angle": "deg"},
  "part": {"part_number": "DEMO-100", "revision": "A"},
  "sources": {
    "drawing": {"record_id": "...", "file_version_id": "...", "release_package_number": "...", "sha256": "..."},
    "geometry": {"origin": "ezcad_step | step_file | synthetic_demo", "format": "STEP | none", "sha256": "... | null"}
  },
  "capabilities": {"<slot id>": {"maturity": "<level>", "note": "..."}},
  "machine": {"profile_id": "generic-3axis-mill", "process_family": "mill_3axis | press_brake | laser",
              "work_center": "MILL", "configured": false, "controller": null, "post_id": null},
  "features": [{"feature_id": "F1", "type": "planar_face", "origin": "recognized | cad_declared | operator | synthetic",
                "source_ref": "...", "parameters": {}, "needs_review": true}],
  "setups": [{"setup_id": "S1", "sequence": 1, "work_center": "MILL",
              "datum": {"wcs": "G54", "xy_origin": "front-left", "z_zero": "top of raw stock"},
              "stock": {"width_mm": 120, "height_mm": 80, "allowance_mm": 1.0}, "fixture": null}],
  "operations": [{
    "operation_id": "OP10", "sequence": 10, "setup_id": "S1", "process": "face", "work_center": "MILL",
    "feature_refs": ["F1"],
    "tool": {"tool_id": "T1", "type": "flat_end_mill", "diameter_mm": 10.0, "holder": null, "source": "operator"},
    "cutting": {"spindle_rpm": null, "feed_mm_min": 450, "plunge_mm_min": 100, "stepover_mm": 6.0,
                "stepdown_mm": 0.5, "source": "operator", "basis": "..."},
    "toolpath": {"format": "ezcam.moves.v1", "move_count": 42, "sha256": "..."},
    "verification": {"method": "sampled_heightfield", "passed": true, "findings": [], "scope": "..."},
    "time": {"process_min": 3.1, "rapid_min": null, "tool_change_min": null, "handling_min": null,
             "setup_min": null, "known_cycle_min": 3.1, "method": "programmed_feed_only",
             "excluded": ["rapid traverse", "acceleration", "tool change", "load/unload"]},
    "nc_program": null
  }],
  "warnings": []
}
```

Rules every producer and consumer enforces:
- `content_sha256` recomputes exactly; a plan edited after emission is rejected.
- `status` is `review_required` and `production_release` is `false`.
- Every number is finite; quantities and times are nonnegative; `null` means
  *unknown*, never zero.
- Every operation names a setup that exists and features that exist.
- `known_cycle_min` equals the sum of the non-null time components
  (`process_min` is cutting time on mills and lasers, forming time on brakes);
  `excluded` names what is not counted.
- `nc_program`, when present, has `release: review_only`.
- Every capability slot is present with a known maturity level.

Non-milling processes (press brake, laser) use the same operation shape with
`toolpath: null`, process metrics in `metrics` (for example `{"bends": 4}` or
`{"cut_length_mm": 1800}`), and `time.method: manual` until EZ CAM's Python
engine owns those estimators.

## `ezcam.setup_sheet.v1`

Derived from a plan, never edited separately: plan id and hash, part, machine,
per setup the datum, stock and fixture, and per operation the tool, cutting
values, known time, verification result and warnings. It is a review document
for the operator and is marked `not released for production`.

## `axiom.machine_performance_feedback.v1`

Emitted by Axiom; consumed by EZ CAM (variance) and BEAN. Every value is
derived from Axiom job-clock events (setup, run and exception start/end, and
completion with good, scrap and rework counts), never typed in as a total.

```json
{
  "schema": "axiom.machine_performance_feedback.v1",
  "source_system": "Axiom",
  "plan_id": "ezcam-plan-…",
  "plan_content_sha256": "…",
  "units": {"time": "min"},
  "records": [{
    "operation_id": "OP10",
    "setup_min": 25.0, "setup_elapsed_min": 35.0,
    "run_elapsed_min": 60.0, "machine_running_min": 45.0, "machine_running_min_each": 3.75,
    "cutting_min_each": null,
    "labor_min": 52.5, "labor_split_across_machines": true,
    "downtime_min_by_reason": {"rework": 15.0, "tooling_unavailable": 10.0}, "rework_min": 15.0,
    "quality_record_ids": [],
    "quantities": {"good": 10, "scrap": 0, "rework": 2},
    "quantity_reconciliation": {"planned": 12, "good": 10, "short": 2},
    "incomplete": []
  }]
}
```

Kinds of time are never mixed. Interruptions are subtracted from setup and
running time and reported by reason. Machine running time is not cutting time,
so `cutting_min_each` stays `null` until a machine signal measures it. Labor is
attended time, multiplied by the operator's share when one person runs several
machines. Gaps, such as a start with no end, are listed in `incomplete` and
never closed by guess.

EZ CAM's `compare_feedback` returns `ezcam.estimate_variance.v1`, with three
separate comparisons per operation:
- process time against measured cutting time;
- per-piece cycle time against machine running time per piece, marked
  `like_for_like: false` whenever the estimate excludes components that
  running time includes;
- setup time against setup time.

An operation with incomplete measurements is marked
`usable_for_calibration: false`. EZ CAM proposes no automatic correction;
calibration is a future `calibrated` maturity step that requires reviewed
evidence.

## Interfaces

- **EZ CAM** publishes `axiom-capability/1` (`python -m ezcam.agent
  --capabilities`): `capability_status`, `plan_facing`, `validate_plan`,
  `setup_sheet`, `compare_feedback`. All are `read` effect.
- **Axiom** imports plans with `superforge.integrations.ezcam_process_plan`:
  independent validation, storage against a method plan, a review action, an
  explicit `adopt` step that writes draft EZ Methods operations, and recording
  and export of machine actuals as `axiom.machine_performance_feedback.v1`.
- **EZstimate** prices plans with `ezstimate.cam_route`: CAM operations become
  explicit-rate route operations (`machining` minutes, `brake` bends, `laser`
  length). Missing time is an error unless a person supplies it.

## Build order for CAM maturity

1. Feature recognition: holes, pockets, slots, profiles from STEP topology, plus
   `cad_declared` features from EZ CAD.
2. 2.5D operation suite (drill, pocket, profile, chamfer) emitting the same
   operation shape.
3. Machine profiles (`configured: true`): envelope, spindle, tool magazine,
   rapid rates, controller. Rapid and tool-change time then become known.
4. Tool library and cutting-data sources with disclosed basis; BEAN may propose
   candidates as `source: bean`, never as silent defaults.
5. Swept-volume stock simulation with holder, fixture and machine collision.
6. Controller posts per machine with verification against reference programs.
7. Calibration from feedback, per machine and operation type.

## Public data policy

All fixtures in this and the connected public repositories are synthetic, use
invented part numbers, and are generated by the tests themselves.
