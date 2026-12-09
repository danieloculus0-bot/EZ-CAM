"""Headless EZ CAM entry point (axiom-capability/1).

The same functions the desktop uses, reachable by people, BEAN and Axiom
without the GUI. Every operation is read-only: it returns a receipt and writes
nothing. Exit codes: 0 ok, 1 error.

    python -m ezcam.agent --capabilities
    echo '{"version":1,"operation":"capability_status"}' | python -m ezcam.agent
"""
from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__
from .contracts import (
    GENERIC_MILL, build_facing_process_plan, compare_feedback, current_capabilities,
    setup_sheet, validation_errors,
)
from .core import Setup, Tool, plan_facing

_DRAWING = "{record_id, file_version_id, release_package_number, sha256} or null"
_TOOL_KEYS = {"diameter_mm", "stepover_ratio", "stepdown_mm", "feed_mm_min", "plunge_mm_min", "clearance_mm"}
_SETUP_KEYS = {"width_mm", "height_mm", "facing_allowance_mm", "origin"}


def _op(op_id: str, summary: str, category: str, inputs: dict, receipt: list[str], *,
        status: str = "experimental", human: str | None = None) -> dict:
    entry = {"id": op_id, "summary": summary, "category": category, "effect": "read",
             "inputs": inputs, "receipt": receipt, "status": status}
    if human:
        entry["human_equivalent"] = human
    return entry


OPERATIONS = [
    _op("capability_status", "Report the nine CAM capability slots and their current maturity.", "status", {},
        ["version", "operation", "capabilities"], status="qualified"),
    _op("plan_facing", "Plan a 3-axis facing operation and return it as ezcam.process_plan.v1.", "planning",
        {"part": "{part_number, revision}", "setup": "{width_mm, height_mm, facing_allowance_mm, origin}",
         "tool": "{diameter_mm, stepover_ratio, stepdown_mm, feed_mm_min, plunge_mm_min, clearance_mm}",
         "machine": "machine profile object or omitted for generic unconfigured mill",
         "drawing": _DRAWING, "source_sha256": "STEP sha256 or null"},
        ["version", "operation", "plan"], human="BUILD FACING PATH"),
    _op("plan_holes", "Plan drilling and rigid tapping for one hole pattern as ezcam.process_plan.v1.", "planning",
        {"part": "{part_number, revision}", "stock": "{width_mm, height_mm, thickness_mm}; XY origin at center",
         "holes": "[{x_mm, y_mm}]", "drill": "{diameter_mm, point_angle_deg, surface_m_min, feed_mm_rev, "
         "breakthrough_mm, clearance_mm}", "tap": "omitted, or {designation, major_diameter_mm, pitch_mm, "
         "surface_m_min, lead_mm}", "machine": "machine profile object or omitted", "drawing": _DRAWING},
        ["version", "operation", "plan", "listings"], human="DRILL AND TAP HOLE PATTERN"),
    _op("plan_manufacturing", "Choose process, stock, machines, tooling and sequence for a whole part from its "
        "drawing requirements; return ezcam.manufacturing_plan.v1 with shop-ready operations, alternatives and "
        "economics.", "planning",
        {"part": "ezcam.part_requirements.v1 (inches)", "capability_db": "path to capability.db or omitted for the "
         "local default", "config": "optional judgment thresholds (see ezcam.judgment.DEFAULT_CONFIG)"},
        ["version", "operation", "plan"], human="PLAN THIS PART"),
    _op("validate_plan", "Check a process plan against every contract rule.", "inspection",
        {"plan": "ezcam.process_plan.v1"}, ["version", "operation", "valid", "errors"], status="qualified"),
    _op("setup_sheet", "Derive the operator setup sheet from a valid plan.", "documentation",
        {"plan": "ezcam.process_plan.v1"}, ["version", "operation", "setup_sheet"]),
    _op("compare_feedback", "Compare a plan's estimates with Axiom-recorded machine actuals.", "feedback",
        {"plan": "ezcam.process_plan.v1", "feedback": "axiom.machine_performance_feedback.v1"},
        ["version", "operation", "variance"]),
]


