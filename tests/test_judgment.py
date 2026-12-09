"""Manufacturing judgment acceptance tests (synthetic parts; Routing & Planning Doctrine)."""
import math
import sys
from pathlib import Path

import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parent))
import judgment_scenarios as S  # noqa: E402
from ezcam.capability import CapabilityDB  # noqa: E402
from ezcam.judgment import limits, plan_part, routing_findings  # noqa: E402


def dec(plan, fid):
    return next(d for d in plan["decisions"] if d["feature"] == fid)


def wcs(plan):
    return [o["work_center"] for o in plan["operations"]]


def text(plan, wc):
    return " ".join(" ".join(o["instructions"]) for o in plan["operations"] if o["work_center"] == wc)


class Judgment(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.db = CapabilityDB(self.tmp_path / "cap.db")

    def tearDown(self):
        self._tmp.cleanup()





    # ---------- tolerance model
    def test_limits_preserve_form_and_widths(self):
        db, tmp_path = self.db, self.tmp_path
        assert limits({"nominal": 0.5, "plus": 0.002, "minus": 0}) == {
            "nominal": 0.5, "lower": 0.5, "upper": 0.502, "form": "unilateral_plus", "total_width": 0.002, "per_side": 0.002}
        b = limits({"nominal": 0.25, "plus": 0.005, "minus": 0.005})
        assert b["form"] == "bilateral_equal" and b["total_width"] == 0.01 and b["per_side"] == 0.005
        u = limits({"nominal": 0.25, "plus": 0.003, "minus": 0.001})
        assert u["form"] == "bilateral_unequal" and u["lower"] == 0.249 and u["upper"] == 0.253
        lim = limits({"lower": 0.5001, "upper": 0.5008})
        assert lim["form"] == "limit" and math.isclose(lim["total_width"], 0.0007)
        g = limits({"nominal": 0.312}, {"x.xxx": 0.005})
        assert g["form"] == "general_tolerance" and g["lower"] == 0.307
        try:
            limits({"lower": 0.3, "upper": 0.2})
            raise AssertionError("expected ValueError")
        except ValueError:
            pass


    def test_loose_threshold_and_basis_are_configurable(self):
        db, tmp_path = self.db, self.tmp_path
        part = S.loose_clearance()  # H2 is +.015/-.005: total .020 (laser band), per side .015 (red flag)
        assert dec(plan_part(part, db), "H2")["band"] == "laser"
        per_side = plan_part(part, db, {"loose_hole_tolerance_basis": "per_side"})
        assert dec(per_side, "H2")["band"] == "red_flag" and per_side["status"] == "red_flag_review"
        assert dec(per_side, "H2")["limits"]["lower"] == 0.526 and dec(per_side, "H2")["limits"]["upper"] == 0.546

    # ---------- 1. 3/16 flat plate: laser from 3/16 stock, never machined down
    def test_flat_316_plate_is_laser_cut_from_316_stock(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.flat_316(), db)
        assert p["stock"]["chosen"]["thickness_in"] == 0.1875
        assert any("never select thicker stock" in a["rejected"] for a in p["stock"]["alternatives"])
        assert wcs(p) == ["LASER", "DEBURR", "INSPECT"]
        assert p["mill"] is None and p["status"] == "review_required"


    # ---------- 2. loose clearance holes -> laser
    def test_loose_clearance_holes_are_lasered(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.loose_clearance(), db)
        assert dec(p, "H1")["method"] == "laser"
        assert "KNEE_MILL" not in wcs(p) and "CNC_MILL" not in wcs(p)
        assert "Laser (6) Ø.271/.291 holes as shown on DWG SYN-CLR-01 rev A sheet 1, view A." in text(p, "LASER")


    # ---------- 3. thick plate precision holes -> secondary machining evaluated
    def test_thick_plate_precision_holes_get_secondary_machining(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.thick_precision(), db)
        d = dec(p, "P1")
        assert d["method"] == "drill + ream"
        rejected = {a["method"]: a["rejected"] for a in d["alternatives"]}
        assert "laser to size" in rejected and "laser undersize then ream" in rejected  # both evaluated, both explained
        assert "below the laser minimum" in rejected["laser undersize then ream"]
        assert "Ream (2) holes from Ø.4844 pilot to Ø.5001/.5008" in text(p, "KNEE_MILL")
        assert "G-BORE" in text(p, "KNEE_MILL")  # above the pin-gage range


    # ---------- 4. laser undersize then finish
    def test_laser_undersize_then_ream_avoids_drilling_from_solid(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.laser_undersize_ream(), db)
        d = dec(p, "P1")
        assert d["method"] == "laser undersize + ream"
        assert "Laser (4) Ø.480 pilot holes (undersize for reaming to Ø.500/.501" in text(p, "LASER")
        assert "Ream (4) holes from Ø.480 pilot to Ø.500/.501" in text(p, "KNEE_MILL")
        assert "Spot and drill" not in text(p, "KNEE_MILL")
        assert "sheet 1, view B, zone C3" in text(p, "KNEE_MILL")


    def test_plus_minus_004_is_machining_band_even_when_laser_could_hold_it(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.thin_tight_laser_ok(), db)  # ±.004 -> .008 total
        assert dec(p, "H1")["band"] == "machine" and dec(p, "H1")["method"] != "laser"
        assert any("machining band" in a["rejected"] for a in dec(p, "H1")["alternatives"])
        assert "KNEE_MILL" in wcs(p)

    def test_tolerance_band_boundaries(self):
        db, tmp_path = self.db, self.tmp_path
        cases = [({"lower": 0.300, "upper": 0.320}, "laser"),       # exactly .020
                 ({"lower": 0.300, "upper": 0.3199}, "red_flag"),   # .0199
                 ({"lower": 0.300, "upper": 0.3101}, "red_flag"),   # .0101
                 ({"lower": 0.300, "upper": 0.310}, "machine"),     # exactly .010
                 ({"nominal": 0.3125, "plus": 0.005, "minus": 0.005}, "machine"),  # ±.005
                 ({"nominal": 0.3125, "plus": 0.002, "minus": 0.002}, "machine")]  # ±.002
        for spec, expected in cases:
            part = S.thin_tight_laser_ok()
            part["features"][0]["diameter"] = spec
            d = dec(plan_part(part, db), "H1")
            assert d["band"] == expected, (spec, d["band"])
            if expected == "machine":
                assert d["method"] != "laser", spec
        # thresholds stay configurable
        part = S.thin_tight_laser_ok()
        part["features"][0]["diameter"] = {"lower": 0.300, "upper": 0.315}
        assert dec(plan_part(part, db, {"loose_hole_tolerance_in": 0.015}), "H1")["band"] == "laser"

    def test_red_flag_band_evaluates_laser_against_machining(self):
        db, tmp_path = self.db, self.tmp_path
        thin = S.thin_tight_laser_ok()   # .125 aluminum, demonstrated laser .006
        thin["features"][0]["diameter"] = {"lower": 0.370, "upper": 0.385}   # .015 total
        p = plan_part(thin, db)
        d = dec(p, "H1")
        assert d["band"] == "red_flag" and d["method"] == "laser" and "red-flag band" in d["reason"]
        assert p["status"] == "red_flag_review" and p["red_flags"]
        thick = S.thick_precision()      # .5 plate: red flag over .250 goes to machining
        thick["features"][0]["diameter"] = {"lower": 0.500, "upper": 0.515}
        d = dec(plan_part(thick, db), "P1")
        assert d["band"] == "red_flag" and d["method"] != "laser"

    # ---------- 5. standalone tapping on the knee mill with laser pilots
    def test_standalone_tapping_goes_to_knee_mill(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.knee_tap(), db)
        assert wcs(p) == ["LASER", "KNEE_MILL", "DEBURR", "INSPECT"]
        assert dec(p, "T1")["method"] == "laser pilot + tap"
        k = text(p, "KNEE_MILL")
        assert "tap (4) holes 1/4-20 2B through, as shown on DWG SYN-TAP-01 rev A sheet 1, view A" in k
        assert "GPG-1/4-20" in k and "Edge preparation is required for next step." in k
        assert "knee mill $" in p["mill"]["why"] and "CNC $" in p["mill"]["why"]


    # ---------- 6. standalone countersinking on the knee mill
    def test_standalone_countersink_goes_to_knee_mill(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.knee_countersink(), db)
        assert "Laser (4) Ø.191/.211 holes" in text(p, "LASER")
        k = text(p, "KNEE_MILL")
        assert "Countersink (4) holes to Ø.385/.395 x 82°" in k and "CSK-82-0.500" in k and "G-CSK" in k
        assert "CNC_MILL" not in wcs(p)
        assert any(a["method"] == "countersink on CNC" for a in dec(p, "C1")["alternatives"])


    # ---------- 7. CNC justified -> tapping consolidated into the CNC setup
    def test_cnc_setup_consolidates_tapping(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.cnc_bore_with_taps(), db)
        assert wcs(p) == ["SAW", "CNC_MILL", "INSPECT"]
        assert "require the CNC" in p["mill"]["why"]
        c = text(p, "CNC_MILL")
        assert "Bore (1) holes to Ø1.000/1.0008" in c and "TP-10-32-BT" in c and ".375 min full thread" in c
        assert p["estimates"] and not p["holds"]


    # ---------- 8. simple machined block -> knee vs CNC decided on cost
    def test_simple_block_compares_knee_and_cnc_on_cost(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.simple_block(), db)
        costs = p["mill"]["costs"]
        assert p["mill"]["class"] == "knee_mill" and costs["knee_mill"]["cost"] < costs["cnc_mill"]["cost"]
        big = S.simple_block()
        big["quantity"] = 2000
        p2 = plan_part(big, db)
        assert p2["mill"]["costs"]["cnc_mill"]["cost"] < p2["mill"]["costs"]["knee_mill"]["cost"]
        assert p2["mill"]["class"] == "cnc_mill"  # quantity changes the economic answer, not a fixed preference


    # ---------- 9. formed bracket: precision holes finished after forming
    def test_formed_bracket_sequences_precision_after_forming(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.formed_bracket(), db)
        assert wcs(p) == ["LASER", "DEBURR", "BRAKE", "KNEE_MILL", "INSPECT"]
        k = next(o for o in p["operations"] if o["work_center"] == "KNEE_MILL")
        assert "after forming" in k["title"] and "Finish these features after forming" in " ".join(k["instructions"])
        assert "Edge preparation is required before forming" in text(p, "DEBURR")
        assert "Form bend BEND-1 to 90° (89°/91°)" in text(p, "BRAKE")


    # ---------- 10. mixed features: one knee setup, sensible order
    def test_mixed_features_one_secondary_setup_in_order(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.mixed(), db)
        knee = [o for o in p["operations"] if o["work_center"] == "KNEE_MILL"]
        assert len(knee) == 1
        lines = knee[0]["instructions"]
        idx = {k: next(i for i, l in enumerate(lines) if l.startswith(k)) for k in ("Spot and drill", "Ream", "Countersink", "Using")}
        assert idx["Spot and drill"] < idx["Ream"] < idx["Countersink"] < idx["Using"]  # drill, ream, csk, tap
        assert dec(p, "H1")["method"] == "laser" and dec(p, "P1")["method"] == "laser undersize + ream"


    # ---------- 11. unresolved drawing requirements block, nothing invented
    def test_unresolved_requirements_block_and_are_not_invented(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.unresolved(), db)
        assert p["status"] == "blocked"
        assert any("finish callout illegible" in h for h in p["holds"])
        assert any(h.startswith("H2: drawing does not locate") for h in p["holds"])
        assert "location reference not stated on drawing" in text(p, "LASER")
        assert dec(p, "H1")["limits"]["form"] == "general_tolerance"


    def test_missing_stock_thickness_holds_instead_of_machining_down(self):
        db, tmp_path = self.db, self.tmp_path
        part = S.thin_tight_laser_ok()
        part["material"]["family"] = "steel"  # no .125 steel stocked in the seed
        p = plan_part(part, db)
        assert p["status"] == "blocked" and any("not machined down from thicker stock" in h for h in p["holds"])


    # ---------- 12. machine availability: explicit status only
    def test_overdue_pm_never_removes_a_machine_explicit_status_does(self):
        db, tmp_path = self.db, self.tmp_path
        import sqlite3
        # The capability database has no PM field at all: lateness cannot remove a machine.
        con = sqlite3.connect(db.path)
        con.execute("UPDATE machines SET status='out_of_service' WHERE id='KM-1'")
        con.commit()
        con.close()
        p = plan_part(S.knee_tap(), db)
        assert next(o for o in p["operations"] if o["work_center"] == "KNEE_MILL")["machine"] == "KM-2"


    # ---------- quality gate, economics, data honesty, learning store
    def test_generic_routing_is_rejected(self):
        db, tmp_path = self.db, self.tmp_path
        generic = {"operations": [{"seq": 10, "title": "LASER CUT", "work_center": "LASER", "machine": "LZ-1",
                                   "instructions": ["Laser cut"], "setup_min": 15, "cycle_min_each": 1, "inspection": None},
                                  {"seq": 20, "title": "TAP", "work_center": "KNEE_MILL", "machine": None,
                                   "instructions": ["Drill and tap"], "setup_min": 15, "cycle_min_each": 1}]}
        f = [x["finding"] for x in routing_findings(generic) if x["severity"] == "reject"]
        assert any("generic description only" in x for x in f) and any("no specific equipment" in x for x in f)
        assert any("no drawing reference" in x for x in f)


    def test_every_generated_routing_passes_the_quality_gate(self):
        db, tmp_path = self.db, self.tmp_path
        for name in ["flat_316", "loose_clearance", "thick_precision", "laser_undersize_ream", "knee_tap",
                     "knee_countersink", "cnc_bore_with_taps", "simple_block", "formed_bracket", "mixed"]:
            p = plan_part(getattr(S, name)(), db)
            assert [f for f in p["findings"] if f["severity"] == "reject"] == [], name
            for o in p["operations"]:
                assert o["machine"] and o["instructions"] and o["setup_min"] is not None
                assert o["cycle_min_each"] >= o["programmed_min_each"]  # realistic cycle includes handling


    def test_economics_add_up_independently(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.knee_tap(), db)
        e = p["economics"]
        rates = {m["id"]: m["rate_hr"] for m in db.machines()}
        q = p["part"]["quantity"]
        ops = sum(o["setup_min"] * rates[o["machine"]] / 60 + o["cycle_min_each"] * q * rates[o["machine"]] / 60
                  for o in p["operations"])
        sheet = 48 * 96 * 0.1875 * 0.2836 * 0.62
        assert math.isclose(e["material_lot"], round(sheet, 2), abs_tol=0.01)
        assert math.isclose(e["manufacturing_cost_lot"], ops + e["tooling_consumption_lot"] + e["material_lot"], abs_tol=0.05)


    def test_plan_states_synthetic_data_source(self):
        db, tmp_path = self.db, self.tmp_path
        p = plan_part(S.knee_tap(), db)
        assert p["data_source"]["synthetic"] is True
        assert any("not manufacturer data" in s for s in p["data_source"]["unqualified_sources"])


    def test_capability_db_persists_and_records_outcomes(self):
        db, tmp_path = self.db, self.tmp_path
        a = CapabilityDB(tmp_path / "c.db")
        a.record_outcome(decision="tap:knee_mill", recorded_at="2026-12-09T10:00:00", machine_id="KM-1",
                         planned_min=2.1, actual_min=2.6, accepted=25, rejected=0, source="synthetic test")
        b = CapabilityDB(tmp_path / "c.db")  # reopen: seed not re-applied, outcome kept
        assert len(b.machines()) == 10 and b.outcomes("tap:knee_mill")[0]["actual_min"] == 2.6


if __name__ == "__main__":
    unittest.main()
