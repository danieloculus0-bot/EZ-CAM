"""Drilling and rigid-tapping operations as ``ezcam.process_plan.v1`` (review-required, never released).

Inputs are explicit. Hole positions, stock, tool sizes and cutting data come from the caller
(operator, CAD or an upstream system); EZ CAM supplies only geometry and arithmetic it can show:

- drill depth for a through hole = stock thickness + drill-point length (from the point angle)
  + the operator's breakthrough allowance;
- canned cycle: peck drilling (G83, peck = 1 x diameter) when depth exceeds 3 x diameter,
  otherwise a straight drill cycle (G81);
- rigid-tap feed = spindle RPM x thread pitch (exact for a synchronized tap); tap depth =
  thickness + the operator's lead (chamfer) length for a through thread;
- spindle RPM = 1000 x surface speed / (pi x diameter);
- hole order: nearest neighbor from the work origin;
- checks: holes inside the stock, minimum edge distance (center to edge >= 1 x diameter),
  no overlapping holes, and tap-drill thread engagement between 60% and 80%,
  percent thread = 100 x (major - drill) / (1.299 x pitch).

Programmed-feed time only. Rapids, peck retracts, spindle reversal, tool change and handling are
excluded and listed as such. The NC listing is review-only, without spindle start, like facing.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any

from .contracts import GENERIC_MILL, _time, assemble_process_plan

PECK_RATIO = 3.0
ENGAGEMENT_RANGE = (60.0, 80.0)


def _pos(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be a positive finite number")
    return float(value)


def _nonneg(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be a nonnegative finite number")
    return float(value)


def rpm_for(surface_m_min: float, diameter_mm: float) -> float:
    return 1000.0 * surface_m_min / (math.pi * diameter_mm)


def percent_thread(major_mm: float, drill_mm: float, pitch_mm: float) -> float:
    return 100.0 * (major_mm - drill_mm) / (1.299 * pitch_mm)


def nearest_neighbor(points: list[tuple[float, float]], start=(0.0, 0.0)) -> list[int]:
    left, order, here = list(range(len(points))), [], start
    while left:
        i = min(left, key=lambda k: (math.dist(here, points[k]), k))
        order.append(i)
        left.remove(i)
        here = points[i]
    return order


def _fmt(number: float) -> str:
    return f"{0.0 if abs(number) < 0.0005 else number:.3f}"


def review_listing(op: dict, points: list[tuple[float, float]], *, part: str, revision: str) -> str:
    c = op["cutting"]
    head = [f"(EZ CAM HOLES - REVIEW ONLY - NOT FOR MACHINE EXECUTION)",
            f"(PART {part} REV {revision} {op['operation_id']} {op['process'].upper()})",
            "(NO CONTROLLER POST / TOOL LENGTH / FIXTURE OR SPINDLE VALIDATION; NO SPINDLE START)",
            "(G54 Z0 IS TOP OF STOCK; XY ORIGIN AT STOCK CENTER)",
            "(NEVER RUN THIS FILE ON A CNC MACHINE)",
            "G21 G17 G90 G94 G40 G49 G80", "G54", f"G0 Z{_fmt(c['clearance_mm'])}"]
    depth = op["metrics"]["programmed_depth_mm"]
    r = _fmt(c["retract_plane_mm"])
    if op["process"] == "tap":
        cycle = f"G84 Z{_fmt(-depth)} R{r} F{_fmt(c['feed_mm_min'])}"
    elif op["metrics"]["cycle"] == "G83":
        cycle = f"G83 Z{_fmt(-depth)} R{r} Q{_fmt(c['peck_mm'])} F{_fmt(c['feed_mm_min'])}"
    else:
        cycle = f"G81 Z{_fmt(-depth)} R{r} F{_fmt(c['feed_mm_min'])}"
    body = []
    for n, (x, y) in enumerate(points):
        body.append(f"X{_fmt(x)} Y{_fmt(y)} {cycle}" if n == 0 else f"X{_fmt(x)} Y{_fmt(y)}")
    tail = ["G80", f"G0 Z{_fmt(c['clearance_mm'])}", "(REVIEW ENDS - NO MACHINE READY PROGRAM GENERATED)", "M30"]
    return "\n".join(head + body + tail) + "\n"


def plan_holes(*, part_number: str, revision: str, stock: dict, holes: list, drill: dict, tap: dict | None = None,
               machine: dict | None = None, drawing: dict | None = None, feature_origin: str = "operator",
               geometry: dict | None = None) -> dict:
    """Plan drilling (and rigid tapping when ``tap`` is given) for one hole pattern.

    Returns ``{"plan": ezcam.process_plan.v1, "listings": {operation_id: review-only text}}``.
    """
    W, H, T = (_pos(stock.get(k), f"stock {k}") for k in ("width_mm", "height_mm", "thickness_mm"))
    if not holes:
        raise ValueError("at least one hole position is required")
    points = []
    for i, h in enumerate(holes, 1):
        x, y = h.get("x_mm"), h.get("y_mm")
        for v, label in ((x, "x_mm"), (y, "y_mm")):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"hole {i} {label} must be a finite number")
        points.append((float(x), float(y)))
    D = _pos(drill.get("diameter_mm"), "drill diameter_mm")
    point_angle = _pos(drill.get("point_angle_deg"), "drill point_angle_deg")
    if not 60 <= point_angle < 180:
        raise ValueError("drill point_angle_deg must be between 60 and 180")
    sfm = _pos(drill.get("surface_m_min"), "drill surface_m_min")
    fpr = _pos(drill.get("feed_mm_rev"), "drill feed_mm_rev")
    breakthrough = _nonneg(drill.get("breakthrough_mm"), "drill breakthrough_mm")
    clearance = _pos(drill.get("clearance_mm"), "drill clearance_mm")
    machine = dict(machine or GENERIC_MILL)

    findings = []
    for i, (x, y) in enumerate(points, 1):
        if abs(x) + D / 2 > W / 2 or abs(y) + D / 2 > H / 2:
            findings.append(f"hole {i} breaks out of the stock")
        edge = min(W / 2 - abs(x), H / 2 - abs(y))
        if edge < D:
            findings.append(f"hole {i} center is {edge:.3f} mm from an edge (< 1 x diameter {D:.3f} mm)")
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            if math.dist(points[i], points[j]) < D:
                findings.append(f"holes {i + 1} and {j + 1} overlap")
    blocking = [f for f in findings if "breaks out" in f or "overlap" in f]

    order = nearest_neighbor(points)
    ordered = [points[i] for i in order]
    travel = sum(math.dist(a, b) for a, b in zip([(0.0, 0.0)] + ordered[:-1], ordered))
    tip = (D / 2) / math.tan(math.radians(point_angle / 2))
    depth = T + tip + breakthrough
    cycle = "G83" if depth > PECK_RATIO * D else "G81"
    rpm = rpm_for(sfm, D)
    feed = rpm * fpr
    retract = min(clearance, 2.0)
    feature = {"feature_id": "F1", "type": "hole_pattern", "origin": feature_origin,
               "source_ref": (drawing or {}).get("record_id") or "caller-supplied pattern",
               "parameters": {"count": len(points), "diameter_mm": D, "through": True,
                              **({"thread": tap.get("designation")} if tap else {})},
               "needs_review": True}
    ops, listings = [], {}
    drill_op = {
        "operation_id": "OP10", "sequence": 10, "setup_id": "S1", "process": "drill",
        "work_center": machine["work_center"], "feature_refs": ["F1"],
        "tool": {"tool_id": "T1", "type": "twist_drill", "diameter_mm": D, "point_angle_deg": point_angle,
                 "holder": None, "source": "operator"},
        "cutting": {"spindle_rpm": round(rpm, 3), "feed_mm_min": round(feed, 3), "feed_mm_rev": fpr,
                    "surface_m_min": sfm, "peck_mm": round(D, 6) if cycle == "G83" else 0.0,
                    "retract_plane_mm": retract, "clearance_mm": clearance, "source": "operator",
                    "basis": "Surface speed and feed per revolution entered by operator; RPM and feed derived."},
        "toolpath": None,
        "metrics": {"hole_count": len(points), "cycle": cycle, "programmed_depth_mm": round(depth, 6),
                    "drill_point_mm": round(tip, 6), "xy_travel_mm": round(travel, 6),
                    "order": [i + 1 for i in order]},
        "verification": {"method": "rule_check", "passed": not blocking, "findings": list(findings),
                         "scope": "Hole placement and spacing checks only; no fixture, clamp or machine check."},
        "time": _time(round(len(points) * depth / feed, 6), method="programmed_feed_only",
                      excluded=["rapid traverse", "peck retracts", "tool change", "load/unload", "setup"]),
        "nc_program": None,
    }
    ops.append(drill_op)
    if tap:
        major = _pos(tap.get("major_diameter_mm"), "tap major_diameter_mm")
        pitch = _pos(tap.get("pitch_mm"), "tap pitch_mm")
        t_sfm = _pos(tap.get("surface_m_min"), "tap surface_m_min")
        lead = _nonneg(tap.get("lead_mm"), "tap lead_mm")
        if not isinstance(tap.get("designation"), str) or not tap["designation"].strip():
            raise ValueError("tap designation required (from the drawing); EZ CAM never assumes a thread")
        if D >= major:
            raise ValueError("tap drill must be smaller than the thread major diameter")
        engagement = percent_thread(major, D, pitch)
        tap_findings = []
        if not ENGAGEMENT_RANGE[0] <= engagement <= ENGAGEMENT_RANGE[1]:
            tap_findings.append(f"thread engagement {engagement:.1f}% is outside {ENGAGEMENT_RANGE[0]:.0f}-"
                                f"{ENGAGEMENT_RANGE[1]:.0f}%; confirm the tap drill")
        t_rpm = rpm_for(t_sfm, major)
        t_feed = t_rpm * pitch
        t_depth = T + lead
        tap_op = {
            "operation_id": "OP20", "sequence": 20, "setup_id": "S1", "process": "tap",
            "work_center": machine["work_center"], "feature_refs": ["F1"],
            "tool": {"tool_id": "T2", "type": "tap", "diameter_mm": major, "pitch_mm": pitch, "holder": None,
                     "source": "operator"},
            "cutting": {"spindle_rpm": round(t_rpm, 3), "feed_mm_min": round(t_feed, 6), "surface_m_min": t_sfm,
                        "retract_plane_mm": retract, "clearance_mm": clearance, "source": "operator",
                        "basis": "Rigid tap: feed = RPM x pitch; surface speed entered by operator."},
            "toolpath": None,
            "metrics": {"hole_count": len(points), "cycle": "G84", "programmed_depth_mm": round(t_depth, 6),
                        "thread_engagement_percent": round(engagement, 2), "designation": tap["designation"],
                        "order": [i + 1 for i in order]},
            "verification": {"method": "rule_check", "passed": not blocking and not tap_findings,
                             "findings": list(findings) + tap_findings,
                             "scope": "Thread engagement rule and hole placement only; no tap holder or synch check."},
            "time": _time(round(len(points) * 2 * t_depth / t_feed, 6), method="programmed_feed_only",
                          excluded=["rapid traverse", "spindle reversal", "tool change", "load/unload", "setup"]),
            "nc_program": None,
        }
        ops.append(tap_op)
    for op in ops:
        text = review_listing(op, ordered, part=part_number, revision=revision)
        op["nc_program"] = {"release": "review_only", "format": "text/x-gcode-review",
                            "sha256": hashlib.sha256(text.encode()).hexdigest()}
        listings[op["operation_id"]] = text
    setup = {"setup_id": "S1", "sequence": 1, "work_center": machine["work_center"],
             "datum": {"wcs": "G54", "xy_origin": "center", "z_zero": "top of stock"},
             "stock": {"width_mm": W, "height_mm": H, "thickness_mm": T}, "fixture": None}
    warnings = ["Hole checks found blocking problems; see OP10 findings."] if blocking else []
    if any(not op["verification"]["passed"] for op in ops) and not blocking:
        warnings.append("A rule check did not pass; see operation findings.")
    plan = assemble_process_plan(part_number=part_number, revision=revision, machine=machine, setups=[setup],
                                 operations=ops, features=[feature], drawing=drawing, geometry=geometry,
                                 warnings=warnings)
    return {"plan": plan, "listings": listings}
