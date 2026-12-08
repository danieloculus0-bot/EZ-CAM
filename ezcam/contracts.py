"""PDF-to-production data contracts for EZ CAM (see docs/PDF_TO_PRODUCTION.md).

EZ CAM proposes a manufacturing method as ``ezcam.process_plan.v1``. Axiom,
EZ Methods, EZstimate and BEAN consume it. A plan is always review-required;
nothing in this module can mark a plan or a program released for production.

Every one of the nine native CAM capabilities is a declared slot with an
honest maturity level, so incomplete CAM functionality travels through the
thread as a visible gap instead of blocking it.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Iterable

from . import __version__
from .core import Plan
from .motion import estimate_motion
from .verification import assess_facing

PLAN_SCHEMA = "ezcam.process_plan.v1"
SETUP_SHEET_SCHEMA = "ezcam.setup_sheet.v1"
VARIANCE_SCHEMA = "ezcam.estimate_variance.v1"
FEEDBACK_SCHEMA = "axiom.machine_performance_feedback.v1"
UNITS = {"length": "mm", "feed": "mm/min", "time": "min", "angle": "deg"}

MATURITY_LEVELS = ("not_available", "manual", "rule_based", "sampled_check", "verified", "calibrated")

# Slot id -> (human name, current maturity, what actually exists). Raising a
# maturity here requires the tests that justify it.
CAPABILITY_SLOTS: dict[str, tuple[str, str, str]] = {
    "feature_recognition": ("Manufacturing feature recognition", "rule_based",
                            "Highest horizontal planar STEP faces; CAD-declared features are carried, not checked."),
    "toolpath_generation": ("Machine-specific toolpath generation", "rule_based",
                            "3-axis rectangular facing, and drilling/rigid-tapping canned cycles for operator-located "
                            "hole patterns; no machine envelope or kinematics check."),
    "tool_selection": ("Tooling selection and optimization", "manual",
                       "Operator-entered flat end mill; no tool library or optimization."),
    "cutting_parameters": ("Cutting parameters", "manual",
                           "Operator-entered feed, plunge, stepover, stepdown, surface speed and feed per rev; "
                           "RPM and rigid-tap feed derived arithmetically; no material or tool database."),
    "setup_sheets": ("Setup sheets", "rule_based",
                     "Generated from the plan; review document only."),
    "simulation": ("Machine simulation and collision detection", "sampled_check",
                   "2.5D sampled height-field coverage and rapid-clearance checks; no holder, fixture or machine collision."),
    "cycle_time": ("Cycle-time estimation", "rule_based",
                   "Programmed feed time only; rapids, acceleration, tool change and handling are excluded."),
    "post_processing": ("Machine-specific post-processing and NC generation", "not_available",
                        "Review-only motion listing; no controller postprocessor."),
    "machine_feedback": ("Actual machine performance feedback", "manual",
                         "Estimate-vs-actual variance from Axiom-recorded actuals; no automatic calibration."),
}

PROCESSES = ("face", "drill", "tap", "pocket", "profile", "chamfer", "press_brake", "laser_cut", "other")
PROCESS_FAMILIES = ("mill_3axis", "press_brake", "laser")
FEATURE_ORIGINS = ("recognized", "cad_declared", "operator", "synthetic")
GEOMETRY_ORIGINS = ("ezcad_step", "step_file", "synthetic_demo")
VALUE_SOURCES = ("operator", "rule", "library", "bean", "measured")
TIME_COMPONENTS = ("process_min", "rapid_min", "tool_change_min", "handling_min", "setup_min")
DRAWING_KEYS = ("record_id", "file_version_id", "release_package_number", "sha256")
HEX64 = set("0123456789abcdef")

GENERIC_MILL = {"profile_id": "generic-3axis-mill", "process_family": "mill_3axis", "work_center": "MILL",
                "configured": False, "controller": None, "post_id": None}


def current_capabilities() -> dict[str, dict[str, str]]:
    return {slot: {"name": name, "maturity": level, "note": note}
            for slot, (name, level, note) in CAPABILITY_SLOTS.items()}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def content_sha256(doc: dict) -> str:
    body = {k: v for k, v in doc.items() if k not in ("content_sha256", "plan_id")}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def seal(doc: dict) -> dict:
    """Return a copy with content hash and derived plan id set."""
    sealed = json.loads(canonical_json(doc))
    digest = content_sha256(sealed)
    sealed["content_sha256"] = digest
    sealed["plan_id"] = f"ezcam-plan-{digest[:16]}"
    return sealed


def toolpath_sha256(plan: Plan) -> str:
    rows = [[m.mode, round(m.x, 6), round(m.y, 6), round(m.z, 6), None if m.feed is None else round(m.feed, 6)]
            for m in plan.moves]
    return hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()


def _time(process_min: float | None = None, *, method: str, excluded: Iterable[str] = (), **others: float | None) -> dict:
    """process_min is time in the process itself: cutting on mills and lasers, forming on brakes."""
    time = {key: None for key in TIME_COMPONENTS}
    time["process_min"] = process_min
    time.update(others)
    known = [v for k, v in time.items() if k in TIME_COMPONENTS and v is not None]
    time["known_cycle_min"] = round(sum(known), 6) if known else None
    time["method"] = method
    time["excluded"] = list(excluded)
    return time


def manual_operation(operation_id: str, sequence: int, setup_id: str, process: str, work_center: str, *,
                     cycle_min: float | None, setup_min: float | None = None,
                     metrics: dict | None = None, feature_refs: Iterable[str] = (), note: str = "") -> dict:
    """An operation whose time a person supplied (e.g. brake or laser estimates)."""
    return {
        "operation_id": operation_id, "sequence": sequence, "setup_id": setup_id, "process": process,
        "work_center": work_center, "feature_refs": list(feature_refs), "tool": None, "cutting": None,
        "toolpath": None, "metrics": dict(metrics or {}),
        "verification": {"method": "none", "passed": None, "findings": [], "scope": "No EZ CAM verification for this operation."},
        "time": _time(cycle_min, method="manual", excluded=[] if cycle_min is not None else ["cycle time unknown"],
                      setup_min=setup_min),
        "nc_program": None, "note": note,
    }


def assemble_process_plan(*, part_number: str, revision: str, machine: dict, setups: list, operations: list,
                          features: list | None = None, drawing: dict | None = None,
                          geometry: dict | None = None, warnings: Iterable[str] = ()) -> dict:
    """Assemble, seal and validate a plan. Raises ValueError if it is not valid."""
    warn = list(warnings)
    if drawing is None:
        warn.append("No released drawing identity linked; Axiom must link one before adoption.")
    geometry = geometry or {"origin": "synthetic_demo", "format": "none", "sha256": None}
    if geometry.get("sha256") is None:
        warn.append("No source geometry checksum recorded.")
    doc = {
        "schema": PLAN_SCHEMA, "source_system": "EZ-CAM", "ezcam_version": __version__,
        "status": "review_required", "production_release": False, "units": dict(UNITS),
        "part": {"part_number": part_number, "revision": revision},
        "sources": {"drawing": drawing, "geometry": geometry},
        "capabilities": current_capabilities(), "machine": dict(machine),
        "features": list(features or []), "setups": list(setups),
        "operations": sorted(operations, key=lambda op: op["sequence"]),
        "warnings": list(dict.fromkeys(warn)),
    }
    sealed = seal(doc)
    validate_process_plan(sealed)
    return sealed


def build_facing_process_plan(plan: Plan, *, part_number: str, revision: str, machine: dict | None = None,
                              drawing: dict | None = None, geometry_origin: str | None = None,
                              top_faces: Iterable[int] = (), extra_operations: Iterable[dict] = (),
                              cell_mm: float = 1.0) -> dict:
    """Wrap the existing facing planner, sampled check and motion estimate as a process plan."""
    machine = dict(machine or GENERIC_MILL)
    origin = geometry_origin or ("step_file" if plan.source_sha256 else "synthetic_demo")
    geometry = {"origin": origin, "format": "none" if origin == "synthetic_demo" else "STEP",
                "sha256": plan.source_sha256}
    faces = list(top_faces)
    features = ([{"feature_id": f"F{i}", "type": "planar_face", "origin": "recognized",
                  "source_ref": f"step-face:{face}", "parameters": {"orientation": "+Z", "rank": "highest"},
                  "needs_review": True} for i, face in enumerate(faces, 1)]
                or [{"feature_id": "F1", "type": "planar_face", "origin": "synthetic",
                     "source_ref": "stock-top", "parameters": {"orientation": "+Z"}, "needs_review": True}])
    acceptance = assess_facing(plan, cell_mm=cell_mm)
    motion = estimate_motion(plan)
    tool = plan.tool
    setup = {"setup_id": "S1", "sequence": 1, "work_center": machine["work_center"],
             "datum": {"wcs": "G54", "xy_origin": plan.setup.origin, "z_zero": "top of raw stock"},
             "stock": {"width_mm": plan.setup.width_mm, "height_mm": plan.setup.height_mm,
                       "allowance_mm": plan.setup.facing_allowance_mm},
             "fixture": None}
    operation = {
        "operation_id": "OP10", "sequence": 10, "setup_id": "S1", "process": "face",
        "work_center": machine["work_center"], "feature_refs": [f["feature_id"] for f in features],
        "tool": {"tool_id": "T1", "type": "flat_end_mill", "diameter_mm": tool.diameter_mm,
                 "holder": None, "source": "operator"},
        "cutting": {"spindle_rpm": None, "feed_mm_min": tool.feed_mm_min, "plunge_mm_min": tool.plunge_mm_min,
                    "stepover_mm": round(tool.diameter_mm * tool.stepover_ratio, 6),
                    "stepdown_mm": tool.stepdown_mm, "clearance_mm": tool.clearance_mm, "source": "operator",
                    "basis": "Entered by operator; not checked against material, machine or cutter data."},
        "toolpath": {"format": "ezcam.moves.v1", "move_count": len(plan.moves), "sha256": toolpath_sha256(plan),
                     "passes": plan.passes},
        "metrics": {"feed_distance_mm": round(motion.feed_distance_mm, 6),
                    "rapid_distance_mm": round(motion.rapid_distance_mm, 6),
                    "removed_mm3": round(acceptance.removed_mm3, 6)},
        "verification": {"method": "sampled_heightfield", "passed": acceptance.passed_sampled_checks,
                         "findings": list(acceptance.findings), "cell_mm": acceptance.cell_mm,
                         "coverage": round(acceptance.sampled_coverage, 6),
                         "scope": "Sampled 2.5D coverage and rapid clearance only; not collision or controller proof."},
        "time": _time(round(motion.feed_minutes, 6), method="programmed_feed_only",
                      excluded=["rapid traverse", "acceleration", "tool change", "load/unload", "setup"]),
        "nc_program": None,
    }
    warnings = [] if acceptance.passed_sampled_checks else ["Sampled facing checks did not pass; see OP10 findings."]
    return assemble_process_plan(part_number=part_number, revision=revision, machine=machine,
                                 setups=[setup], operations=[operation, *extra_operations],
                                 features=features, drawing=drawing, geometry=geometry, warnings=warnings)


def _finite(value: Any, *, allow_none: bool = True) -> bool:
    if value is None:
        return allow_none
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def _sha(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= HEX64


def validation_errors(doc: Any) -> list[str]:
    """Every rule from docs/PDF_TO_PRODUCTION.md, as a list of failures."""
    if not isinstance(doc, dict):
        return ["plan must be a JSON object"]
    errors: list[str] = []
    if doc.get("schema") != PLAN_SCHEMA:
        return ["unrecognized plan schema"]
    try:
        if doc.get("content_sha256") != content_sha256(doc):
            errors.append("content_sha256 does not match plan content")
    except (TypeError, ValueError):
        return ["plan is not canonical JSON"]
    if doc.get("plan_id") != f"ezcam-plan-{str(doc.get('content_sha256'))[:16]}":
        errors.append("plan_id does not derive from content_sha256")
    if doc.get("status") != "review_required" or doc.get("production_release") is not False:
        errors.append("EZ CAM plans must be review_required and not released for production")
    if doc.get("units") != UNITS:
        errors.append("units must be mm, mm/min, min, deg")
    part = doc.get("part") or {}
    if not all(isinstance(part.get(k), str) and part.get(k).strip() for k in ("part_number", "revision")):
        errors.append("part number and revision required")
    sources = doc.get("sources") or {}
    drawing = sources.get("drawing")
    if drawing is not None and (not all(drawing.get(k) for k in DRAWING_KEYS) or not _sha(drawing.get("sha256"))):
        errors.append("drawing identity incomplete")
    geometry = sources.get("geometry") or {}
    if geometry.get("origin") not in GEOMETRY_ORIGINS:
        errors.append("unknown geometry origin")
    if geometry.get("sha256") is not None and not _sha(geometry.get("sha256")):
        errors.append("geometry sha256 malformed")
    if geometry.get("origin") != "synthetic_demo" and geometry.get("sha256") is None:
        errors.append("non-synthetic geometry requires a checksum")
    caps = doc.get("capabilities") or {}
    if set(caps) != set(CAPABILITY_SLOTS) or any(c.get("maturity") not in MATURITY_LEVELS for c in caps.values()):
        errors.append("all nine capability slots with known maturity required")
    machine = doc.get("machine") or {}
    if machine.get("process_family") not in PROCESS_FAMILIES or not machine.get("work_center"):
        errors.append("machine process family and work center required")
    if machine.get("configured") and not (machine.get("controller") and machine.get("post_id")):
        errors.append("a configured machine requires controller and post id")
    features = doc.get("features") or []
    feature_ids = [f.get("feature_id") for f in features]
    if len(set(feature_ids)) != len(feature_ids) or any(f.get("origin") not in FEATURE_ORIGINS for f in features):
        errors.append("features need unique ids and a known origin")
    setups = doc.get("setups") or []
    setup_ids = [s.get("setup_id") for s in setups]
    if not setups or len(set(setup_ids)) != len(setup_ids):
        errors.append("at least one uniquely identified setup required")
    for setup in setups:
        if not all(_finite(v, allow_none=False) and v > 0 for v in (setup.get("stock") or {}).values()):
            errors.append(f"setup {setup.get('setup_id')}: stock dimensions must be positive")
    operations = doc.get("operations")
    if not isinstance(operations, list) or not operations:
        return errors + ["at least one operation required"]
    seen_ops, seen_seq = set(), set()
    for op in operations:
        label = f"operation {op.get('operation_id')}"
        if op.get("operation_id") in seen_ops or op.get("sequence") in seen_seq:
            errors.append(f"{label}: duplicate id or sequence")
        seen_ops.add(op.get("operation_id"))
        seen_seq.add(op.get("sequence"))
        if not isinstance(op.get("sequence"), int) or isinstance(op.get("sequence"), bool) or op["sequence"] <= 0:
            errors.append(f"{label}: sequence must be a positive integer")
        if op.get("process") not in PROCESSES:
            errors.append(f"{label}: unknown process")
        if op.get("setup_id") not in setup_ids:
            errors.append(f"{label}: unknown setup")
        if any(ref not in feature_ids for ref in op.get("feature_refs") or []):
            errors.append(f"{label}: unknown feature reference")
        for section in ("tool", "cutting"):
            value = op.get(section)
            if value is not None and value.get("source") not in VALUE_SOURCES:
                errors.append(f"{label}: {section} source must be disclosed")
            if value is not None and not all(_finite(v) for k, v in value.items()
                                             if k not in ("source", "basis", "tool_id", "type", "holder")):
                errors.append(f"{label}: {section} values must be finite and nonnegative")
        path = op.get("toolpath")
        if path is not None and not _sha(path.get("sha256")):
            errors.append(f"{label}: toolpath sha256 malformed")
        time = op.get("time") or {}
        values = [time.get(k) for k in TIME_COMPONENTS]
        if not all(_finite(v) for v in values) or not _finite(time.get("known_cycle_min")):
            errors.append(f"{label}: time values must be finite, nonnegative or null")
        else:
            known = [v for v in values if v is not None]
            expected = round(sum(known), 6) if known else None
            if (expected is None) != (time.get("known_cycle_min") is None) or (
                    expected is not None and abs(expected - time["known_cycle_min"]) > 1e-6):
                errors.append(f"{label}: known_cycle_min must equal the sum of known components")
        if not time.get("method") or not isinstance(time.get("excluded"), list):
            errors.append(f"{label}: time method and excluded components required")
        program = op.get("nc_program")
        if program is not None and (program.get("release") != "review_only" or not _sha(program.get("sha256"))):
            errors.append(f"{label}: NC programs may only be carried as review_only with a checksum")
    return errors


def validate_process_plan(doc: Any) -> dict:
    errors = validation_errors(doc)
    if errors:
        raise ValueError("; ".join(errors))
    return doc


def setup_sheet(doc: dict) -> dict:
    """Operator review sheet derived from a valid plan."""
    validate_process_plan(doc)
    setups = []
    for setup in sorted(doc["setups"], key=lambda s: s["sequence"]):
        ops = [op for op in doc["operations"] if op["setup_id"] == setup["setup_id"]]
        setups.append({**setup, "operations": [{
            "operation_id": op["operation_id"], "sequence": op["sequence"], "process": op["process"],
            "work_center": op["work_center"], "tool": op.get("tool"), "cutting": op.get("cutting"),
            "known_cycle_min": op["time"]["known_cycle_min"], "time_excludes": op["time"]["excluded"],
            "verification": {"method": op["verification"]["method"], "passed": op["verification"]["passed"],
                             "findings": op["verification"]["findings"]},
        } for op in ops]})
    lines = [f"SETUP SHEET - {doc['part']['part_number']} REV {doc['part']['revision']}",
             f"PLAN {doc['plan_id']}  SHA256 {doc['content_sha256']}",
             "NOT RELEASED FOR PRODUCTION - REVIEW DOCUMENT",
             f"MACHINE {doc['machine']['profile_id']} ({'configured' if doc['machine']['configured'] else 'unconfigured'})"]
    for setup in setups:
        datum, stock = setup["datum"], setup["stock"]
        lines.append(f"[{setup['setup_id']}] {datum['wcs']} XY {datum['xy_origin']}, Z0 {datum['z_zero']}; "
                     f"stock {stock['width_mm']} x {stock['height_mm']} mm, allowance {stock.get('allowance_mm')} mm; "
                     f"fixture {setup['fixture'] or 'not defined'}")
        for op in setup["operations"]:
            tool = op["tool"] or {}
            lines.append(f"  {op['operation_id']} {op['process']} @ {op['work_center']}: "
                         f"tool {tool.get('tool_id', '-')} D{tool.get('diameter_mm', '-')} mm; "
                         f"known time {op['known_cycle_min']} min (excludes {', '.join(op['time_excludes']) or 'nothing'}); "
                         f"check {op['verification']['method']}={op['verification']['passed']}")
    lines.extend(f"WARNING: {w}" for w in doc["warnings"])
    return {"schema": SETUP_SHEET_SCHEMA, "plan_id": doc["plan_id"], "plan_content_sha256": doc["content_sha256"],
            "part": doc["part"], "machine": doc["machine"], "production_release": False,
            "setups": setups, "warnings": doc["warnings"], "text": "\n".join(lines) + "\n"}


def _comparison(estimate, actual, *, like_for_like: bool, basis: str) -> dict:
    ratio = round(actual / estimate, 6) if estimate and actual is not None else None
    return {"estimate_min": estimate, "actual_min": actual, "actual_to_estimate_ratio": ratio,
            "like_for_like": like_for_like, "basis": basis}


def compare_feedback(doc: dict, feedback: dict) -> dict:
    """Estimate-vs-actual per operation, comparing only matching kinds of time.

    - process time (cutting) against measured cutting time, when a machine signal exists;
    - per-piece known cycle against machine running time per piece, flagged as not
      like-for-like whenever the estimate excludes components running time includes;
    - setup estimate against setup actual.
    Labor and elapsed job time are never compared with machine estimates.
    Proposes no automatic correction.
    """
    validate_process_plan(doc)
    if not isinstance(feedback, dict) or feedback.get("schema") != FEEDBACK_SCHEMA:
        raise ValueError("unrecognized feedback schema")
    if feedback.get("plan_id") != doc["plan_id"] or feedback.get("plan_content_sha256") != doc["content_sha256"]:
        raise ValueError("feedback refers to a different plan or plan revision")
    records = feedback.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("feedback records required")
    ops = {op["operation_id"]: op for op in doc["operations"]}
    results = []
    for record in records:
        if not isinstance(record, dict) or record.get("operation_id") not in ops:
            raise ValueError("feedback names an operation not in the plan")
        for key in ("setup_min", "machine_running_min_each", "cutting_min_each"):
            if not _finite(record.get(key)):
                raise ValueError(f"{key} must be finite and nonnegative or null")
        quantities = record.get("quantities") or {}
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in quantities.values()):
            raise ValueError("quantities must be nonnegative whole numbers")
        incomplete = record.get("incomplete") or []
        op = ops[record["operation_id"]]
        time = op["time"]
        per_piece = None
        if time["known_cycle_min"] is not None:
            per_piece = round(time["known_cycle_min"] - (time.get("setup_min") or 0), 6)
        excluded = [x for x in time["excluded"] if x != "setup"]
        results.append({
            "operation_id": op["operation_id"],
            "process_time": _comparison(time.get("process_min"), record.get("cutting_min_each"), like_for_like=True,
                                        basis="Estimated process time against measured cutting time per piece."),
            "cycle_time": _comparison(per_piece, record.get("machine_running_min_each"), like_for_like=not excluded,
                                      basis=("Partial estimate (excludes " + ", ".join(excluded) + ") against machine "
                                             "running time per piece, which includes them; a ratio above 1 is expected.")
                                      if excluded else "Full-cycle estimate against machine running time per piece."),
            "setup_time": _comparison(time.get("setup_min"), record.get("setup_min"), like_for_like=True,
                                      basis="Setup estimate against setup time net of interruptions."),
            "quantities": quantities, "incomplete": list(incomplete),
            "usable_for_calibration": not incomplete,
            "estimate_method": time["method"],
        })
    return {"schema": VARIANCE_SCHEMA, "plan_id": doc["plan_id"], "plan_content_sha256": doc["content_sha256"],
            "operations": sorted(results, key=lambda r: ops[r["operation_id"]]["sequence"]),
            "calibration_applied": False,
            "note": "Variance is evidence for review. EZ CAM changes no estimate from it automatically."}
