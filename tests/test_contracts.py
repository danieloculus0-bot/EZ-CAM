import sys
"""PDF-to-production contract tests. All data is synthetic."""
import ast
import copy
import hashlib
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from ezcam import agent
from ezcam.contracts import (
    CAPABILITY_SLOTS, MATURITY_LEVELS, build_facing_process_plan, compare_feedback,
    manual_operation, seal, setup_sheet, validate_process_plan, validation_errors,
)
from ezcam.core import Setup, Tool, plan_facing

SHA = hashlib.sha256(b"synthetic drawing").hexdigest()
DRAWING = {"record_id": "VAULT-DEMO-1", "file_version_id": "v1", "release_package_number": "RP-DEMO-1", "sha256": SHA}


def facing_plan(**kwargs):
    plan = plan_facing(Setup(120, 80, 1.0), Tool(), kwargs.pop("source_sha256", None))
    return build_facing_process_plan(plan, part_number="DEMO-100", revision="A", **kwargs)


def feedback(doc, **record):
    """Shape of Axiom's export_machine_feedback record (synthetic values)."""
    row = {"operation_id": "OP10", "setup_min": 20.0, "machine_running_min_each": 6.0, "cutting_min_each": None,
           "labor_min": 70.0, "labor_split_across_machines": False, "downtime_min_by_reason": {},
           "quantities": {"good": 4, "scrap": 0, "rework": 0}, "incomplete": []}
    row.update(record)
    return {"schema": "axiom.machine_performance_feedback.v1", "source_system": "Axiom",
            "plan_id": doc["plan_id"], "plan_content_sha256": doc["content_sha256"], "records": [row]}