def manifest() -> dict:
    return {
        "contract": "axiom-capability/1",
        "program": {"id": "ez-cam", "name": "EZ CAM", "version": __version__},
        "transports": [
            {"kind": "python", "call": "ezcam.agent.execute(request)"},
            {"kind": "cli", "command": "python -m ezcam.agent", "stdin": "request JSON",
             "stdout": "receipt JSON with ok; exit 0 ok, 1 error"},
            {"kind": "cli", "command": "python -m ezcam.agent --capabilities", "stdout": "this manifest"},
        ],
        "request_envelope": {"version": 1, "operation": "<operation id>"},
        "units": {"length": "mm (plan_manufacturing: inches)", "feed": "mm/min", "time": "min", "angle": "deg"},
        "contracts": ["ezcam.process_plan.v1", "ezcam.part_requirements.v1", "ezcam.manufacturing_plan.v1", "ezcam.setup_sheet.v1", "ezcam.estimate_variance.v1",
                      "consumes axiom.machine_performance_feedback.v1"],
        "safety": "Every operation is read-only. No plan or program is released for production.",
        "operations": OPERATIONS,
    }


_DRILL_KEYS = {"diameter_mm", "point_angle_deg", "surface_m_min", "feed_mm_rev", "breakthrough_mm", "clearance_mm"}
_TAP_KEYS = {"designation", "major_diameter_mm", "pitch_mm", "surface_m_min", "lead_mm"}


def _exact(value: Any, keys: set[str], label: str, required: set[str] | None = None) -> dict:
    if not isinstance(value, dict) or not set(value) <= keys or not (keys if required is None else required) <= set(value):
        raise ValueError(f"{label} must be an object with {sorted(keys)}")
    return value


def execute(request: Any) -> dict:
    if not isinstance(request, dict) or request.get("version") != 1:
        raise ValueError("request must be an object with version 1")
    operation = request.get("operation")
    body = {k: v for k, v in request.items() if k not in ("version", "operation")}
    receipt = {"version": 1, "operation": operation}
    if operation == "capability_status" and not body:
        return {**receipt, "capabilities": current_capabilities()}
    if operation == "plan_facing" and set(body) <= {"part", "setup", "tool", "machine", "drawing", "source_sha256"}:
        part = _exact(body.get("part"), {"part_number", "revision"}, "part")
        setup = Setup(**_exact(body.get("setup"), _SETUP_KEYS, "setup", _SETUP_KEYS - {"origin"}))
        tool = Tool(**_exact(body.get("tool", {}), _TOOL_KEYS, "tool", set()))
        plan = plan_facing(setup, tool, body.get("source_sha256"))
        return {**receipt, "plan": build_facing_process_plan(
            plan, part_number=part["part_number"], revision=part["revision"],
            machine=body.get("machine") or GENERIC_MILL, drawing=body.get("drawing"))}
    if operation == "plan_holes" and {"part", "stock", "holes", "drill"} <= set(body) <= {
            "part", "stock", "holes", "drill", "tap", "machine", "drawing"}:
        from .holes import plan_holes
        part = _exact(body["part"], {"part_number", "revision"}, "part")
        stock = _exact(body["stock"], {"width_mm", "height_mm", "thickness_mm"}, "stock")
        drill = _exact(body["drill"], _DRILL_KEYS, "drill")
        tap = _exact(body["tap"], _TAP_KEYS, "tap") if body.get("tap") is not None else None
        if not isinstance(body["holes"], list):
            raise ValueError("holes must be a list of {x_mm, y_mm}")
        holes = [_exact(h, {"x_mm", "y_mm"}, "hole") for h in body["holes"]]
        out = plan_holes(part_number=part["part_number"], revision=part["revision"], stock=stock, holes=holes,
                         drill=drill, tap=tap, machine=body.get("machine"), drawing=body.get("drawing"))
        return {**receipt, **out}
    if operation == "plan_manufacturing" and {"part"} <= set(body) <= {"part", "capability_db", "config"}:
        from .capability import CapabilityDB
        from .judgment import plan_part
        return {**receipt, "plan": plan_part(body["part"], CapabilityDB(body.get("capability_db")), body.get("config"))}
    if operation == "validate_plan" and set(body) == {"plan"}:
        errors = validation_errors(body["plan"])
        return {**receipt, "valid": not errors, "errors": errors}
    if operation == "setup_sheet" and set(body) == {"plan"}:
        return {**receipt, "setup_sheet": setup_sheet(body["plan"])}
    if operation == "compare_feedback" and set(body) == {"plan", "feedback"}:
        return {**receipt, "variance": compare_feedback(body["plan"], body["feedback"])}
    raise ValueError("unsupported operation or unexpected fields")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--capabilities"]:
        print(json.dumps(manifest(), indent=2))
        return 0
    if argv:
        print(json.dumps({"ok": False, "error": "usage: python -m ezcam.agent [--capabilities]"}))
        return 1
    try:
        result = execute(json.loads(sys.stdin.read()))
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
