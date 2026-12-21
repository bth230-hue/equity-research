"""Runs the scenario math checks (tests/scenario_test.js) under Node."""
import shutil
import sys
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import analysis  # noqa: E402
import facts  # noqa: E402


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class ScenarioMath(unittest.TestCase):
    def test_scenario_math(self):
        run = subprocess.run(["node", str(HERE / "scenario_test.js")], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)



class ScenarioData(unittest.TestCase):
    def test_tax_rate_kept_only_when_meaningful(self):
        self.assertAlmostEqual(facts.tax_rate(25, 100)["v"], 0.25)
        self.assertIsNone(facts.tax_rate(5, -10)["v"])
        self.assertIsNone(facts.tax_rate(80, 100)["v"])
        self.assertIsNone(facts.tax_rate(None, 100)["v"])

    def test_peer_medians_for_each_starting_point(self):
        row = lambda **m: {"end": "2025-12-31", "metrics": {k: {"v": v} for k, v in m.items()}}
        by = {"A": {"annual": [row(revenue=10, ebitda=2)], "ttm": [row(revenue=12)]},
              "B": {"annual": [row(revenue=30)], "ttm": []},
              "C": {"annual": [row(revenue=20, ebitda=4)], "ttm": [row(revenue=22)]}}
        med = analysis.scenario_medians(["A", "B", "C"], by)
        self.assertEqual(med["annual"]["revenue"], {"median": 20, "n": 3})
        self.assertEqual(med["annual"]["ebitda"], {"median": 3.0, "n": 2})
        self.assertEqual(med["ttm"]["revenue"], {"median": 17.0, "n": 2})
        self.assertNotIn("fcf", med["annual"])


if __name__ == "__main__":
    unittest.main()
