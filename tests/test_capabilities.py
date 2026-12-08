import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path
from ezcam.capabilities import manifest
from ezcam import facing_challenge_cli as engine


class CapabilityTests(unittest.TestCase):
    def test_discovery_matches_dispatcher_and_receipts(self):
        m = manifest()
        self.assertEqual(m["contract"], "axiom-capability/1")
        tree = ast.parse(Path(engine.__file__).read_text(encoding="utf-8"))
        dispatched = {n.comparators[0].value for n in ast.walk(tree)
                      if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name)
                      and n.left.id == "action" and isinstance(n.comparators[0], ast.Constant)}
        self.assertEqual(dispatched, {op["id"] for op in m["operations"]})
        from test_facing_decision_challenge import specimen
        c = specimen()
        for op in m["operations"]:
            request = {"action": op["id"], "challenge": c}
            if op["id"] == "evaluate":
                request["proposal"] = {"option_id": "wide"}
            result = engine.handle_request(request)
            self.assertTrue(set(op["receipt"]) <= result.keys())
            self.assertEqual(op["effect"], "read")
            self.assertEqual(op["status"], "experimental")
        with self.assertRaises(ValueError):
            engine.handle_request({"action":"unknown","challenge":c})
        self.assertEqual(json.loads(subprocess.check_output([sys.executable, "-m", "ezcam.capabilities"], text=True)), m)
        m["operations"].clear()
        self.assertEqual(len(manifest()["operations"]), 2)