class ProcessPlanContract(unittest.TestCase):
    def test_facing_plan_is_sealed_review_only_and_valid(self):
        doc = facing_plan(drawing=DRAWING)
        self.assertEqual(validation_errors(doc), [])
        self.assertEqual(doc["status"], "review_required")
        self.assertIs(doc["production_release"], False)
        self.assertEqual(doc["plan_id"], "ezcam-plan-" + doc["content_sha256"][:16])
        op = doc["operations"][0]
        self.assertEqual(op["time"]["method"], "programmed_feed_only")
        self.assertGreater(op["time"]["process_min"], 0)
        self.assertEqual(op["time"]["known_cycle_min"], op["time"]["process_min"])
        self.assertIn("tool change", op["time"]["excluded"])
        self.assertTrue(op["verification"]["passed"])

    def test_identical_inputs_give_identical_hashes(self):
        self.assertEqual(facing_plan()["content_sha256"], facing_plan()["content_sha256"])

    def test_every_capability_slot_is_declared_honestly(self):
        doc = facing_plan()
        self.assertEqual(len(CAPABILITY_SLOTS), 9)
        self.assertEqual(set(doc["capabilities"]), set(CAPABILITY_SLOTS))
        for slot in doc["capabilities"].values():
            self.assertIn(slot["maturity"], MATURITY_LEVELS)
            # No slot may claim production-grade maturity until it is proven.
            self.assertNotIn(slot["maturity"], ("verified", "calibrated"))
        self.assertEqual(doc["capabilities"]["post_processing"]["maturity"], "not_available")

    def test_tampering_is_detected(self):
        doc = facing_plan()
        doc["operations"][0]["time"]["process_min"] = 0.01
        self.assertIn("content_sha256 does not match plan content", validation_errors(doc))

    def test_release_and_released_programs_are_refused_even_when_resealed(self):
        doc = facing_plan()
        released = copy.deepcopy(doc)
        released["production_release"] = True
        self.assertTrue(any("review_required" in e for e in validation_errors(seal(released))))
        program = copy.deepcopy(doc)
        program["operations"][0]["nc_program"] = {"post_id": "x", "controller": "x", "sha256": SHA, "release": "released"}
        self.assertTrue(any("review_only" in e for e in validation_errors(seal(program))))

    def test_unknown_is_null_never_fabricated(self):
        doc = facing_plan()
        self.assertIsNone(doc["sources"]["drawing"])
        self.assertIsNone(doc["sources"]["geometry"]["sha256"])
        self.assertTrue(any("drawing" in w for w in doc["warnings"]))
        claimed = copy.deepcopy(doc)
        claimed["sources"]["geometry"]["origin"] = "step_file"
        self.assertIn("non-synthetic geometry requires a checksum", validation_errors(seal(claimed)))

    def test_step_source_checksum_flows_through(self):
        doc = facing_plan(source_sha256=SHA, top_faces=[7])
        self.assertEqual(doc["sources"]["geometry"], {"origin": "step_file", "format": "STEP", "sha256": SHA})
        self.assertEqual(doc["features"][0]["source_ref"], "step-face:7")

    def test_inconsistent_time_and_bad_numbers_rejected(self):
        doc = facing_plan()
        doc["operations"][0]["time"]["known_cycle_min"] = 999.0
        self.assertTrue(any("sum of known" in e for e in validation_errors(seal(doc))))
        doc = facing_plan()
        doc["operations"][0]["cutting"]["feed_mm_min"] = -1
        self.assertTrue(any("finite and nonnegative" in e for e in validation_errors(seal(doc))))

    def test_manual_brake_operation_travels_with_milling(self):
        brake = manual_operation("OP20", 20, "S1", "press_brake", "BRAKE", cycle_min=1.5,
                                 setup_min=15.0, metrics={"bends": 2})
        doc = facing_plan(extra_operations=[brake])
        self.assertEqual([op["operation_id"] for op in doc["operations"]], ["OP10", "OP20"])
        self.assertEqual(doc["operations"][1]["time"]["known_cycle_min"], 16.5)
        unknown = manual_operation("OP30", 30, "S1", "laser_cut", "LASER", cycle_min=None)
        self.assertIsNone(unknown["time"]["known_cycle_min"])
        self.assertEqual(validation_errors(facing_plan(extra_operations=[unknown])), [])

    def test_references_must_resolve(self):
        bad = manual_operation("OP20", 20, "S9", "press_brake", "BRAKE", cycle_min=1.0, feature_refs=["F99"])
        with self.assertRaises(ValueError) as ctx:
            facing_plan(extra_operations=[bad])
        self.assertIn("unknown setup", str(ctx.exception))
        self.assertIn("unknown feature reference", str(ctx.exception))

    def test_setup_sheet_is_derived_and_not_released(self):
        doc = facing_plan(drawing=DRAWING)
        sheet = setup_sheet(doc)
        self.assertEqual(sheet["plan_content_sha256"], doc["content_sha256"])
        self.assertIs(sheet["production_release"], False)
        self.assertIn("NOT RELEASED FOR PRODUCTION", sheet["text"])
        self.assertIn("OP10 face", sheet["text"])


class FeedbackContract(unittest.TestCase):
    def test_partial_estimate_is_never_passed_off_as_like_for_like(self):
        doc = facing_plan()
        estimate = doc["operations"][0]["time"]["process_min"]
        row = compare_feedback(doc, feedback(doc))["operations"][0]
        self.assertEqual(row["cycle_time"]["estimate_min"], estimate)
        self.assertAlmostEqual(row["cycle_time"]["actual_to_estimate_ratio"], round(6.0 / estimate, 6))
        self.assertFalse(row["cycle_time"]["like_for_like"])
        self.assertIn("tool change", row["cycle_time"]["basis"])
        self.assertIsNone(row["process_time"]["actual_min"])  # no cutting signal, no comparison
        self.assertIsNone(row["setup_time"]["estimate_min"])  # facing plan does not estimate setup
        self.assertTrue(row["usable_for_calibration"])
        self.assertEqual(doc, facing_plan())  # the plan is not mutated

    def test_measured_cutting_time_is_compared_like_for_like(self):
        doc = facing_plan()
        row = compare_feedback(doc, feedback(doc, cutting_min_each=5.0))["operations"][0]
        self.assertTrue(row["process_time"]["like_for_like"])
        self.assertEqual(row["process_time"]["actual_min"], 5.0)

    def test_manual_full_cycle_estimate_compares_directly(self):
        brake = manual_operation("OP20", 20, "S1", "press_brake", "BRAKE", cycle_min=1.5, setup_min=15.0)
        doc = facing_plan(extra_operations=[brake])
        row = compare_feedback(doc, feedback(doc, operation_id="OP20", setup_min=18.0,
                                             machine_running_min_each=1.8))["operations"][0]
        self.assertTrue(row["cycle_time"]["like_for_like"])
        self.assertEqual(row["cycle_time"]["estimate_min"], 1.5)
        self.assertEqual(row["setup_time"]["actual_to_estimate_ratio"], 1.2)

    def test_incomplete_measurements_are_not_calibration_evidence(self):
        doc = facing_plan()
        row = compare_feedback(doc, feedback(doc, incomplete=["run started with no recorded end"]))["operations"][0]
        self.assertFalse(row["usable_for_calibration"])

    def test_feedback_for_another_plan_revision_is_refused(self):
        doc = facing_plan()
        stale = feedback(doc)
        stale["plan_content_sha256"] = SHA
        for bad in (stale, feedback(doc, operation_id="OP99"), feedback(doc, setup_min=-1),
                    feedback(doc, quantities={"good": 1.5})):
            with self.assertRaises(ValueError):
                compare_feedback(doc, bad)


