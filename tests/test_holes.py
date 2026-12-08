"""Synthetic drilling and rigid-tapping plans checked against independent hand arithmetic."""
import math
import unittest

from ezcam import agent
from ezcam.contracts import validation_errors
from ezcam.holes import nearest_neighbor, percent_thread, plan_holes

# Synthetic 4 x 3 x 0.25 in plate with a 3 x 2 in pattern of 1/4-20 UNC-2B tapped holes (fictional part)
STOCK = {"width_mm": 101.6, "height_mm": 76.2, "thickness_mm": 6.35}
HOLES = [{"x_mm": sx * 38.1, "y_mm": sy * 25.4} for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1))]
DRILL = {"diameter_mm": 5.1054, "point_angle_deg": 118, "surface_m_min": 80, "feed_mm_rev": 0.12,
         "breakthrough_mm": 1.0, "clearance_mm": 5.0}
TAP = {"designation": "1/4-20 UNC-2B", "major_diameter_mm": 6.35, "pitch_mm": 1.27, "surface_m_min": 12,
       "lead_mm": 3.81}


def plan(**kw):
    args = dict(part_number="SYN-PLATE-001", revision="A", stock=STOCK, holes=HOLES, drill=DRILL, tap=TAP)
    args.update(kw)
    return plan_holes(**args)


class Arithmetic(unittest.TestCase):
    def test_drill_and_tap_numbers_match_hand_calculation(self):
        out = plan()
        drill, tap = out["plan"]["operations"]
        rpm = 1000 * 80 / (math.pi * 5.1054)
        tip = (5.1054 / 2) / math.tan(math.radians(59))
        depth = 6.35 + tip + 1.0
        self.assertAlmostEqual(drill["cutting"]["spindle_rpm"], round(rpm, 3))
        self.assertAlmostEqual(drill["metrics"]["programmed_depth_mm"], round(depth, 6))
        self.assertEqual(drill["metrics"]["cycle"], "G81")          # 8.88 mm < 3 x 5.1 mm
        self.assertAlmostEqual(drill["time"]["process_min"], round(4 * depth / (rpm * 0.12), 6))
        t_rpm = 1000 * 12 / (math.pi * 6.35)
        self.assertAlmostEqual(tap["cutting"]["feed_mm_min"], round(t_rpm * 1.27, 6))   # rigid tap: RPM x pitch
        self.assertAlmostEqual(tap["metrics"]["programmed_depth_mm"], 6.35 + 3.81)
        self.assertAlmostEqual(tap["metrics"]["thread_engagement_percent"], 100 * 0.049 / (1.299 * 0.05), places=1)  # #7 drill
        self.assertTrue(drill["verification"]["passed"] and tap["verification"]["passed"])

    def test_percent_thread_is_unit_free(self):
        self.assertAlmostEqual(percent_thread(0.25, 0.201, 0.05), percent_thread(6.35, 5.1054, 1.27), places=6)

    def test_deep_hole_switches_to_peck_drilling(self):
        drill = plan(stock={**STOCK, "thickness_mm": 25.0}, tap=None)["plan"]["operations"][0]
        self.assertEqual(drill["metrics"]["cycle"], "G83")
        self.assertAlmostEqual(drill["cutting"]["peck_mm"], 5.1054)
        self.assertIn("G83", plan(stock={**STOCK, "thickness_mm": 25.0}, tap=None)["listings"]["OP10"])

    def test_nearest_neighbor_order(self):
        self.assertEqual(nearest_neighbor([(10, 0), (1, 0), (5, 0)]), [1, 2, 0])


class HonestPlans(unittest.TestCase):
    def test_plan_is_valid_review_required_and_listing_is_never_executable(self):
        out = plan()
        self.assertEqual(validation_errors(out["plan"]), [])
        self.assertEqual(out["plan"]["status"], "review_required")
        text = out["listings"]["OP20"]
        self.assertIn("NEVER RUN THIS FILE ON A CNC MACHINE", text)
        self.assertIn("G84", text)
        self.assertNotRegex(text, r"\bM0?3\b|\bM0?4\b")                # no spindle start
        self.assertEqual(text.count("G84"), 1)                          # one modal cycle, then positions
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("X")), 4)

    def test_problems_are_findings_not_silent(self):
        crowded = plan(holes=HOLES + [{"x_mm": -36.0, "y_mm": -24.0}])
        drill = crowded["plan"]["operations"][0]
        self.assertFalse(drill["verification"]["passed"])
        self.assertTrue(any("overlap" in f for f in drill["verification"]["findings"]))
        edge = plan(holes=[{"x_mm": 48.0, "y_mm": 0.0}], tap=None)["plan"]["operations"][0]
        self.assertTrue(any("from an edge" in f for f in edge["verification"]["findings"]))
        loose = plan(drill={**DRILL, "diameter_mm": 5.6})["plan"]["operations"][1]
        self.assertFalse(loose["verification"]["passed"])
        self.assertTrue(any("engagement" in f for f in loose["verification"]["findings"]))

    def test_thread_is_never_assumed(self):
        for bad in ({**TAP, "designation": ""}, {k: v for k, v in TAP.items() if k != "pitch_mm"}):
            with self.assertRaises(ValueError):
                plan(tap=bad)
        with self.assertRaises(ValueError):
            plan(drill={**DRILL, "diameter_mm": 6.5})               # drill bigger than the thread

    def test_agent_round_trip_and_strict_input(self):
        req = {"version": 1, "operation": "plan_holes", "part": {"part_number": "SYN-PLATE-001", "revision": "A"},
               "stock": STOCK, "holes": HOLES, "drill": DRILL, "tap": TAP}
        out = agent.execute(req)
        self.assertEqual([op["process"] for op in out["plan"]["operations"]], ["drill", "tap"])
        with self.assertRaises(ValueError):
            agent.execute({**req, "drill": {**DRILL, "rpm": 3000}})   # unknown field refused


if __name__ == "__main__":
    unittest.main()
