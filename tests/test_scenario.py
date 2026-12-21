"""Runs the scenario math checks (tests/scenario_test.js) under Node."""
import shutil
import sys
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import analysis  # noqa: E402
import shares  # noqa: E402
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



class ShareCounts(unittest.TestCase):
    FILING = {"form": "10-Q", "accession": "0000-1", "period": "2026-09-30"}
    Q = ("2026-07-01", "2026-09-30")
    YTD = ("2026-01-01", "2026-09-30")

    def test_whole_company_dimension_and_quarter_preferred(self):
        facts = [["WeightedAverageNumberOfDilutedSharesOutstanding", ["SegmentContinuingOperationsMember"], *self.YTD, 330.0],
                 ["WeightedAverageNumberOfDilutedSharesOutstanding", ["SegmentContinuingOperationsMember"], *self.Q, 323.0],
                 ["EntityCommonStockSharesOutstanding", [], None, "2026-10-28", 320.0]]
        r = shares.resolve("LYB", self.FILING, facts)
        self.assertEqual((r["v"], r["kind"]), (323.0, "weighted diluted"))
        self.assertIn("continuing operations", r["note"])

    def test_listed_class_rule_and_cover_fallback(self):
        facts = [["WeightedAverageNumberOfDilutedSharesOutstanding", ["CommonClassAMember"], *self.Q, 1898.0],
                 ["WeightedAverageNumberOfDilutedSharesOutstanding", ["CommonClassB1Member"], *self.Q, 3.0]]
        self.assertEqual(shares.resolve("V", self.FILING, facts)["v"], 1898.0)
        cover = [["WeightedAverageNumberOfSharesOutstandingBasic", [], *self.Q, 187.1],
                 ["EntityCommonStockSharesOutstanding", [], None, "2026-10-26", 187.2]]
        r = shares.resolve("TTWO", self.FILING, cover)
        self.assertEqual((r["v"], r["kind"], r["date"]), (187.2, "cover", "2026-10-26"))

    def test_cover_classes_combined_only_by_rule(self):
        covers = [["EntityCommonStockSharesOutstanding", [m], None, "2026-11-02", v]
                  for m, v in (("CommonClassAMember", 224.0), ("NonvotingCommonStockMember", 3.5), ("CommonClassCMember", 102.0))]
        self.assertEqual(shares.resolve("ARES", self.FILING, covers)["v"], 227.5)
        r = shares.resolve("ZZZ", self.FILING, covers)
        self.assertIsNone(r["v"])
        self.assertIn("several share classes", r["why"])


class BuildVersion(unittest.TestCase):
    def test_data_fetches_carry_the_build_version(self):
        page = (HERE.parent / "site" / "index.html").read_text()
        self.assertIn('const BUILD = "__BUILD__";', page)
        self.assertIn('"v=" + encodeURIComponent(BUILD)', page)
        self.assertEqual(page.count("fetch("), 1, "every fetch goes through getJSON")
        for wf in ("refresh.yml", "daily.yml"):
            text = (HERE.parent / ".github" / "workflows" / wf).read_text()
            self.assertLess(text.index("s/__BUILD__/"), text.index("upload-pages-artifact"))


if __name__ == "__main__":
    unittest.main()