class CapabilityManifest(unittest.TestCase):
    def test_manifest_matches_dispatcher(self):
        source = Path(agent.__file__).read_text(encoding="utf-8")
        dispatched = {node.comparators[0].value for node in ast.walk(ast.parse(source))
                      if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)
                      and node.left.id == "operation" and isinstance(node.comparators[0], ast.Constant)}
        declared = {op["id"] for op in agent.manifest()["operations"]}
        self.assertEqual(declared, dispatched)
        self.assertEqual(agent.manifest()["contract"], "axiom-capability/1")
        self.assertTrue(all(op["effect"] == "read" for op in agent.manifest()["operations"]))

    def test_operations_return_declared_receipts_and_refuse_unknown_input(self):  # noqa: C901
        doc = agent.execute({"version": 1, "operation": "plan_facing",
                             "part": {"part_number": "DEMO-100", "revision": "A"},
                             "setup": {"width_mm": 50, "height_mm": 40, "facing_allowance_mm": 0.5}})["plan"]
        requests = {
            "capability_status": {},
            "plan_facing": {"part": {"part_number": "DEMO-100", "revision": "A"},
                            "setup": {"width_mm": 50, "height_mm": 40, "facing_allowance_mm": 0.5}},
            "plan_holes": {"part": {"part_number": "DEMO-100", "revision": "A"},
                           "stock": {"width_mm": 100, "height_mm": 75, "thickness_mm": 6},
                           "holes": [{"x_mm": -30, "y_mm": -20}, {"x_mm": 30, "y_mm": 20}],
                           "drill": {"diameter_mm": 5, "point_angle_deg": 118, "surface_m_min": 60,
                                     "feed_mm_rev": 0.1, "breakthrough_mm": 1, "clearance_mm": 5}},
            "plan_manufacturing": {"part": _synthetic_part(), "capability_db": _tmp_db()},
            "validate_plan": {"plan": doc},
            "setup_sheet": {"plan": doc},
            "compare_feedback": {"plan": doc, "feedback": feedback(doc)},
        }
        for op in agent.manifest()["operations"]:
            receipt = agent.execute({"version": 1, "operation": op["id"], **requests[op["id"]]})
            self.assertTrue(set(op["receipt"]) <= set(receipt), op["id"])
            with self.assertRaises(ValueError):
                agent.execute({"version": 1, "operation": op["id"], **requests[op["id"]], "unexpected": 1})
        with self.assertRaises(ValueError):
            agent.execute({"version": 1, "operation": "post_nc_program"})

    def test_cli_round_trip(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(agent.main(["--capabilities"]), 0)
        self.assertEqual(json.loads(out.getvalue())["program"]["id"], "ez-cam")


if __name__ == "__main__":
    unittest.main()


def _synthetic_part():
    sys.path.insert(0, str(Path(__file__).parent))
    import judgment_scenarios
    return judgment_scenarios.knee_tap()


def _tmp_db():
    import tempfile
    return str(Path(tempfile.mkdtemp()) / "capability.db")
