"""Manufacturing judgment: choose the simplest economically justified process, tooling and sequence.

Input is ``ezcam.part_requirements.v1`` (what the drawing requires, with limits and drawing references).
Output is ``ezcam.manufacturing_plan.v1``: one decision per feature (chosen method, every alternative that
was evaluated, and why), shop-ready operations (Routing & Planning Doctrine, AXIOM
``docs/ROUTING_PLANNING_DOCTRINE.md``), stock and nest, separate programmed and realistic cycle times,
tooling consumption, economics, hold items and routing-quality findings.

Owner-established defaults implemented here (thresholds are configurable and every decision records which
interpretation applied):
- flat sheet/plate parts are laser cut from stock of the part's own thickness, never machined down from
  thicker stock without an explicit reason;
- holes whose tolerance is at least the loose threshold (default .020 in total width) are laser cut when the
  laser can cut them; tighter holes in material over .250 in get secondary machining evaluated; tighter
  holes in thinner material stay on the laser when its *demonstrated* capability is sufficient;
- precision holes: laser undersize then ream/bore to size, with allowance from qualified data, rather than
  drilling from solid;
- tapping and countersinking default to the knee mill, with laser pilots/through holes where suitable;
  they move into a CNC setup only when that setup is already justified and doing so is cheaper;
- precision features that forming would distort are finished after forming.

Every number comes from the drawing, the capability database or EZ CAM arithmetic (``holes.rpm_for``,
``holes.percent_thread``). Data from the synthetic seed is labeled as such in the plan.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .holes import ENGAGEMENT_RANGE, percent_thread

SCHEMA_IN = "ezcam.part_requirements.v1"
SCHEMA_OUT = "ezcam.manufacturing_plan.v1"
IN_PER_MIN_TO_RPM = 12 / math.pi  # rpm = sfm * 12 / (pi * D)

DEFAULT_CONFIG = {
    # Owner decision bands on hole tolerance (2026-12-09). basis "total_width" = upper - lower (provisional,
    # pending owner confirmation); "per_side" = larger of (upper - nominal, nominal - lower).
    #   width >= loose_hole_tolerance_in            -> laser by default when capable
    #   machining_band_max_in < width < loose       -> RED FLAG: mandatory laser-versus-machining evaluation
    #   width <= machining_band_max_in               -> machine to final size (laser undersize evaluated)
    "loose_hole_tolerance_in": 0.020,
    "machining_band_max_in": 0.010,
    "loose_hole_tolerance_basis": "total_width",
    # Tighter holes in material thicker than this get secondary machining evaluated.
    "thick_material_threshold_in": 0.250,
    # Minimum stock left on diameter for a finishing tool after the laser's demonstrated tolerance.
    "min_finish_stock_on_dia_in": 0.004,
    # Percent-thread window a laser pilot must hold at both extremes of its demonstrated tolerance.
    "laser_pilot_thread_pct": [55.0, 85.0],
    "inspection_sampling": "first piece 100%, then 1 in 10 and last piece",
}


# ---------------------------------------------------------------- limits
def limits(spec: dict | None, general: dict | None = None, decimals: int = 3) -> dict:
    """Upper and lower limits exactly as the drawing gives them, plus their form and widths."""
    if not spec:
        raise ValueError("dimension missing")
    if "lower" in spec and "upper" in spec:
        lo, hi = float(spec["lower"]), float(spec["upper"])
        nom = float(spec.get("nominal", (lo + hi) / 2))
        form = "limit"
    elif "nominal" in spec and ("plus" in spec or "minus" in spec):
        nom, plus, minus = float(spec["nominal"]), float(spec.get("plus", 0)), float(spec.get("minus", 0))
        lo, hi = nom - minus, nom + plus
        form = ("bilateral_equal" if plus == minus else "unilateral_plus" if minus == 0 else
                "unilateral_minus" if plus == 0 else "bilateral_unequal")
    elif "nominal" in spec:
        g = (general or {}).get(f"x.{'x' * decimals}") if general else None
        if g is None:
            return {"nominal": float(spec["nominal"]), "lower": None, "upper": None, "form": "untoleranced",
                    "total_width": None, "per_side": None}
        nom = float(spec["nominal"])
        lo, hi, form = nom - g, nom + g, "general_tolerance"
    else:
        raise ValueError(f"cannot read dimension {spec}")
    if hi < lo:
        raise ValueError(f"upper limit {hi} below lower limit {lo}")
    return {"nominal": nom, "lower": round(lo, 5), "upper": round(hi, 5), "form": form,
            "total_width": round(hi - lo, 5), "per_side": round(max(hi - nom, nom - lo), 5)}


def fmt(v: float) -> str:
    s = f"{v:.4f}".rstrip("0")
    if len(s.split(".")[1]) < 3:
        s = f"{v:.3f}"
    return s[1:] if s.startswith("0.") else s


def fmt_lim(lim: dict) -> str:
    if lim["lower"] is None:
        return f"{fmt(lim['nominal'])} (no tolerance stated)"
    return f"{fmt(lim['lower'])}/{fmt(lim['upper'])}"


# ---------------------------------------------------------------- context
@dataclass
class Ctx:
    part: dict
    db: object
    cfg: dict
    holds: list = field(default_factory=list)
    data_notes: set = field(default_factory=set)
    estimates: list = field(default_factory=list)
    red_flags: list = field(default_factory=list)

    def flag(self, text: str):
        if text not in self.red_flags:
            self.red_flags.append(text)

    @property
    def family(self):
        return self.part["material"]["family"]

    @property
    def T(self):
        return self.part.get("thickness_in")

    def ref(self, f: dict | None) -> str:
        d = self.part["drawing"]
        base = f"DWG {d['number']} rev {d['revision']}"
        r = (f or {}).get("ref") or {}
        bits = [f"{k} {r[k]}" for k in ("sheet", "view", "section", "detail", "zone") if r.get(k)]
        if bits:
            return f"as shown on {base} " + ", ".join(bits)
        if f is not None:
            self.hold(f"{f['id']}: drawing does not locate this feature by sheet/view/zone; confirm the location "
                      f"on {base} before cutting (not invented)")
        return f"per {base} (location reference not stated on drawing)"

    def hold(self, text: str):
        if text not in self.holds:
            self.holds.append(text)

    def note_source(self, row: dict | None):
        if row and not row.get("qualified"):
            self.data_notes.add(row.get("source", "unqualified data"))


# ---------------------------------------------------------------- capability helpers
def _step(table, t):
    """Smallest table thickness >= t (conservative); None if beyond the table."""
    for th, v in sorted(table):
        if t <= th + 1e-9:
            return v
    return None


def _interp(table, t):
    pts = sorted(table)
    if not pts or t < pts[0][0] - 1e-9 or t > pts[-1][0] + 1e-9:
        return None
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= t <= x1:
            return y0 + (y1 - y0) * (t - x0) / (x1 - x0) if x1 > x0 else y0
    return pts[-1][1]


def laser_capability(ctx: Ctx, dia: float):
    """(capable, demonstrated total tolerance width or None, machine, reasons)."""
    lasers = ctx.db.available_machines("laser")
    if not lasers:
        return False, None, None, ["no available laser"]
    m = lasers[0]
    ctx.note_source(m)
    T, why = ctx.T, []
    cap = m["limits"]["max_thickness"].get(ctx.family)
    if T is None:
        return False, None, m, ["part has no sheet/plate thickness"]
    if cap is None or T > cap:
        why.append(f"{ctx.family} {fmt(T)} in exceeds laser limit {cap}")
    ratio = m["capability"].get("min_hole_dia_ratio", 1.0)
    if dia < ratio * T:
        why.append(f"Ø{fmt(dia)} is below the laser minimum of {ratio} x thickness ({fmt(ratio * T)})")
    tol = _step(m["capability"].get("hole_total_tol_in", []), T)
    if tol is None:
        why.append(f"no demonstrated laser hole capability recorded at {fmt(T)} in")
    return not why, tol, m, why


def band(ctx: Ctx, lim: dict) -> str:
    """'laser', 'red_flag' or 'machine' from the configured tolerance bands (limits are never altered)."""
    if lim["lower"] is None:
        return "untoleranced"
    basis = ctx.cfg["loose_hole_tolerance_basis"]
    w = lim["total_width"] if basis == "total_width" else lim["per_side"]
    if w >= ctx.cfg["loose_hole_tolerance_in"] - 1e-9:
        return "laser"
    if w <= ctx.cfg["machining_band_max_in"] + 1e-9:
        return "machine"
    return "red_flag"


def loose(ctx: Ctx, lim: dict) -> bool:
    if lim["lower"] is None:
        return False
    basis = ctx.cfg["loose_hole_tolerance_basis"]
    val = lim["total_width"] if basis == "total_width" else lim["per_side"]
    return val >= ctx.cfg["loose_hole_tolerance_in"] - 1e-9


def rpm(sfm: float, dia_in: float, max_rpm: float | None) -> float:
    r = sfm * IN_PER_MIN_TO_RPM / dia_in
    return min(r, max_rpm) if max_rpm else r


def _cut(ctx, kind, machine, dia, depth):
    """Programmed cutting minutes for one instance, or None when no approved parameters exist."""
    cp = ctx.db.cutting(kind, ctx.family, machine["class"])
    if not cp:
        ctx.hold(f"no approved {kind} cutting parameters for {ctx.family}; add them to the capability database")
        return None, None
    ctx.note_source(cp)
    n = rpm(cp["surface_ft_min"], dia, machine["limits"].get("max_rpm"))
    feed = (cp["feed_in_rev"] or 0) * max(dia / 0.25, 0.5)  # feed per rev scales with diameter
    return (depth / (n * feed) if feed else None), round(n)


# ---------------------------------------------------------------- tooling selection
def pick_drill(ctx, dia_lo, dia_hi=None, cls="knee_mill"):
    for t in ctx.db.tools("drill"):
        if cls in t["machine_classes"] and dia_lo - 1e-6 <= t["size_in"] <= (dia_hi if dia_hi else dia_lo + 1e-6) + 1e-6:
            ctx.note_source(t)
            return t
    return None


def pick_reamer(ctx, lim):
    for t in ctx.db.tools("reamer"):
        lo, hi = t["attrs"]["produces_in"]
        if lim["lower"] - 1e-9 <= lo and hi <= lim["upper"] + 1e-9:
            ctx.note_source(t)
            return t
    return None


def pick_tap(ctx, designation, cls_, blind):
    style = "bottoming" if blind else "spiral point"
    for t in ctx.db.tools("tap"):
        a = t["attrs"]
        if a["designation"] == designation and cls_ in a["classes"] and a["style"] == style:
            ctx.note_source(t)
            return t
    return None


def pick_countersink(ctx, angle, dia_upper):
    for t in ctx.db.tools("countersink"):
        if t["attrs"]["angle_deg"] == angle and t["attrs"]["max_dia_in"] >= dia_upper:
            ctx.note_source(t)
            return t
    return None


def pick_counterbore(ctx, lim, pilot_dia):
    for t in ctx.db.tools("counterbore"):
        if lim["lower"] - 1e-9 <= t["size_in"] <= lim["upper"] + 1e-9 and abs(t["attrs"]["pilot_in"] - pilot_dia) <= 0.006:
            ctx.note_source(t)
            return t
    return None


def hole_gage(ctx, lim):
    """Caliper for bands of .010 and wider; pin gages up to their range; bore gage above it."""
    if (lim["total_width"] or 1) > 0.010:
        return gage_for(ctx, "caliper")
    pins = ctx.db.gage("pin_set")
    if pins and lim["upper"] <= pins["attrs"].get("max_in", 0) + 1e-9:
        return gage_for(ctx, "pin_set")
    return gage_for(ctx, "bore_gage") or gage_for(ctx, "micrometer")


def gage_for(ctx, kind, **match):
    g = ctx.db.gage(kind, **match)
    return g["id"] + " " + g["description"] if g else None


# ---------------------------------------------------------------- feature decisions
def _instances(f):
    return int(f.get("qty") or len(f.get("positions") or []) or 1)


def decide_hole(ctx: Ctx, f: dict) -> dict:
    lim = limits(f["diameter"], ctx.part["drawing"].get("general_tolerance"))
    q = _instances(f)
    d = {"feature": f["id"], "type": "hole", "qty": q, "limits": lim, "alternatives": [], "steps": []}
    if lim["lower"] is None:
        ctx.hold(f"{f['id']}: Ø{fmt(lim['nominal'])} has no tolerance and the drawing states no general "
                 f"tolerance for it; resolve before routing")
    form = ctx.part["form"]
    b = band(ctx, lim)
    is_loose = b == "laser"
    basis = ctx.cfg["loose_hole_tolerance_basis"]
    w = lim["total_width"] if basis == "total_width" else lim["per_side"]
    d["band"] = b
    d["tolerance_class"] = (f"{b.replace('_', ' ')} band ({basis.replace('_', ' ')} {fmt(w or 0)}; laser >= "
                            f"{fmt(ctx.cfg['loose_hole_tolerance_in'])}, machine <= "
                            f"{fmt(ctx.cfg['machining_band_max_in'])}, red flag between)") if b != "untoleranced" else b
    if b == "red_flag":
        ctx.flag(f"{f['id']}: Ø{fmt_lim(lim)} ({basis.replace('_', ' ')} {fmt(w)}) is between the machining and laser "
                 f"bands; laser-versus-machining evaluated below, confirm the choice")
    if form == "block":
        return _machined_hole(ctx, f, d, lim, from_solid=True)
    ok, ltol, laser, why = laser_capability(ctx, lim["nominal"])
    thick = ctx.T > ctx.cfg["thick_material_threshold_in"]
    after_form = bool(f.get("after_forming"))
    if lim["lower"] is None:
        d.update(method="hold", reason="no tolerance")
        return d
    if b == "machine":
        d["alternatives"].append({"method": "laser to size", "rejected": f"{basis.replace('_', ' ')} {fmt(w)} is in "
                                  f"the machining band (<= {fmt(ctx.cfg['machining_band_max_in'])}); owner default is "
                                  f"machining to final size"})
        return _machined_hole(ctx, f, d, lim, from_solid=False)
    laser_fits = ok and not after_form and (is_loose or ltol <= lim["total_width"] + 1e-9) and \
        not (b == "red_flag" and thick)
    if laser_fits:
        reason = ("laser band and the laser can cut it" if is_loose else
                  f"red-flag band: demonstrated laser capability {fmt(ltol)} total at {fmt(ctx.T)} in fits the "
                  f"{fmt(lim['total_width'])} band, so laser is chosen over a machining setup")
        d.update(method="laser", reason=reason)
        d["steps"].append({"wc": "LASER", "action": "laser", "dia": lim["nominal"], "lim": lim})
        d["alternatives"].append({"method": "machine to size", "rejected": "adds a setup and handling the "
                                  "tolerance does not require" if is_loose else
                                  "demonstrated laser capability holds the band without a secondary setup"})
        return d
    if is_loose and not ok:
        d["alternatives"].append({"method": "laser", "rejected": "; ".join(why)})
        return _machined_hole(ctx, f, d, lim, from_solid=True)
    d["alternatives"].append({"method": "laser to size", "rejected": "; ".join(why) if why else
                              ("finished after forming to avoid distortion" if after_form else
                               f"red-flag band in material over {fmt(ctx.cfg['thick_material_threshold_in'])} in"
                               if thick and b == "red_flag" else
                               f"demonstrated laser capability {fmt(ltol)} total exceeds the {fmt(lim['total_width'])} band")})
    return _machined_hole(ctx, f, d, lim, from_solid=False)


def _machined_hole(ctx, f, d, lim, *, from_solid):
    """Drill, or laser undersize / drill, then ream or bore to size. Picks the method that avoids drilling
    from solid where the laser can pre-cut."""
    lo, hi = (lim["lower"], lim["upper"]) if lim["lower"] is not None else (lim["nominal"], lim["nominal"])
    drill_only = pick_drill(ctx, lo, hi)
    km = (ctx.db.available_machines("knee_mill") or ctx.db.available_machines("cnc_mill") or [None])[0]
    drill_cap = (km or {}).get("capability", {}).get("drill_total_tol_in")
    if drill_only and drill_cap is not None and (lim["total_width"] or 0) >= drill_cap - 1e-9:
        d.update(method="drill", reason=f"a {drill_only['attrs']['name']} drill ({fmt(drill_only['size_in'])}) "
                 f"falls inside {fmt_lim(lim)} and the band is at least the {fmt(drill_cap)} demonstrated drilled-hole "
                 f"capability of {km['id']}")
        d["steps"].append({"wc": "MILL", "action": "drill", "tool": drill_only, "lim": lim})
        d["alternatives"].append({"method": "ream", "rejected": "not required by the tolerance"})
        return d
    reamer = pick_reamer(ctx, lim)
    allow = ctx.db.allowance("ream", ctx.family, lim["nominal"]) if reamer else None
    ctx.note_source(allow)
    if reamer and allow:
        pilot = reamer["size_in"] - allow["stock_on_dia_in"]
        can_laser = False
        if ctx.part["form"] != "block" and ctx.T:
            ok, ltol, _, why = laser_capability(ctx, pilot)
            min_left = allow["stock_on_dia_in"] - (ltol or 1) / 2
            can_laser = ok and min_left >= ctx.cfg["min_finish_stock_on_dia_in"]
            if not can_laser:
                d["alternatives"].append({"method": "laser undersize then ream",
                                          "rejected": "; ".join(why) or f"laser tolerance leaves {fmt(min_left)} "
                                          f"stock, below the {fmt(ctx.cfg['min_finish_stock_on_dia_in'])} minimum"})
        if can_laser:
            d.update(method="laser undersize + ream", reason=f"laser Ø{fmt(pilot)} pilot ({fmt(allow['stock_on_dia_in'])} "
                     f"on diameter left for the reamer, allowance from capability data), then ream with "
                     f"{reamer['description']} producing {fmt(reamer['attrs']['produces_in'][0])}-"
                     f"{fmt(reamer['attrs']['produces_in'][1])} inside {fmt_lim(lim)}; avoids drilling from solid")
            d["steps"] += [{"wc": "LASER", "action": "laser", "dia": pilot, "pilot_for": "ream", "lim": lim},
                           {"wc": "MILL", "action": "ream", "tool": reamer, "lim": lim, "pilot": pilot}]
            d["alternatives"].append({"method": "drill and ream from solid", "rejected": "extra drilling the laser "
                                      "pre-cut makes unnecessary"})
            return d
        window = [t for t in ctx.db.tools("drill") if reamer["size_in"] - 2 * allow["stock_on_dia_in"] - 1e-9
                  <= t["size_in"] <= reamer["size_in"] - allow["stock_on_dia_in"] / 2 + 1e-9]
        drill = window[-1] if window else None  # largest drill that still leaves reaming stock
        ctx.note_source(drill)
        if drill:
            d.update(method="drill + ream", reason=f"drill {drill['attrs']['name']} ({fmt(drill['size_in'])}) "
                     f"then ream with {reamer['description']} to {fmt_lim(lim)}")
            d["steps"] += [{"wc": "MILL", "action": "drill", "tool": drill, "lim": None},
                           {"wc": "MILL", "action": "ream", "tool": reamer, "lim": lim, "pilot": drill["size_in"]}]
            return d
    if lim["nominal"] >= 0.5:
        d.update(method="bore / interpolate", reason="no reamer in inventory holds the band; bore on the CNC")
        d["steps"].append({"wc": "CNC_MILL", "action": "bore", "lim": lim})
        return d
    d.update(method="hold", reason=f"no drill, reamer or qualified allowance in inventory holds {fmt_lim(lim)}")
    ctx.hold(f"{f['id']}: no tool in the capability database can produce Ø{fmt_lim(lim)} ({ctx.family}); "
             f"add a qualified tool or allowance")
    return d


def decide_tapped(ctx: Ctx, f: dict) -> dict:
    th = f["thread"]
    blind = not f.get("through", True)
    q = _instances(f)
    d = {"feature": f["id"], "type": "tapped", "qty": q, "alternatives": [], "steps": [], "thread": th}
    tap = pick_tap(ctx, th["designation"], th.get("class", "2B"), blind)
    if not tap:
        d.update(method="hold", reason=f"no {'bottoming' if blind else 'spiral point'} {th['designation']} "
                 f"{th.get('class', '2B')} tap in inventory")
        ctx.hold(f"{f['id']}: no {th['designation']} {th.get('class', '2B')} tap in the capability database")
        return d
    drill_d = tap["attrs"]["recommended_drill_in"]
    pct = percent_thread(tap["attrs"]["major_in"] * 25.4, drill_d * 25.4, tap["attrs"]["pitch_in"] * 25.4)
    if not (ENGAGEMENT_RANGE[0] <= pct <= ENGAGEMENT_RANGE[1]):
        ctx.hold(f"{f['id']}: tap drill {fmt(drill_d)} gives {pct:.0f}% thread, outside "
                 f"{ENGAGEMENT_RANGE[0]:.0f}-{ENGAGEMENT_RANGE[1]:.0f}%")
    pilot = "drill"
    if ctx.part["form"] != "block" and ctx.T:
        ok, ltol, _, why = laser_capability(ctx, drill_d)
        if ok:
            ext = [percent_thread(tap["attrs"]["major_in"] * 25.4, (drill_d + s * ltol / 2) * 25.4,
                                  tap["attrs"]["pitch_in"] * 25.4) for s in (-1, 1)]
            lo_pct, hi_pct = ctx.cfg["laser_pilot_thread_pct"]
            if all(lo_pct <= e <= hi_pct for e in ext) and not blind:
                pilot = "laser"
                d["pilot_reason"] = (f"laser pilot Ø{fmt(drill_d)} ± {fmt(ltol / 2)} gives {min(ext):.0f}-"
                                     f"{max(ext):.0f}% thread, inside the {lo_pct:.0f}-{hi_pct:.0f}% window")
            else:
                d["alternatives"].append({"method": "laser pilot", "rejected": "blind hole" if blind else
                                          f"laser tolerance gives {min(ext):.0f}-{max(ext):.0f}% thread"})
        else:
            d["alternatives"].append({"method": "laser pilot", "rejected": "; ".join(why)})
    if pilot == "laser":
        d["steps"].append({"wc": "LASER", "action": "laser", "dia": drill_d, "pilot_for": "tap"})
    else:
        drill = pick_drill(ctx, drill_d)
        if not drill:
            ctx.hold(f"{f['id']}: tap drill {fmt(drill_d)} not in inventory")
        d["steps"].append({"wc": "MILL", "action": "drill", "tool": drill, "dia": drill_d, "for_tap": True})
    d["steps"].append({"wc": "MILL", "action": "tap", "tool": tap})
    d.update(method=f"{'laser' if pilot == 'laser' else 'drill'} pilot + tap",
             reason=f"{tap['description']} on {'tap drill ' + fmt(drill_d)} ({pct:.0f}% thread at nominal)")
    return d


def decide_countersink(ctx: Ctx, f: dict) -> dict:
    hole = limits(f["diameter"], ctx.part["drawing"].get("general_tolerance"))
    csk = limits(f["csk"]["diameter"], ctx.part["drawing"].get("general_tolerance"))
    ang = f["csk"]["angle_deg"]
    d = decide_hole(ctx, dict(f, after_forming=False)) if ctx.part["form"] != "block" else \
        _machined_hole(ctx, f, {"feature": f["id"], "type": "hole", "qty": _instances(f), "limits": hole,
                                "alternatives": [], "steps": []}, hole, from_solid=True)
    d["type"], d["csk"] = "countersink", {"limits": csk, "angle": ang}
    tool = pick_countersink(ctx, ang, csk["upper"] or csk["nominal"])
    if not tool:
        ctx.hold(f"{f['id']}: no {ang}° countersink in inventory reaches Ø{fmt(csk['upper'] or csk['nominal'])}")
    d["steps"].append({"wc": "MILL", "action": "countersink", "tool": tool, "lim": csk, "angle": ang})
    d["method"] = f"{d.get('method')} + countersink"
    d["alternatives"].append({"method": "countersink on CNC", "rejected": "standalone countersinking does not "
                              "justify a CNC setup (owner default: knee mill)"})
    return d


def decide_counterbore(ctx: Ctx, f: dict) -> dict:
    cb = limits(f["cbore"]["diameter"], ctx.part["drawing"].get("general_tolerance"))
    depth = limits(f["cbore"]["depth"], ctx.part["drawing"].get("general_tolerance"))
    d = decide_hole(ctx, dict(f, after_forming=False)) if ctx.part["form"] != "block" else \
        _machined_hole(ctx, f, {"feature": f["id"], "type": "hole", "qty": _instances(f),
                                "limits": limits(f["diameter"]), "alternatives": [], "steps": []},
                       limits(f["diameter"]), from_solid=True)
    hole = d["limits"]
    tool = pick_counterbore(ctx, cb, hole["nominal"])
    if not tool:
        ctx.hold(f"{f['id']}: no counterbore in inventory holds Ø{fmt_lim(cb)} on a Ø{fmt(hole['nominal'])} pilot")
    d["type"], d["cbore"] = "counterbore", {"limits": cb, "depth": depth}
    d["steps"].append({"wc": "MILL", "action": "counterbore", "tool": tool, "lim": cb, "depth": depth})
    d["method"] = f"{d.get('method')} + counterbore"
    return d


def decide_pocket(ctx: Ctx, f: dict) -> dict:
    dims = {k: limits(f[k], ctx.part["drawing"].get("general_tolerance")) for k in ("length", "width", "depth")}
    em = next((t for t in ctx.db.tools("end_mill") if t["size_in"] <= min(dims["width"]["nominal"], 0.75) - 1e-6
               and t["size_in"] / 2 <= (f.get("corner_radius_in") or t["size_in"] / 2) + 1e-9), None)
    em = em or next(iter(ctx.db.tools("end_mill")), None)
    ctx.note_source(em)
    d = {"feature": f["id"], "type": f["type"], "qty": _instances(f), "dims": dims, "alternatives": [],
         "steps": [{"wc": "MILL", "action": "mill_" + f["type"], "tool": em, "dims": dims}],
         "method": f"mill {f['type']}", "reason": f"{em['description'] if em else 'end mill'} sized to the "
         f"{fmt(dims['width']['nominal'])} width" + (f" and {fmt(f['corner_radius_in'])} corner radius"
                                                    if f.get("corner_radius_in") else "")}
    if not em:
        ctx.hold(f"{f['id']}: no end mill in inventory")
    return d


DECIDERS = {"hole": decide_hole, "tapped": decide_tapped, "countersink": decide_countersink,
            "counterbore": decide_counterbore, "pocket": decide_pocket, "slot": decide_pocket}


# ---------------------------------------------------------------- stock and nest
def choose_stock(ctx: Ctx) -> dict:
    p = ctx.part
    if p["form"] in ("flat", "formed"):
        T = ctx.T
        L, W = p["flat_size_in"]
        rows = [s for s in ctx.db.stock(ctx.family) if s["form"] in ("sheet", "plate")]
        exact = [s for s in rows if abs(s["thickness_in"] - T) <= 0.0005]
        alts = []
        thicker = [s for s in rows if s["thickness_in"] > T + 0.0005]
        if thicker:
            t = thicker[0]
            removed = L * W * (t["thickness_in"] - T)
            alts.append({"stock": t["id"], "rejected": f"machining {fmt(t['thickness_in'])} in stock down to "
                         f"{fmt(T)} in removes {removed:.2f} in³ per part and adds a mill setup; owner default: "
                         f"never select thicker stock and machine it down without an overriding reason"})
        if not exact:
            ctx.hold(f"no {ctx.family} sheet/plate stocked at {fmt(T)} in; buy {fmt(T)} in stock (not machined "
                     f"down from thicker stock)")
            return {"chosen": None, "alternatives": alts}
        ctx.note_source(exact[0])
        best = None
        for s in exact:
            n = nest_grid(L, W, p["quantity"], s["length_in"], s["width_in"], ctx)
            if n and (best is None or n["sheets"] * s["length_in"] * s["width_in"] < best[1]["sheets"] *
                      best[0]["length_in"] * best[0]["width_in"]):
                best = (s, n)
        if not best:
            ctx.hold(f"{fmt(L)} x {fmt(W)} blank does not fit any stocked {fmt(T)} in sheet")
            return {"chosen": None, "alternatives": alts}
        s, n = best
        sheet_lb = s["length_in"] * s["width_in"] * T * s["density_lb_in3"]
        part_lb = L * W * T * s["density_lb_in3"]
        return {"chosen": s, "nest": n, "sheet_lb": round(sheet_lb, 3), "part_blank_lb": round(part_lb, 4),
                "full_sheet_cost": round(sheet_lb * n["sheets"] * s["price_lb"], 2),
                "yield_pct": round(100 * part_lb * p["quantity"] / (sheet_lb * n["sheets"]), 1),
                "drop": n["drop"], "alternatives": alts,
                "reason": f"{s['spec']} {fmt(T)} in {s['form']} {s['width_in']:g} x {s['length_in']:g} matches the part "
                          f"thickness; laser cut, no stock removal"}
    # block: bar or plate with face stock
    L, W, H = p["envelope_in"]
    face = 0.0625
    need = sorted([W + 2 * face, H + 2 * face])
    bars = [s for s in ctx.db.stock(ctx.family, "bar")
            if sorted([s["width_in"], s["thickness_in"]])[0] >= need[0] - 1e-9 and
            sorted([s["width_in"], s["thickness_in"]])[1] >= need[1] - 1e-9]
    bars.sort(key=lambda s: s["width_in"] * s["thickness_in"])
    if not bars:
        ctx.hold(f"no {ctx.family} bar stocked large enough for {fmt(W)} x {fmt(H)} plus face stock")
        return {"chosen": None, "alternatives": []}
    s = bars[0]
    ctx.note_source(s)
    blank_len = L + 2 * face + 0.0625  # + saw kerf
    per_bar = int(s["length_in"] // blank_len)
    q = p["quantity"]
    nbars = math.ceil(q / per_bar)
    lb = blank_len * s["width_in"] * s["thickness_in"] * s["density_lb_in3"]
    removed = blank_len * s["width_in"] * s["thickness_in"] - L * W * H
    return {"chosen": s, "blank_in": [round(blank_len, 4), s["width_in"], s["thickness_in"]], "per_bar": per_bar,
            "bars": nbars, "blank_lb": round(lb, 4), "cost_lot": round(lb * q * s["price_lb"], 2),
            "removed_in3": round(removed, 3), "alternatives": [],
            "reason": f"smallest stocked {s['spec']} section that cleans up {fmt(W)} x {fmt(H)} with {fmt(face)} face "
                      f"stock per side"}


def nest_grid(L, W, q, SL, SW, ctx):
    lasers = ctx.db.available_machines("laser")
    cap = lasers[0]["capability"] if lasers else {"part_gap_in": 0.25, "sheet_margin_in": 0.5}
    gap, margin = cap["part_gap_in"], cap["sheet_margin_in"]
    best = None
    for a, b, rot in ((L, W, False), (W, L, True)):
        along = int((SL - 2 * margin + gap) // (a + gap))
        across = int((SW - 2 * margin + gap) // (b + gap))
        per = along * across
        if per <= 0:
            continue
        sheets = math.ceil(q / per)
        last = q - per * (sheets - 1)
        used_len = 2 * margin + math.ceil(last / across) * (a + gap) - gap
        drop = {"length": round(max(SL - used_len - gap, 0), 3), "width": SW}
        if best is None or sheets < best["sheets"] or (sheets == best["sheets"] and drop["length"] > best["drop"]["length"]):
            best = {"per_sheet": per, "sheets": sheets, "along": along, "across": across, "rotated": rot,
                    "last_sheet_parts": last, "drop": drop, "sheet": [SL, SW]}
    return best


# ---------------------------------------------------------------- operations
def _mill_class_decision(ctx: Ctx, decisions: list) -> tuple[str, dict]:
    """Knee mill unless a CNC setup is already justified (pockets, bores, block squaring that is cheaper on
    CNC) and consolidating the secondary features there costs less. Returns (class, explanation)."""
    needs_cnc = [d["feature"] for d in decisions for s in d["steps"] if s["wc"] == "CNC_MILL"]
    mill_steps = [s for d in decisions for s in d["steps"] if s["wc"] in ("MILL", "CNC_MILL")]
    if not mill_steps:
        return None, {}
    km = (ctx.db.available_machines("knee_mill") or [None])[0]
    vmc = (ctx.db.available_machines("cnc_mill") or [None])[0]
    q = ctx.part["quantity"]
    costs = {}
    for m in (km, vmc):
        if not m:
            continue
        run = sum(_step_minutes(ctx, s, m)[1] for s in mill_steps if not (m["class"] == "knee_mill" and s["wc"] == "CNC_MILL"))
        pocket = sum(_bulk_removal(ctx, d, m) for d in decisions)
        run += pocket + m["capability"].get("load_sec", 0) / 60
        if ctx.part["form"] == "block":
            run += _square_block(ctx, m)
        setup = m["setup_min"] + m["capability"].get("programming_min", 0)
        costs[m["class"]] = {"machine": m["id"], "setup_min": round(setup, 2), "run_min": round(run, 3),
                             "cost": round((setup + run * q) * m["rate_hr"] / 60, 2), "rate_hr": m["rate_hr"]}
    if needs_cnc and "cnc_mill" in costs:
        return "cnc_mill", {"why": f"{', '.join(needs_cnc)} require the CNC; compatible secondary features are "
                            f"consolidated into that setup", "costs": costs}
    if "knee_mill" in costs and "cnc_mill" in costs:
        k, c = costs["knee_mill"], costs["cnc_mill"]
        if c["cost"] < k["cost"] and (ctx.part["form"] == "block" or any(d["type"] in ("pocket", "slot") for d in decisions)):
            return "cnc_mill", {"why": f"CNC ${c['cost']:.2f} vs knee mill ${k['cost']:.2f} for {q} parts "
                                f"(setup + programming {c['setup_min']} min vs {k['setup_min']} min)", "costs": costs}
        return "knee_mill", {"why": f"knee mill ${k['cost']:.2f} vs CNC ${c['cost']:.2f} for {q} parts: the "
                             f"secondary work does not justify CNC setup and programming", "costs": costs}
    only = next(iter(costs))
    return only, {"why": f"only a {only.replace('_', ' ')} is available", "costs": costs}


def _bulk_removal(ctx, d, m):
    if d["type"] not in ("pocket", "slot"):
        return 0.0
    dims = d["dims"]
    vol = dims["length"]["nominal"] * dims["width"]["nominal"] * dims["depth"]["nominal"] * d["qty"]
    rate = m["capability"].get("removal_in3_min", {}).get(ctx.family)
    fin = m["capability"].get("finish_in2_min", {}).get(ctx.family)
    area = d["qty"] * (2 * (dims["length"]["nominal"] + dims["width"]["nominal"]) * dims["depth"]["nominal"]
                       + dims["length"]["nominal"] * dims["width"]["nominal"])
    if not rate or not fin:
        ctx.hold(f"no removal rate for {ctx.family} on {m['id']}")
        return 0.0
    return vol / rate + area / fin


def _square_block(ctx, m):
    L, W, H = ctx.part["envelope_in"]
    st = choose_stock(ctx)
    if not st.get("chosen"):
        return 0.0
    removed = st["removed_in3"]
    area = 2 * (L * W + L * H + W * H)
    rate = m["capability"]["removal_in3_min"][ctx.family]
    fin = m["capability"]["finish_in2_min"][ctx.family]
    return removed / rate + area / fin + (5 * 30 / 60 if m["class"] == "knee_mill" else 0)  # 5 re-clamps on manual


def _step_minutes(ctx, s, m):
    """(programmed cutting minutes, realistic cycle minutes) for one step on machine m, all instances."""
    q = s.get("_qty", 1)
    T = ctx.T or (ctx.part.get("envelope_in") or [0, 0, 0])[2]
    a = s["action"]
    handling = m["capability"].get("handling_sec_per_feature", 0) / 60
    if a in ("drill", "ream"):
        tool = s.get("tool")
        dia = tool["size_in"] if tool else s.get("dia", 0.25)
        depth = (s.get("depth") or T) + 0.3 * dia + 0.06
        cut, _ = _cut(ctx, "drill" if a == "drill" else "reamer", m, dia, depth)
    elif a == "tap":
        tool = s["tool"]
        cp = ctx.db.cutting("tap", ctx.family, m["class"])
        ctx.note_source(cp)
        n = rpm(cp["surface_ft_min"], tool["attrs"]["major_in"], m["limits"].get("max_rpm")) if cp else None
        depth = s.get("depth") or T
        cut = 2 * depth / (n * tool["attrs"]["pitch_in"]) if n else None
    elif a in ("countersink", "counterbore"):
        tool = s.get("tool")
        lim = s["lim"]
        if a == "countersink":
            ang = math.radians(s["angle"] / 2)
            depth = (lim["upper"] or lim["nominal"]) / 2 / math.tan(ang)
        else:
            depth = s["depth"]["nominal"]
        cut, _ = _cut(ctx, a, m, tool["size_in"] if tool else lim["nominal"], depth)
    elif a == "bore":
        cut = 1.5  # single-point boring allowance per hole
        if "boring time is a 1.5 min/hole allowance, not computed from qualified boring data" not in ctx.estimates:
            ctx.estimates.append("boring time is a 1.5 min/hole allowance, not computed from qualified boring data")
    else:
        return 0.0, 0.0
    cut = cut or 0.0
    return cut * q, (cut + handling) * q


# ---------------------------------------------------------------- plan
def plan_part(part: dict, db, config: dict | None = None) -> dict:
    if part.get("schema") != SCHEMA_IN:
        raise ValueError(f"expected {SCHEMA_IN}")
    cfg = dict(DEFAULT_CONFIG, **(config or {}))
    ctx = Ctx(part, db, cfg)
    for u in part.get("unresolved") or []:
        ctx.hold(f"unresolved drawing requirement: {u}")
    decisions = []
    for f in part.get("features") or []:
        fn = DECIDERS.get(f["type"])
        if not fn:
            ctx.hold(f"{f['id']}: feature type '{f['type']}' has no planning rule")
            continue
        d = fn(ctx, f)
        for s in d["steps"]:
            s["_qty"] = d["qty"]
            s["_feature"] = f
            s["_ref"] = ctx.ref(f)
        decisions.append(d)
    stock = choose_stock(ctx)
    mill_class, mill_why = _mill_class_decision(ctx, decisions)
    ops = _build_ops(ctx, decisions, stock, mill_class, mill_why)
    plan = {
        "schema": SCHEMA_OUT,
        "part": {k: part.get(k) for k in ("part_number", "revision", "title", "form", "quantity", "thickness_in",
                                          "flat_size_in", "envelope_in")},
        "drawing": part["drawing"], "material": part["material"],
        "config": cfg,
        "data_source": {"dataset": db.meta().get("dataset"), "synthetic": db.synthetic,
                        "unqualified_sources": sorted(ctx.data_notes)},
        "decisions": [_public(d) for d in decisions],
        "stock": _public(stock),
        "mill": {"class": mill_class, **mill_why} if mill_class else None,
        "operations": ops,
        "holds": ctx.holds,
        "estimates": ctx.estimates,
        "red_flags": ctx.red_flags,
    }
    plan["economics"] = economics(ctx, plan)
    plan["findings"] = routing_findings(plan)
    plan["status"] = "blocked" if ctx.holds or any(f["severity"] == "reject" for f in plan["findings"]) else \
        "red_flag_review" if ctx.red_flags else "review_required"
    return plan


def _public(obj):
    if isinstance(obj, dict):
        return {k: _public(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_public(v) for v in obj]
    return obj


def _tool_label(t):
    return f"{t['description']} [{t['id']}]" if t else "TOOL NOT IN INVENTORY"


def _build_ops(ctx: Ctx, decisions, stock, mill_class, mill_why):
    p, q = ctx.part, ctx.part["quantity"]
    ops = []
    dwg = f"DWG {p['drawing']['number']} rev {p['drawing']['revision']}"

    def add(wc, machine, title, instructions, *, setup_min, prog_min, cycle_min, tooling=(), gages=(),
            inspection=None, depends=None, prepares=None, records=(), features=(), basis=""):
        ops.append({"seq": 10 * (len(ops) + 1), "work_center": wc, "machine": machine["id"] if machine else None,
                    "machine_name": machine["name"] if machine else None, "title": title,
                    "instructions": instructions, "setup_min": round(setup_min, 2),
                    "programmed_min_each": round(prog_min, 3), "cycle_min_each": round(cycle_min, 3),
                    "tooling": list(tooling), "gages": [g for g in gages if g], "inspection": inspection,
                    "depends_on": depends, "prepares_for": prepares, "records": list(records),
                    "features": list(features), "basis": basis, "drawing": dwg})

    laser_steps = [s for d in decisions for s in d["steps"] if s["wc"] == "LASER"]
    mill_steps = [s for d in decisions for s in d["steps"] if s["wc"] in ("MILL", "CNC_MILL")]
    after = [s for s in mill_steps if s["_feature"].get("after_forming")]
    before = [s for s in mill_steps if not s["_feature"].get("after_forming")]
    bends = p.get("bends") or []
    st = stock.get("chosen")
    mat_line = (f"{st['spec']} {fmt(st['thickness_in'])} in {st['form']}" if st and p["form"] != "block" else
                f"{st['spec']} {st['width_in']:g} x {st['thickness_in']:g} in bar" if st else "MATERIAL NOT SELECTED")
    if p["form"] in ("flat", "formed"):
        laser = (ctx.db.available_machines("laser") or [None])[0]
        L, W = p["flat_size_in"]
        T = ctx.T
        speed = _interp(laser["capability"]["cut_ipm"].get(ctx.family, []), T) if laser else None
        pierce_tab = laser["capability"]["pierce_sec"] if laser else {}
        pierce = next((v for k, v in sorted(((float(k), v) for k, v in pierce_tab.items() if k != "_default"))
                       if T <= k + 1e-9), pierce_tab.get("_default", 1.0))
        holes_perim = sum(math.pi * (s.get("dia") or s["lim"]["nominal"]) * s["_qty"] for s in laser_steps)
        perim = 2 * (L + W) + holes_perim
        pierces = 1 + sum(s["_qty"] for s in laser_steps)
        if not speed:
            ctx.hold(f"no laser cut speed for {ctx.family} {fmt(T)} in")
            speed = float("inf")
        prog = perim / speed + pierces * pierce / 60
        n = stock.get("nest") or {}
        load = (laser["capability"]["load_unload_sec_per_sheet"] / 60 * n.get("sheets", 1) / q) if laser else 0
        lines = [f"Load {mat_line} sheet {st['width_in']:g} x {st['length_in']:g} (verify heat/lot against cert; "
                 f"record heat/lot)." if st else "Material not selected: see holds.",
                 f"Run nest program for {p['part_number']} rev {p['revision']}: {n.get('per_sheet', '?')} per sheet, "
                 f"{n.get('sheets', '?')} sheet(s) for {q} parts.",
                 f"Cut outline {fmt(L)} x {fmt(W)} flat blank per {dwg}."]
        for s in laser_steps:
            f = s["_feature"]
            if s.get("pilot_for") == "ream":
                lines.append(f"Laser ({s['_qty']}) Ø{fmt(s['dia'])} pilot holes (undersize for reaming to "
                             f"Ø{fmt_lim(s['lim'])} in a later operation) {s['_ref']}.")
            elif s.get("pilot_for") == "tap":
                lines.append(f"Laser ({s['_qty']}) Ø{fmt(s['dia'])} tap pilot holes for {f['thread']['designation']} "
                             f"{f['thread'].get('class', '2B')} {s['_ref']}.")
            else:
                lines.append(f"Laser ({s['_qty']}) Ø{fmt_lim(s['lim'])} holes {s['_ref']}.")
        lines.append("Remove parts from skeleton; separate good parts; return usable drop to stock with heat/lot "
                     "marked." if n.get("drop", {}).get("length", 0) >= 6 else "Remove parts from skeleton.")
        lines.append(f"First piece: check blank {fmt(L)} x {fmt(W)} and laser hole sizes with "
                     f"{gage_for(ctx, 'caliper') or 'caliper'} before running the nest.")
        add("LASER", laser, "LASER CUT", lines, setup_min=laser["setup_min"] if laser else 0, prog_min=prog,
            cycle_min=prog + load, tooling=["nozzle and gas per material/thickness"],
            gages=[gage_for(ctx, "caliper"), gage_for(ctx, "pin_set")],
            inspection={"method": "first piece then 1 in 10", "characteristics": ["blank size", "laser hole sizes"]},
            prepares="edge condition for deburr and secondary operations",
            records=["material heat/lot", "nest program id", "sheets used", "qty cut", "drop returned"],
            features=[s["_feature"]["id"] for s in laser_steps],
            basis=f"{perim:.2f} in at {speed:.0f} ipm + {pierces} pierces x {pierce} s; sheet load "
                  f"{load:.2f} min/part")
    elif st:
        saw = (ctx.db.available_machines("saw") or [None])[0]
        bl = stock["blank_in"]
        sec_area = st["width_in"] * st["thickness_in"]
        rate = saw["capability"]["cut_in2_min"][ctx.family] if saw else None
        cut = sec_area / rate if rate else 0
        add("SAW", saw, "SAW", [f"Saw {mat_line} to {fmt(bl[0])} in blanks ({stock['per_bar']} per bar, "
                                f"{stock['bars']} bar(s) for {q} parts). Record heat/lot.",
                                "Deburr saw burr before machining."],
            setup_min=saw["setup_min"] if saw else 0, prog_min=cut,
            cycle_min=cut + (saw["capability"]["handling_sec"] / 60 if saw else 0),
            tooling=["bi-metal blade per material"], gages=[gage_for(ctx, "caliper")],
            inspection={"method": "first piece", "characteristics": ["blank length"]},
            records=["material heat/lot", "bars used"], basis=f"{sec_area:.2f} in² section at {rate} in²/min")
    if p["form"] in ("flat", "formed") and before:
        _mill_op(ctx, add, before, mill_class, mill_why, title_suffix="(flat, before forming)" if bends else "")
    if p["form"] in ("flat", "formed"):
        deb = (ctx.db.available_machines("deburr") or [None])[0]
        L, W = p["flat_size_in"]
        edge = 2 * (L + W) * 2
        er = p.get("edge_break") or {}
        cyc = (edge * deb["capability"]["sec_per_in_edge"] + deb["capability"]["handling_sec"]) / 60 if deb else 0
        lines = [f"Deburr all laser and machined edges, both sides" + (f": {er['text']} per {dwg}."
                                                                         if er.get("text") else " (break sharp edges).")]
        if bends:
            lines.append("Edge preparation is required before forming: remove dross and burrs at bend lines so "
                         "flanges seat on the die.")
        add("DEBURR", deb, "DEBURR", lines, setup_min=deb["setup_min"] if deb else 0, prog_min=0, cycle_min=cyc,
            tooling=["deburr tool, 120 grit or finer"], inspection={"method": "visual 100%", "characteristics":
                                                                    ["no burrs or sharp edges"]},
            prepares="forming" if bends else "inspection", basis=f"{edge:.1f} in edge at "
            f"{deb['capability']['sec_per_in_edge'] if deb else '?'} s/in + handling")
    if bends:
        br = (ctx.db.available_machines("brake") or [None])[0]
        nb = len(bends)
        lines = []
        for b in bends:
            ang = limits(b["angle_deg"], {"x.xxx": 1.0}) if isinstance(b["angle_deg"], dict) else \
                {"lower": b["angle_deg"] - 1, "upper": b["angle_deg"] + 1, "nominal": b["angle_deg"]}
            lines.append(f"Form bend {b['id']} to {ang['nominal']:g}° ({ang['lower']:g}°/{ang['upper']:g}°), inside "
                         f"radius {fmt(b.get('inside_radius_in') or 0)} {ctx.ref(b)}.")
        lines.append(f"First piece: check each angle with {gage_for(ctx, 'protractor')} and flange lengths with "
                     f"{gage_for(ctx, 'caliper')}; adjust before running the lot.")
        cyc = (nb * br["capability"]["sec_per_bend"] + br["capability"]["handling_sec"]) / 60 if br else 0
        add("BRAKE", br, "FORM", lines, setup_min=br["setup_min"] if br else 0, prog_min=0, cycle_min=cyc,
            tooling=[f"punch and die for {fmt(ctx.T)} in {ctx.family}, radius per drawing"],
            gages=[gage_for(ctx, "protractor"), gage_for(ctx, "caliper")],
            inspection={"method": "first piece then 1 in 10", "characteristics": ["bend angles", "flange lengths"]},
            depends="deburr complete", prepares="post-form machining" if after else "inspection",
            features=[b["id"] for b in bends], basis=f"{nb} bends x {br['capability']['sec_per_bend'] if br else '?'} s + handling")
    if p["form"] == "block" and mill_class:
        _mill_op(ctx, add, mill_steps, mill_class, mill_why, block=True)
    elif after:
        _mill_op(ctx, add, after, mill_class, mill_why, title_suffix="(after forming)",
                 distortion_note="Finish these features after forming so bending distortion does not move them.")
    ins = (ctx.db.available_machines("inspection") or [None])[0]
    chars = []
    for d in decisions:
        if d.get("limits") and d["limits"]["lower"] is not None:
            g = hole_gage(ctx, d["limits"])
            chars.append(f"({d['qty']}) Ø{fmt_lim(d['limits'])} [{d['feature']}] with {g}")
        if d["type"] == "tapped":
            chars.append(f"({d['qty']}) {d['thread']['designation']} {d['thread'].get('class', '2B')} threads "
                         f"[{d['feature']}] with {gage_for(ctx, 'thread_plug', designation=d['thread']['designation']) or 'THREAD GAGE NOT IN INVENTORY'}")
        if d.get("csk"):
            chars.append(f"({d['qty']}) countersink Ø{fmt_lim(d['csk']['limits'])} x {d['csk']['angle']}° "
                         f"[{d['feature']}] with {gage_for(ctx, 'countersink_gage')}")
        if d.get("cbore"):
            chars.append(f"({d['qty']}) counterbore Ø{fmt_lim(d['cbore']['limits'])} x {fmt_lim(d['cbore']['depth'])} deep "
                         f"[{d['feature']}] with {gage_for(ctx, 'caliper')}")
        if d.get("dims"):
            chars.append(f"{d['type']} [{d['feature']}] " + ", ".join(f"{k} {fmt_lim(v)}" for k, v in d["dims"].items())
                         + f" with {gage_for(ctx, 'caliper')}")
    for b in bends:
        chars.append(f"bend {b['id']} angle with {gage_for(ctx, 'protractor')}")
    sec = ins["capability"]["sec_per_characteristic"] if ins else 20
    samples = 1 + math.ceil(q / 10) + (1 if q > 1 else 0)
    add("INSPECT", ins, "FINAL INSPECTION",
        [f"Inspect per {dwg} and the inspection plan; sampling: {ctx.cfg['inspection_sampling']}.",
         *[f"Verify {c}." for c in chars],
         "Verify edges broken and no burrs; verify material cert and heat/lot recorded on every operation.",
         "Record measured values; record qty accepted and rejected with reasons; stamp and date."],
        setup_min=ins["setup_min"] if ins else 0, prog_min=0, cycle_min=len(chars) * sec / 60 * samples / q,
        gages=[], inspection={"method": ctx.cfg["inspection_sampling"], "characteristics": chars},
        depends="all prior operations accepted", records=["measured values", "qty accepted", "qty rejected",
                                                          "inspector stamp", "date"],
        basis=f"{len(chars)} characteristics x {sec} s x {samples} samples / {q}")
    return ops


def _mill_op(ctx, add, steps, mill_class, mill_why, *, title_suffix="", block=False, distortion_note=None):
    m = (ctx.db.available_machines(mill_class) or [None])[0]
    if not m:
        ctx.hold(f"no available {mill_class}")
        return
    p, q = ctx.part, ctx.part["quantity"]
    lines, tooling, gages, feats = [], [], [], []
    workholding = m["capability"].get("vise", "vise per setup sheet")
    if block:
        L, W, H = p["envelope_in"]
        lines.append(f"Setup: {workholding if m['class'] == 'knee_mill' else 'vise per N/C setup sheet'}; "
                     f"square blank to {fmt(L)} x {fmt(W)} x {fmt(H)} per DWG {p['drawing']['number']} rev "
                     f"{p['drawing']['revision']}, establishing datum faces A, B, C as dimensioned.")
        tooling.append(next((_tool_label(t) for t in ctx.db.tools("face_mill")), "face mill"))
    else:
        lines.append(f"Setup: clamp part flat in {workholding}, datum A down, datum B against the fixed "
                     f"jaw; indicate datum B square; set DRO zero at datum B/C corner per DWG "
                     f"{p['drawing']['number']} rev {p['drawing']['revision']}." if m["class"] == "knee_mill" else
                     "Setup: locate and secure per N/C setup sheet; verify program id and work offset.")
    if distortion_note:
        lines[0] = (f"Setup: clamp formed part with the formed flange against the fixed jaw on parallels in "
                    f"{workholding}; locate from datum A (flat face) and datum B per DWG {p['drawing']['number']} rev "
                    f"{p['drawing']['revision']}; set DRO zero on datum B/C." if m["class"] == "knee_mill" else lines[0])
        lines.append(distortion_note)
    if m["class"] == "cnc_mill":
        lines.append(f"Run program {p['part_number']}-{p['revision']}-OP (EZ CAM post, review-required until proved "
                     f"out); single-block the first part.")
    order = {"drill": 0, "mill_pocket": 0, "mill_slot": 0, "ream": 1, "bore": 1, "countersink": 2, "counterbore": 2,
             "tap": 3}
    prog = cyc = 0.0
    for s in sorted(steps, key=lambda s: order.get(s["action"], 9)):
        f, n, ref = s["_feature"], s["_qty"], s["_ref"]
        t = s.get("tool")
        if t:
            tooling.append(_tool_label(t))
        feats.append(f["id"])
        a = s["action"]
        cp = ctx.db.cutting({"ream": "reamer", "mill_pocket": "drill", "mill_slot": "drill"}.get(a, a), ctx.family, m["class"])
        speed = ""
        if t and cp and a != "tap" and t.get("size_in"):
            speed = f" at {rpm(cp['surface_ft_min'], t['size_in'], m['limits'].get('max_rpm')):.0f} rpm"
        if a == "drill":
            if s.get("for_tap"):
                lines.append(f"Spot and drill ({n}) Ø{fmt(t['size_in']) if t else fmt(s['dia'])} tap drill "
                             f"holes using {_tool_label(t)}{speed}, {ref}.")
            else:
                lim = s.get("lim")
                lines.append(f"Spot and drill ({n}) Ø{fmt(t['size_in'])}" + (f" holes to Ø{fmt_lim(lim)}" if lim else
                             " pilot holes") + f" using {_tool_label(t)}{speed}, {ref}.")
        elif a == "ream":
            g = hole_gage(ctx, s["lim"])
            lines.append(f"Ream ({n}) holes from Ø{fmt(s['pilot'])} pilot to Ø{fmt_lim(s['lim'])} using "
                         f"{_tool_label(t)}{speed}, {ref}. Check first hole with {g} "
                         f"(accept {fmt(s['lim']['lower'])} to {fmt(s['lim']['upper'])}).")
            gages.append(g)
        elif a == "bore":
            lines.append(f"Bore ({n}) holes to Ø{fmt_lim(s['lim'])}, {ref}; check with {gage_for(ctx, 'bore_gage')}.")
            gages.append(gage_for(ctx, "bore_gage"))
        elif a == "tap":
            th = f["thread"]
            depth = "through" if f.get("through", True) else f"{fmt(f['depth_in'])} min full thread"
            lines.append(f"Using {_tool_label(t)}, tap ({n}) holes {th['designation']} {th.get('class', '2B')} "
                         f"{depth}, {ref}. Gage first hole and 1 in 10 with "
                         f"{gage_for(ctx, 'thread_plug', designation=th['designation']) or 'THREAD GAGE NOT IN INVENTORY'}.")
            gages.append(gage_for(ctx, "thread_plug", designation=th["designation"]))
        elif a == "countersink":
            lines.append(f"Countersink ({n}) holes to Ø{fmt_lim(s['lim'])} x {s['angle']}° using {_tool_label(t)}"
                         f"{speed}, {ref}. Check with {gage_for(ctx, 'countersink_gage')}.")
            gages.append(gage_for(ctx, "countersink_gage"))
        elif a == "counterbore":
            lines.append(f"Counterbore ({n}) holes Ø{fmt_lim(s['lim'])} x {fmt_lim(s['depth'])} deep using "
                         f"{_tool_label(t)}{speed}, {ref}.")
            gages.append(gage_for(ctx, "caliper"))
        elif a.startswith("mill_"):
            dm = s["dims"]
            lines.append(f"Mill ({n}) {a[5:]} {fmt_lim(dm['length'])} x {fmt_lim(dm['width'])} x "
                         f"{fmt_lim(dm['depth'])} deep using {_tool_label(t)}, {ref}; rough then finish.")
            gages.append(gage_for(ctx, "caliper"))
        pm, cm = _step_minutes(ctx, s, m)
        prog += pm
        cyc += cm
    bulk = 0.0
    for f in {id(s["_feature"]): s["_feature"] for s in steps if s["action"].startswith("mill_")}.values():
        dd = {"type": f["type"], "qty": _instances(f),
              "dims": {k: limits(f[k], ctx.part["drawing"].get("general_tolerance")) for k in ("length", "width", "depth")}}
        bulk += _bulk_removal(ctx, dd, m)
    sq = _square_block(ctx, m) if block else 0.0
    prog += bulk + sq
    tools_n = len(set(tooling))
    cyc += bulk + sq + m["capability"].get("load_sec", 0) / 60 + \
        (tools_n * m["capability"].get("tool_change_sec", 0) / 60)
    er = (p.get("edge_break") or {}).get("text")
    lines.append(f"Deburr sharp edges of machined features ({er})." if er else
                 "Deburr sharp edges of machined features (if required by the drawing).")
    lines.append("Edge preparation is required for next step." if not block else
                 "Edge preparation is required before final inspection.")
    setup = m["setup_min"]
    add(m["work_center"], m, ("CNC MACHINE" if m["class"] == "cnc_mill" else "KNEE MILL") +
        (" " + title_suffix if title_suffix else ""), lines, setup_min=setup,
        prog_min=prog, cycle_min=cyc, tooling=list(dict.fromkeys(tooling)), gages=list(dict.fromkeys(g for g in gages if g)),
        inspection={"method": "first piece then 1 in 10", "characteristics": feats},
        depends="laser/saw blank accepted", prepares="next operation", records=["qty accepted", "qty rejected"],
        features=list(dict.fromkeys(feats)),
        basis=(f"{mill_why.get('why', '')}; " if mill_why else "") + f"programmed {prog:.2f} min, cycle {cyc:.2f} min"
              + (f"; one-time programming {m['capability'].get('programming_min', 0)} min" if m["class"] == "cnc_mill" else ""))


# ---------------------------------------------------------------- economics
def economics(ctx: Ctx, plan: dict) -> dict:
    q = ctx.part["quantity"]
    lines, tooling = [], 0.0
    for o in plan["operations"]:
        m = next((x for x in ctx.db.machines() if x["id"] == o["machine"]), None)
        rate = m["rate_hr"] if m else 0
        lines.append({"seq": o["seq"], "work_center": o["work_center"], "setup_cost": round(o["setup_min"] * rate / 60, 2),
                      "run_cost_lot": round(o["cycle_min_each"] * q * rate / 60, 2), "rate_hr": rate})
    for d in plan["decisions"]:
        for s in d["steps"]:
            t = s.get("tool")
            if t and t["attrs"].get("life_features_steel"):
                tooling += d["qty"] * q / t["attrs"]["life_features_steel"] * t["attrs"]["cost_usd"]
    st = plan["stock"]
    material = st.get("full_sheet_cost") or st.get("cost_lot") or 0.0
    prog = sum(m["capability"].get("programming_min", 0) * m["rate_hr"] / 60 for m in ctx.db.machines("cnc_mill")
               if any(o["machine"] == m["id"] for o in plan["operations"]))
    total = sum(x["setup_cost"] + x["run_cost_lot"] for x in lines) + tooling + material + prog
    return {"lines": lines, "tooling_consumption_lot": round(tooling, 2), "material_lot": round(material, 2),
            "programming_nre": round(prog, 2), "manufacturing_cost_lot": round(total, 2),
            "manufacturing_cost_each": round(total / q, 4), "quantity": q,
            "excludes": ["overhead", "margin", "outside processing", "scrap allowance"],
            "note": "Manufacturing cost only; EZstimate/AXIOM apply overhead, outside services, scrap and margin."}


# ---------------------------------------------------------------- routing quality gate
GENERIC = ("laser cut", "drill and tap", "drill & tap", "machine per print", "deburr", "inspect", "machine",
           "countersink", "tap")


def routing_findings(plan: dict) -> list[dict]:
    """Routing & Planning Doctrine C3: reject generic operation lists."""
    out = []
    for o in plan["operations"]:
        text = " ".join(o.get("instructions") or [])
        tag = f"op {o['seq']} {o['title']}"
        if not o.get("instructions") or all(i.strip().lower().rstrip(".") in GENERIC for i in o["instructions"]):
            out.append({"severity": "reject", "op": o["seq"], "finding": f"{tag}: generic description only"})
        if not o.get("machine"):
            out.append({"severity": "reject", "op": o["seq"], "finding": f"{tag}: no specific equipment"})
        if o["work_center"] in ("KNEE_MILL", "CNC_MILL") and ("Ø" not in text and "x" not in text):
            out.append({"severity": "reject", "op": o["seq"], "finding": f"{tag}: machining without sizes/limits"})
        if o["work_center"] in ("KNEE_MILL", "CNC_MILL", "LASER", "BRAKE") and "DWG" not in text:
            out.append({"severity": "reject", "op": o["seq"], "finding": f"{tag}: no drawing reference"})
        if "NOT IN INVENTORY" in text:
            out.append({"severity": "reject", "op": o["seq"], "finding": f"{tag}: tool or gage not in inventory"})
        if o["work_center"] != "INSPECT" and not (o.get("inspection") or {}).get("characteristics"):
            out.append({"severity": "warn", "op": o["seq"], "finding": f"{tag}: no in-process inspection"})
        if o["setup_min"] is None or o["cycle_min_each"] is None:
            out.append({"severity": "reject", "op": o["seq"], "finding": f"{tag}: setup or run time missing"})
    return out
