"""Offline tests: synthetic SEC companyfacts and submissions, no network."""
import json
import math
import re
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import analysis  # noqa: E402
import build  # noqa: E402
import classeps  # noqa: E402
import facts as F  # noqa: E402
import filingfacts  # noqa: E402
import overrides  # noqa: E402

YEARS = [2021, 2022, 2023, 2024, 2025]


def fact(val, end, start=None, form="10-K", filed=None):
    e = {"val": val, "end": end, "form": form, "filed": filed or (end[:4] + "-12-31" if form.startswith("10-Q") else str(int(end[:4]) + 1) + "-02-15")}
    if start:
        e["start"] = start
    return e


class Builder:
    """Minimal companyfacts JSON with calendar fiscal years."""

    def __init__(self):
        self.tags = {}

    def add(self, tag, entries, unit="USD"):
        self.tags.setdefault(tag, {"units": {}})["units"].setdefault(unit, []).extend(entries)
        return self

    def annual(self, tag, values, unit="USD"):
        return self.add(tag, [fact(v, f"{y}-12-31", f"{y}-01-01") for y, v in zip(YEARS, values)], unit)

    def instant(self, tag, values):
        return self.add(tag, [fact(v, f"{y}-12-31") for y, v in zip(YEARS, values)])

    def json(self):
        return {"cik": 1, "entityName": "Test", "facts": {"us-gaap": self.tags}}


def standard(rev=(100, 110, 120, 130, 150), cogs=(60, 64, 70, 75, 84), oi=(20, 22, 25, 27, 33)):
    b = Builder()
    M = 1e9
    b.annual("RevenueFromContractWithCustomerExcludingAssessedTax", [v * M for v in rev])
    b.annual("CostOfRevenue", [v * M for v in cogs])
    b.annual("OperatingIncomeLoss", [v * M for v in oi])
    b.annual("NetIncomeLoss", [v * 0.75 * M for v in oi])
    b.annual("EarningsPerShareDiluted", [v * 0.1 for v in oi], unit="USD/shares")
    b.annual("NetCashProvidedByUsedInOperatingActivities", [v * 1.2 * M for v in oi])
    b.annual("PaymentsToAcquirePropertyPlantAndEquipment", [5 * M, 6 * M, 6 * M, 7 * M, 12 * M])
    b.annual("InterestExpense", [2 * M] * 5)
    b.annual("DepreciationDepletionAndAmortization", [4 * M] * 5)
    b.annual("IncomeTaxExpenseBenefit", [v * 0.2 * M for v in oi])
    b.annual("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", [v * M for v in oi])
    b.instant("LongTermDebtNoncurrent", [40 * M] * 5)
    b.instant("LongTermDebtCurrent", [5 * M] * 5)
    b.instant("CashAndCashEquivalentsAtCarryingValue", [10 * M] * 5)
    b.instant("StockholdersEquity", [80 * M] * 5)
    return b


def latest_metrics(cf, sic=""):
    return F.extract(cf, sic)["annual"][-1]["metrics"]


class TagMapping(unittest.TestCase):
    def test_metrics_and_sources(self):
        m = latest_metrics(standard().json())
        self.assertEqual(m["revenue"]["v"], 150e9)
        self.assertEqual(m["revenue"]["src"], "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax")
        self.assertAlmostEqual(m["gross_margin"]["v"], (150 - 84) / 150)
        self.assertIn("CostOfRevenue", m["gross_margin"]["src"])
        self.assertAlmostEqual(m["operating_margin"]["v"], 33 / 150)
        self.assertAlmostEqual(m["fcf"]["v"], 33 * 1.2e9 - 12e9)
        self.assertEqual(m["total_debt"]["v"], 45e9)
        self.assertEqual(m["total_debt"]["src"], "us-gaap:LongTermDebtNoncurrent + us-gaap:LongTermDebtCurrent")
        self.assertAlmostEqual(m["net_debt_to_ebitda"]["v"], 35 / 37)
        self.assertAlmostEqual(m["interest_coverage"]["v"], 33 / 2)
        self.assertAlmostEqual(m["roic"]["v"], 33 * 0.8 / (45 + 80 - 10))
        self.assertIn("effective tax rate", m["roic"]["src"])
        for row in F.extract(standard().json())["annual"]:
            for key in F.METRIC_KEYS:
                cell = row["metrics"][key]
                self.assertTrue(cell.get("src") or cell.get("why"), key)

    def test_revenue_takes_larger_total(self):
        b = standard()
        b.annual("Revenues", [v * 1e9 for v in (101, 111, 121, 131, 160)])
        m = latest_metrics(b.json())
        self.assertEqual(m["revenue"]["v"], 160e9)
        self.assertEqual(m["revenue"]["src"], "us-gaap:Revenues")

    def test_fallback_tag_and_five_years(self):
        b = Builder()
        b.annual("SalesRevenueNet", [1e9] * 5)
        b.annual("NetIncomeLoss", [1e8] * 5)
        out = F.extract(b.json())
        self.assertEqual(len(out["annual"]), 5)
        self.assertEqual(out["annual"][0]["metrics"]["revenue"]["src"], "us-gaap:SalesRevenueNet")
        self.assertEqual(out["annual"][-1]["metrics"]["gross_margin"], {"v": None, "why": "not reported"})

    def test_latest_filing_wins(self):
        b = standard()
        b.add("RevenueFromContractWithCustomerExcludingAssessedTax",
              [fact(155e9, "2025-12-31", "2025-01-01", filed="2027-02-15")])
        self.assertEqual(latest_metrics(b.json())["revenue"]["v"], 155e9)

    def test_trailing_twelve_months_in_10q_is_not_a_fiscal_year(self):
        b = standard()
        b.add("NetCashProvidedByUsedInOperatingActivities",
              [fact(9e9, "2026-09-30", "2025-10-01", form="10-Q", filed="2026-10-30")])
        ends = [r["end"] for r in F.extract(b.json())["annual"]]
        self.assertEqual(ends[-1], "2025-12-31")
        self.assertEqual(len(ends), 5)


class Quarters(unittest.TestCase):
    def build(self):
        b = Builder()
        tag = "RevenueFromContractWithCustomerExcludingAssessedTax"
        cash = "NetCashProvidedByUsedInOperatingActivities"
        for y in (2024, 2025):
            b.add(tag, [fact(10, f"{y}-03-31", f"{y}-01-01", "10-Q"), fact(11, f"{y}-06-30", f"{y}-04-01", "10-Q"),
                        fact(12, f"{y}-09-30", f"{y}-07-01", "10-Q"), fact(50, f"{y}-12-31", f"{y}-01-01", "10-K")])
            b.add(cash, [fact(3, f"{y}-03-31", f"{y}-01-01", "10-Q"), fact(7, f"{y}-06-30", f"{y}-01-01", "10-Q"),
                         fact(12, f"{y}-09-30", f"{y}-01-01", "10-Q"), fact(20, f"{y}-12-31", f"{y}-01-01", "10-K")])
        b.add("EarningsPerShareDiluted", [fact(1.0, "2025-09-30", "2025-07-01", "10-Q"),
                                          fact(4.5, "2025-12-31", "2025-01-01", "10-K")], unit="USD/shares")
        return F.extract(b.json())["quarterly"]

    def test_eight_quarters_with_derived_values(self):
        q = self.build()
        self.assertEqual(len(q), 8)
        self.assertEqual(q[-1]["end"], "2025-12-31")
        self.assertEqual(q[-1]["metrics"]["revenue"]["v"], 17)  # FY less Q1 + Q2 + Q3
        self.assertIn("annual value less the three reported quarters", q[-1]["metrics"]["revenue"]["src"])
        self.assertIn("annual value less year-to-date", q[-1]["metrics"]["ocf"]["src"])
        self.assertEqual(q[-3]["metrics"]["ocf"]["v"], 4)   # 6M less 3M
        self.assertEqual(q[-2]["metrics"]["ocf"]["v"], 5)   # 9M less 6M
        self.assertEqual(q[-1]["metrics"]["ocf"]["v"], 8)   # FY less 9M

    def test_year_from_four_reported_quarters(self):
        b = standard()
        tag = "RevenueFromContractWithCustomerExcludingAssessedTax"
        b.tags[tag]["units"]["USD"] = [e for e in b.tags[tag]["units"]["USD"] if e["end"] != "2025-12-31"]
        b.add(tag, [fact(1, "2025-03-31", "2025-01-01", "10-Q"), fact(2, "2025-06-30", "2025-04-01", "10-Q"),
                    fact(3, "2025-09-30", "2025-07-01", "10-Q"), fact(4, "2025-12-31", "2025-10-01", "10-K")])
        m = latest_metrics(b.json())
        self.assertEqual(m["revenue"]["v"], 10)
        self.assertIn("sum of four reported quarters", m["revenue"]["src"])

    def test_eps_is_never_derived(self):
        q = self.build()
        self.assertEqual(q[-2]["metrics"]["eps_diluted"]["v"], 1.0)
        self.assertIsNone(q[-1]["metrics"]["eps_diluted"]["v"])


class Validation(unittest.TestCase):
    def test_impossible_and_non_finite_values(self):
        b = standard(cogs=(60, 64, 70, 75, -10))
        m = latest_metrics(b.json())
        self.assertIsNone(m["gross_margin"]["v"])
        self.assertTrue(m["gross_margin"]["why"].startswith("failed check"))
        cells = F.validate({"cash": {"v": float("inf"), "src": "x"}, "net_income": {"v": None}, "eps_diluted": {"v": None}})
        self.assertTrue(cells["cash"]["why"].startswith("failed check"))
        cells = F.validate({"revenue": {"v": -5.0, "src": "x"}, "net_income": {"v": None}, "eps_diluted": {"v": None}})
        self.assertIsNone(cells["revenue"]["v"])

    def test_not_meaningful_ratios(self):
        b = standard(oi=(20, 22, 25, 27, -30))
        m = latest_metrics(b.json())
        self.assertIsNone(m["net_debt_to_ebitda"]["v"])
        self.assertIn("EBITDA", m["net_debt_to_ebitda"]["why"])
        b = Builder()
        b.annual("Revenues", [1e9] * 5).annual("OperatingIncomeLoss", [1e8] * 5).annual("InterestExpense", [0] * 5)
        self.assertIn("no interest", latest_metrics(b.json())["interest_coverage"]["why"])

    def test_tiny_denominator_is_not_meaningful(self):
        cells = F.validate({"roic": {"v": 4.2, "src": "x"}, "interest_coverage": {"v": 5000.0, "src": "y"},
                            "net_income": {"v": None}, "eps_diluted": {"v": None}})
        self.assertIn("not meaningful", cells["roic"]["why"])
        self.assertEqual(cells["interest_coverage"]["v"], 5000.0)

    def test_no_value_is_guessed(self):
        b = Builder()
        b.annual("Revenues", [1e9] * 5)
        m = latest_metrics(b.json())
        for key in F.METRIC_KEYS:
            if key not in ("revenue", "revenue_growth", "revenue_cagr_3y"):   # revenue alone gives growth
                self.assertIsNone(m[key]["v"], key)
        self.assertEqual(m["revenue_growth"]["v"], 0)

    def test_ebit_fallback_is_labelled(self):
        b = standard()
        b.tags.pop("OperatingIncomeLoss")
        m = latest_metrics(b.json())
        self.assertAlmostEqual(m["operating_margin"]["v"], (33 + 2) / 150)
        self.assertEqual(m["operating_margin"]["label"], "EBIT margin")
        self.assertIn("EBIT (pretax income + interest expense)", m["interest_coverage"]["src"])

    def test_interest_variants(self):
        b = standard()
        b.tags.pop("InterestExpense")
        b.annual("InterestExpense", [-2e9] * 5)            # wrong sign: skipped
        b.annual("InterestExpenseNonoperating", [3e9] * 5)
        m = latest_metrics(b.json())
        self.assertEqual((m["interest_expense"]["v"], m["interest_expense"]["src"]), (3e9, "us-gaap:InterestExpenseNonoperating"))
        b.tags.pop("InterestExpenseNonoperating")
        b.annual("InterestIncomeExpenseNonoperatingNet", [-1.5e9] * 5)
        m = latest_metrics(b.json())
        self.assertEqual(m["interest_expense"]["v"], 1.5e9)
        self.assertIn("net interest expense", m["interest_expense"]["src"])
        b.tags["InterestIncomeExpenseNonoperatingNet"]["units"]["USD"] = []
        b.annual("InterestIncomeExpenseNonoperatingNet", [0.5e9] * 5)
        b.annual("InterestPaidNet", [1e9] * 5)
        b.tags.pop("InterestExpense")
        self.assertIn("net interest income", latest_metrics(b.json())["interest_expense"]["why"])

    def test_debt_variants_without_double_counting(self):
        def debt(**tags):
            b = Builder().annual("Revenues", [1e9] * 5)
            for tag, v in tags.items():
                b.instant(tag, [v] * 5)
            return latest_metrics(b.json())["total_debt"]
        d = debt(LongTermDebtNoncurrent=40, DebtCurrent=10, ShortTermBorrowings=7)
        self.assertEqual(d["v"], 50)   # DebtCurrent already holds the short-term borrowings
        d = debt(LongTermDebtNoncurrent=40, LongTermDebtCurrent=5, CommercialPaper=7)
        self.assertEqual(d["v"], 52)
        d = debt(ConvertibleDebtNoncurrent=17, ConvertibleDebtCurrent=3)
        self.assertEqual(d["v"], 20)
        d = debt(SeniorNotes=160, UnsecuredDebt=4, SecuredDebt=9, LineOfCredit=9)
        self.assertEqual(d["v"], 182)
        d = debt(SeniorNotes=50, UnsecuredDebt=60, SecuredDebt=8)
        self.assertEqual(d["v"], 68)   # unsecured debt already contains the senior notes
        d = debt(FinanceLeaseLiability=9)
        self.assertIsNone(d["v"])
        self.assertIn("only finance lease liabilities", d["why"])
        b = standard()
        b.tags["InterestExpense"]["units"]["USD"] = [e for e in b.tags["InterestExpense"]["units"]["USD"] if e["end"] < "2024"]
        self.assertIn("stopped tagging interest expense separately after Dec 2023", latest_metrics(b.json())["interest_expense"]["why"])
        self.assertIn("no debt line found in SEC data", debt()["why"])

    def test_banks(self):
        b = Builder()
        b.annual("InterestIncomeExpenseNet", [5e9] * 5).annual("NoninterestIncome", [2e9] * 5)
        b.annual("NetIncomeLoss", [1e9] * 5).annual("OperatingIncomeLoss", [5e7] * 5)
        m = latest_metrics(b.json(), "6021")
        self.assertEqual(m["revenue"]["v"], 7e9)
        self.assertIn("NoninterestIncome", m["revenue"]["src"])
        self.assertIn("not meaningful", m["operating_margin"]["why"])
        self.assertIn("not meaningful", m["net_debt_to_ebitda"]["why"])

    def test_maturities(self):
        b = standard()
        b.add("LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths", [fact(5e9, "2025-12-31")])
        b.add("LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive", [fact(20e9, "2025-12-31")])
        out = F.extract(b.json())
        self.assertEqual([m["label"] for m in out["maturities"]], ["12 months to Dec 2026", "After year 5"])


def company(ticker, sic, om, sub="", ind=""):
    return {"ticker": ticker, "name": ticker, "sic": sic, "industry": sub, "gics_industry": ind,
            "annual": [{"end": "2025-12-31", "metrics": {k: {"v": (om if k == "operating_margin" else None)} for k in F.METRIC_KEYS}}]}


INSTANCE = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
 xmlns:us-gaap="http://fasb.org/us-gaap/2024" xmlns:dei="http://xbrl.sec.gov/dei/2024">
 <context id="a"><entity><identifier>1</identifier><segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassAMember</xbrldi:explicitMember></segment></entity><period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
 <context id="b"><entity><identifier>1</identifier><segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassBMember</xbrldi:explicitMember></segment></entity><period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
 <context id="sa"><entity><identifier>1</identifier><segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassAMember</xbrldi:explicitMember></segment></entity><period><instant>2026-02-01</instant></period></context>
 <context id="sb"><entity><identifier>1</identifier><segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassBMember</xbrldi:explicitMember></segment></entity><period><instant>2026-02-01</instant></period></context>
 <us-gaap:EarningsPerShareDiluted contextRef="a" unitRef="u" decimals="2">4.10</us-gaap:EarningsPerShareDiluted>
 <us-gaap:EarningsPerShareDiluted contextRef="b" unitRef="u" decimals="2">41.00</us-gaap:EarningsPerShareDiluted>
 <dei:EntityCommonStockSharesOutstanding contextRef="sa" unitRef="s" decimals="0">900</dei:EntityCommonStockSharesOutstanding>
 <dei:EntityCommonStockSharesOutstanding contextRef="sb" unitRef="s" decimals="0">90</dei:EntityCommonStockSharesOutstanding>
</xbrl>"""


class ClassEPS(unittest.TestCase):
    def test_largest_class_fills_missing_eps(self):
        parsed = classeps.parse_instance(INSTANCE)
        self.assertEqual(parsed["shares"], {"CommonClassAMember": 900, "CommonClassBMember": 90})
        b = standard()
        b.tags.pop("EarningsPerShareDiluted")
        c = F.extract(b.json())
        used = classeps.fill(c, [{"accession": "0001-26-1", **parsed}])
        self.assertEqual(used, "Class A")
        cell = c["annual"][-1]["metrics"]["eps_diluted"]
        self.assertEqual((cell["v"], cell["label"]), (4.10, "Class A"))
        self.assertIn("most shares outstanding", cell["src"])
        self.assertIsNone(c["annual"][-2]["metrics"]["eps_diluted"]["v"])

    def test_labels(self):
        self.assertEqual(classeps.class_label("CommonClassB1Member"), "Class B1")
        self.assertEqual(classeps.class_label("CommonStockMember"), "Common Stock")


OVERRIDE_INSTANCE = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
 xmlns:us-gaap="http://fasb.org/us-gaap/2024">
 <context id="i"><entity><identifier>1</identifier><segment><xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">f:IndustrialMember</xbrldi:explicitMember></segment></entity><period><instant>2025-12-31</instant></period></context>
 <context id="c"><entity><identifier>1</identifier><segment><xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">f:CreditMember</xbrldi:explicitMember></segment></entity><period><instant>2025-12-31</instant></period></context>
 <context id="p"><entity><identifier>1</identifier></entity><period><instant>2025-12-31</instant></period></context>
 <us-gaap:LongTermDebt contextRef="i" unitRef="u" decimals="-6">20000000000</us-gaap:LongTermDebt>
 <us-gaap:LongTermDebt contextRef="c" unitRef="u" decimals="-6">100000000000</us-gaap:LongTermDebt>
 <us-gaap:LongTermDebt contextRef="p" unitRef="u" decimals="-6">120000000000</us-gaap:LongTermDebt>
</xbrl>"""

SPEC = {"note": "test", "components": [
    {"label": "Industrial debt", "tag": "us-gaap:LongTermDebt", "dims": {"StatementBusinessSegmentsAxis": "IndustrialMember"}},
    {"label": "Credit arm debt", "tag": "us-gaap:LongTermDebt", "dims": {"StatementBusinessSegmentsAxis": "CreditMember"}, "finance_arm": True}]}


class DebtOverrides(unittest.TestCase):
    def test_parse_and_components(self):
        values = overrides.parse(OVERRIDE_INSTANCE, {"LongTermDebt"})
        self.assertEqual(values["LongTermDebt|"]["2025-12-31"], 120e9)
        o = overrides.debt_by_end(SPEC, values)["2025-12-31"]
        self.assertEqual((o["total"], o["finance"]), (120e9, 100e9))
        self.assertIn("StatementBusinessSegmentsAxis=CreditMember", o["parts"][1]["tag"])
        self.assertTrue(o["parts"][1]["finance_arm"])

    def test_finance_arm_left_out_of_net_debt(self):
        o = overrides.debt_by_end(SPEC, overrides.parse(OVERRIDE_INSTANCE, {"LongTermDebt"}))
        b = standard()
        m = F.extract(b.json(), "", o)["annual"][-1]["metrics"]
        self.assertEqual(m["total_debt"]["v"], 120e9)
        self.assertIn("debt_overrides.json", m["total_debt"]["src"])
        self.assertEqual(len(m["total_debt"]["parts"]), 2)
        self.assertAlmostEqual(m["net_debt"]["v"], 20e9 - 10e9)
        self.assertIn("finance-arm", m["net_debt"]["src"])

    def test_overrides_file_is_documented(self):
        for ticker, spec in overrides.load().items():
            self.assertTrue(spec.get("note"), ticker)
            for comp in spec["components"]:
                self.assertTrue(comp.get("label") and comp.get("tag"), ticker)
        self.assertTrue(any(c.get("finance_arm") for c in overrides.load()["F"]["components"]))


class Pass3(unittest.TestCase):
    def test_gross_margin_not_standard_for_industry(self):
        cos = []
        for i in range(5):
            c = F.extract(standard().json())
            if i:
                for row in c["annual"] + c["quarterly"]:
                    row["metrics"]["gross_margin"] = {"v": None, "why": "not reported"}
            c.update(ticker=f"T{i}", gics_industry="Insurance-like", sector="X")
            cos.append(c)
        marked = analysis.mark_gross_margin_not_standard(cos)
        self.assertEqual(marked, {"Insurance-like": 0.2})
        self.assertEqual(cos[1]["annual"][-1]["metrics"]["gross_margin"]["why"], analysis.NOT_STANDARD)
        self.assertIsNotNone(cos[0]["annual"][-1]["metrics"]["gross_margin"]["v"])
        self.assertFalse(analysis.applies(cos[1]["annual"][-1]["metrics"]["gross_margin"]))
        # a quarter-share industry stays "not reported"
        cos2 = [dict(c, gics_industry="Y") for c in (F.extract(standard().json()) for _ in range(4))]
        for row in cos2[1]["annual"]:
            row["metrics"]["gross_margin"] = {"v": None, "why": "not reported"}
        self.assertEqual(analysis.mark_gross_margin_not_standard(cos2), {})

    def test_gross_margin_listed_industries_and_25_percent_rule(self):
        def co(t, sector, ind, has_gm, sub=""):
            c = F.extract(standard().json())
            if not has_gm:
                for row in c["annual"] + c["quarterly"]:
                    row["metrics"]["gross_margin"] = {"v": None, "why": "not reported"}
            c.update(ticker=t, sector=sector, gics_industry=ind, industry=sub)
            return c
        cos = [co("R1", "Real Estate", "Residential REITs", True), co("R2", "Real Estate", "Residential REITs", False),
               co("CBRE", "Real Estate", "Real Estate Management & Development", True),
               co("XOM", "Energy", "Oil, Gas & Consumable Fuels", True, "Integrated Oil & Gas"),
               co("VLO", "Energy", "Oil, Gas & Consumable Fuels", False, "Oil & Gas Refining & Marketing"),
               co("MPC", "Energy", "Oil, Gas & Consumable Fuels", True, "Oil & Gas Refining & Marketing"),
               co("UAL", "Industrials", "Passenger Airlines", True),
               co("S1", "Tech", "Small", False), co("S2", "Tech", "Small", False)]
        marked = analysis.mark_gross_margin_not_standard(cos)
        m = {c["ticker"]: c["annual"][-1]["metrics"]["gross_margin"] for c in cos}
        for t in ("R1", "R2", "XOM", "UAL"):
            self.assertEqual(m[t]["why"], analysis.NOT_STANDARD, t)   # listed: even when reported
        self.assertIn("funds from operations", cos[0]["gross_margin_reason"])
        self.assertIsNotNone(m["CBRE"]["v"])                         # real estate services keep it
        self.assertEqual(m["VLO"]["why"], "not reported")             # refiners are not on the list; 1 of 2 report
        self.assertEqual(m["S1"]["why"], analysis.NOT_STANDARD)      # 25% rule on its own 2 companies
        self.assertIn("REITs (listed)", marked)
        self.assertTrue(all(g.get("reason") for g in analysis.gross_margin_groups()))

    def test_cash_interest_paid_used_for_coverage(self):
        b = standard()
        b.tags.pop("InterestExpense")
        b.annual("InterestPaidNet", [4e9] * 5)
        m = latest_metrics(b.json())
        self.assertIsNone(m["interest_expense"]["v"])
        self.assertEqual(m["interest_coverage"]["label"], "cash interest paid")
        self.assertAlmostEqual(m["interest_coverage"]["v"], 33e9 / 4e9)
        self.assertIn("InterestPaidNet", m["interest_coverage"]["src"])


class Pass4(unittest.TestCase):
    """Fixes ported from the reference review: share classes, debt totals, repeated quarters,
    keeping data when a download fails, and the screener rows."""

    def test_share_classes_are_one_issuer(self):
        cos = [dict(company(t, "7370", 0.1, "Interactive Media"), cik=cik)
               for t, cik in [("GOOG", 1), ("GOOGL", 1), ("META", 2), ("MTCH", 3), ("PINS", 4)]]
        g = analysis.peer_groups(cos)
        self.assertEqual(g["GOOGL"]["tickers"], ["META", "MTCH", "PINS"])
        self.assertEqual(g["META"]["tickers"], ["GOOG", "MTCH", "PINS"])  # Alphabet once

    def test_most_complete_debt_total_wins(self):
        M = 1e6
        b = Builder().annual("Revenues", [1e9] * 5)
        for tag, v in [("LongTermDebt", 23 * M), ("LongTermDebtAndCapitalLeaseObligations", 14995 * M),
                       ("LongTermDebtAndCapitalLeaseObligationsCurrent", 1209 * M),
                       ("DebtAndCapitalLeaseObligations", 16204 * M)]:
            b.instant(tag, [v] * 5)
        d = latest_metrics(b.json())["total_debt"]
        self.assertEqual(d["v"], 16204 * M)   # Marriott FY2025, not the $23M LongTermDebt line
        self.assertEqual(d["src"], "us-gaap:DebtAndCapitalLeaseObligations")

    def test_debt_candidates_do_not_double_count(self):
        def debt(**tags):
            b = Builder().annual("Revenues", [1e9] * 5)
            for tag, v in tags.items():
                b.instant(tag, [v] * 5)
            return latest_metrics(b.json())["total_debt"]
        # a combined total already holds short-term borrowings (Linde)
        self.assertEqual(debt(DebtLongtermAndShorttermCombinedAmount=27, ShortTermBorrowings=4.5, LongTermDebt=22.5)["v"], 27)
        # a "noncurrent" tag equal to the total including current maturities (Chevron)
        d = debt(LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities=39.8,
                 LongTermDebtAndCapitalLeaseObligations=39.8, DebtCurrent=10.9, ShortTermBorrowings=1)
        self.assertEqual(d["v"], 40.8)
        # principal amounts lose to a balance-sheet total at least half their size
        self.assertEqual(debt(LongTermDebt=40, DebtInstrumentCarryingAmount=46)["v"], 40)
        self.assertEqual(debt(LongTermDebt=0.04, NotesPayable=1.6)["v"], 1.6)

    def test_reported_total_debt_beats_components(self):
        def debt(**tags):
            b = Builder().annual("Revenues", [1e9] * 5)
            for tag, v in tags.items():
                b.instant(tag, [v] * 5)
            return latest_metrics(b.json())["total_debt"]
        # Host Hotels FY2025: OtherBorrowings repeats SecuredDebt, so the components count it twice
        d = debt(DebtAndCapitalLeaseObligations=5077, SeniorNotes=3986, SecuredDebt=95, LineOfCredit=996, OtherBorrowings=95)
        self.assertEqual((d["v"], d["src"]), (5077, "us-gaap:DebtAndCapitalLeaseObligations"))
        # Domino's FY2025
        self.assertEqual(debt(DebtAndCapitalLeaseObligations=4816.8, LongTermDebtAndCapitalLeaseObligations=4810.7,
                              LongTermDebtAndCapitalLeaseObligationsCurrent=6.1, OtherBorrowings=14.7)["v"], 4816.8)
        # a smaller "combined" total that leaves out short-term borrowings (Walmart) loses
        self.assertAlmostEqual(debt(DebtLongtermAndShorttermCombinedAmount=38.2, LongTermDebtNoncurrent=34.6,
                                    LongTermDebtCurrent=3.5, ShortTermBorrowings=6.6)["v"], 44.7)
        # a total below the biggest single line (Super Micro's convertible notes) loses
        self.assertEqual(debt(DebtLongtermAndShorttermCombinedAmount=3977, ConvertibleLongTermNotesPayable=4669)["v"], 4669)
        # instrument-level face amounts do not trigger that guard (Host's DebtInstrumentCarryingAmount)
        self.assertEqual(debt(DebtAndCapitalLeaseObligations=5077, SeniorNotes=3986, LineOfCredit=996,
                              DebtInstrumentCarryingAmount=5144)["v"], 5077)
        # a total equal to one component (Constellation's noncurrent debt) loses
        self.assertAlmostEqual(debt(DebtAndCapitalLeaseObligations=7.384, LongTermDebtNoncurrent=7.384,
                                    LongTermDebtCurrent=1.028)["v"], 8.412)

    def test_debt_below_a_year_of_interest_is_rejected(self):
        b = standard()
        b.tags["LongTermDebtNoncurrent"]["units"]["USD"] = [fact(1e8, f"{y}-12-31") for y in YEARS]
        b.tags.pop("LongTermDebtCurrent")
        m = latest_metrics(b.json())
        self.assertIsNone(m["total_debt"]["v"])
        self.assertIn("below one year of interest expense", m["total_debt"]["why"])
        self.assertEqual(m["total_debt"]["rejected"], 1e8)
        self.assertIsNone(m["net_debt_to_ebitda"]["v"])
        # banks pay interest on deposits, so the check does not apply to them
        self.assertEqual(latest_metrics(b.json(), "6021")["total_debt"]["v"], 1e8)

    def test_quarter_tagged_with_the_full_year_is_derived(self):
        b = Builder()
        tag = "RevenueFromContractWithCustomerExcludingAssessedTax"
        for y in (2024, 2025):
            b.add(tag, [fact(10, f"{y}-03-31", f"{y}-01-01", "10-Q"), fact(11, f"{y}-06-30", f"{y}-04-01", "10-Q"),
                        fact(12, f"{y}-09-30", f"{y}-07-01", "10-Q"), fact(50, f"{y}-12-31", f"{y}-01-01", "10-K"),
                        fact(50, f"{y}-12-31", f"{y}-10-01", "10-K")])   # the 10-K's three-month context repeats the year
        b.add("EarningsPerShareDiluted", [fact(4.5, "2025-12-31", "2025-01-01", "10-K"),
                                          fact(4.5, "2025-12-31", "2025-10-01", "10-K")], unit="USD/shares")
        q = F.extract(b.json())["quarterly"][-1]["metrics"]
        self.assertEqual(q["revenue"]["v"], 17)
        self.assertIn("repeats the full year", q["revenue"]["src"])
        self.assertIsNone(q["eps_diluted"]["v"])
        self.assertIn("full-year figure", q["eps_diluted"]["why"])

    def test_full_year_lost_behind_a_three_month_context(self):
        b = Builder()
        tag = "RevenueFromContractWithCustomerExcludingAssessedTax"
        b.add(tag, [fact(10, "2025-03-31", "2025-01-01", "10-Q"), fact(11, "2025-06-30", "2025-04-01", "10-Q"),
                    fact(12, "2025-09-30", "2025-07-01", "10-Q"), fact(33, "2025-09-30", "2025-01-01", "10-Q"),
                    fact(50, "2025-12-31", "2025-10-01", "10-K")])   # SEC kept only the mis-tagged fact
        c = F.extract(b.json())
        self.assertEqual(c["annual"][-1]["metrics"]["revenue"]["v"], 50)
        self.assertEqual(c["quarterly"][-1]["metrics"]["revenue"]["v"], 17)

    def test_fourth_quarter_uses_figures_on_one_basis(self):
        b = Builder()
        tag = "RevenueFromContractWithCustomerExcludingAssessedTax"
        b.add(tag, [fact(10, "2025-03-31", "2025-01-01", "10-Q", "2025-05-01"),
                    fact(30, "2025-09-30", "2025-01-01", "10-Q", "2025-11-01"),        # nine months as first filed
                    fact(40, "2025-12-31", "2025-01-01", "10-K", "2026-02-15"),
                    fact(18, "2025-09-30", "2025-01-01", "10-Q", "2026-11-01"),        # restated after a spin-off
                    fact(6, "2025-09-30", "2025-07-01", "10-Q", "2026-11-01")])
        q = {r["end"]: r["metrics"]["revenue"] for r in F.extract(b.json())["quarterly"]}
        self.assertEqual(q["2025-12-31"]["v"], 10)                 # 40 less 30, not 40 less 18
        self.assertEqual(q["2025-12-31"]["label"], "pre-restatement")
        self.assertIn("before a later restatement", q["2025-12-31"]["src"])

    def test_fourth_quarter_after_a_10k_that_restated(self):
        b = Builder()
        tag = "Revenues"
        b.add(tag, [fact(100, "2024-12-31", "2024-01-01", "10-K", "2025-02-15"),
                    fact(80, "2024-12-31", "2024-01-01", "10-K", "2026-02-15"),          # the 10-K restated the prior year
                    fact(10, "2025-03-31", "2025-01-01", "10-Q", "2025-05-01"),
                    fact(75, "2025-09-30", "2025-01-01", "10-Q", "2025-11-01"),          # old basis
                    fact(84, "2025-12-31", "2025-01-01", "10-K", "2026-02-15"),          # new basis
                    fact(63, "2025-09-30", "2025-01-01", "10-Q", "2026-11-01")])         # restated to match
        q = {r["end"]: r["metrics"]["revenue"] for r in F.extract(b.json())["quarterly"]}
        self.assertEqual(q["2025-12-31"]["v"], 21)                 # 84 less 63, both restated
        self.assertIsNone(q["2025-12-31"].get("label"))
        b.tags[tag]["units"]["USD"] = b.tags[tag]["units"]["USD"][:-1]   # no restated nine months on file
        q = {r["end"]: r["metrics"]["revenue"] for r in F.extract(b.json())["quarterly"]}
        self.assertIsNone(q["2025-12-31"]["v"])
        self.assertIn("not comparable after restatement", q["2025-12-31"]["why"])

    def test_landlord_revenue_includes_rent(self):
        b = Builder().annual("RevenueFromContractWithCustomerExcludingAssessedTax", [13e6] * 5)
        b.annual("OperatingLeaseLeaseIncome", [1.57e9] * 5)
        m = latest_metrics(b.json())
        self.assertEqual(m["revenue"]["v"], 1.583e9)
        self.assertIn("OperatingLeaseLeaseIncome", m["revenue"]["src"])

    def test_quarter_outliers(self):
        c = {"ticker": "X", "quarterly": [{"end": f"2025-{i:02d}-28", "metrics": {"revenue": {"v": v, "src": s}}}
                                          for i, (v, s) in enumerate([(10, "a"), (11, "a"), (10, "a"), (25, "b (annual value less x)"), (4, "a")], 1)]}
        out = analysis.quarter_outliers(c)
        self.assertEqual([(o["end"], o["derived"]) for o in out], [("2025-04-28", True), ("2025-05-28", False)])

    def test_failed_download_keeps_previous_record(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "companies").mkdir()
            (Path(d) / "companies" / "AAA.json").write_text(json.dumps({"ticker": "AAA", "annual": [{"end": "2025-12-31"}]}))
            (Path(d) / "companies" / "BBB.json").write_text(json.dumps({"ticker": "BBB", "annual": [], "quarterly": []}))
            self.assertEqual(build.previous_record(d, "AAA")["ticker"], "AAA")
            self.assertIsNone(build.previous_record(d, "BBB"))
            self.assertIsNone(build.previous_record(d, "CCC"))

    def test_screen_row(self):
        c = F.extract(standard().json())
        c.update(ticker="X", name="X Co", sector="Tech", gics_industry="Software")
        r = analysis.screen_row(c)
        self.assertAlmostEqual(r["g"], 150 / 130 - 1)
        self.assertAlmostEqual(r["dm"], 33 / 150 - 27 / 130)
        self.assertGreater(r["fcf"], 0)


def quarterly_company():
    """Calendar-year company with a 10-K for 2025 and 10-Qs through Q3 2026. Cash flows are filed
    year-to-date; the 10-K tags capital spending under a different tag than the 10-Qs."""
    b = Builder()
    q = lambda tag, s, e, v, form="10-Q", filed=None: b.add(tag, [fact(v, e, s, form=form, filed=filed or e[:4] + "-12-31")])
    for y in (2024, 2025):
        q("Revenues", f"{y}-01-01", f"{y}-12-31", 400 + (y - 2024) * 40, "10-K", f"{y + 1}-02-15")
        q("NetCashProvidedByUsedInOperatingActivities", f"{y}-01-01", f"{y}-12-31", 100, "10-K", f"{y + 1}-02-15")
        q("PaymentsToAcquireProductiveAssets", f"{y}-01-01", f"{y}-12-31", 40, "10-K", f"{y + 1}-02-15")
        b.add("LongTermDebtNoncurrent", [fact(50, f"{y}-12-31", form="10-K", filed=f"{y + 1}-02-15")])
    for y, base in ((2025, 110), (2026, 120)):
        for i, (s_, e) in enumerate(((f"{y}-01-01", f"{y}-03-31"), (f"{y}-04-01", f"{y}-06-30"), (f"{y}-07-01", f"{y}-09-30"))):
            q("Revenues", s_, e, base, filed=f"{y}-{(i + 1) * 3 + 1:02d}-30")
        for e, ocf, capex in ((f"{y}-03-31", 20, 9), (f"{y}-06-30", 50, 19), (f"{y}-09-30", 80, 29)):
            q("NetCashProvidedByUsedInOperatingActivities", f"{y}-01-01", e, ocf + (y - 2025) * 10, filed=e)
            q("PaymentsToAcquirePropertyPlantAndEquipment", f"{y}-01-01", e, capex, filed=e)
    # Q4 2024 for the year-ago TTM
    q("Revenues", "2024-10-01", "2024-12-31", 100, "10-K", "2025-02-15")
    return b.json()


class OneTagPerMetric(unittest.TestCase):
    def company(self):
        """Delta-like: capital spending in PaymentsToAcquireProductiveAssets, with a partial line
        (PaymentsToAcquireOtherProductiveAssets) that is the only one tagged in two late 10-Qs."""
        b = Builder()
        add = lambda tag, s, e, v, form="10-Q", filed=None: b.add(tag, [fact(v, e, s, form=form, filed=filed or e)])
        for y in (2024, 2025):
            add("Revenues", f"{y}-01-01", f"{y}-12-31", 400, "10-K", f"{y + 1}-02-15")
            add("PaymentsToAcquireProductiveAssets", f"{y}-01-01", f"{y}-12-31", 40, "10-K", f"{y + 1}-02-15")
            add("PaymentsToAcquireOtherProductiveAssets", f"{y}-01-01", f"{y}-12-31", 9, "10-K", f"{y + 1}-02-15")
        for y in (2025, 2026):
            for i, e in enumerate((f"{y}-03-31", f"{y}-06-30", f"{y}-09-30"), 1):
                add("Revenues", f"{y}-{3 * i - 2:02d}-01", e, 100)
                if y == 2025 or i == 1:
                    add("PaymentsToAcquireProductiveAssets", f"{y}-01-01", e, 10 * i)
                add("PaymentsToAcquireOtherProductiveAssets", f"{y}-01-01", e, 2 * i)
        return b.json()

    def test_partial_line_never_stands_in(self):
        out = F.extract(self.company())
        q = {r["end"]: r["metrics"]["capex"] for r in out["quarterly"]}
        self.assertEqual(q["2026-03-31"]["v"], 10)
        self.assertIsNone(q["2026-06-30"]["v"])          # not the $2 partial line
        self.assertIsNone({r["end"]: r for r in out["ttm"]}["2026-09-30"]["metrics"]["capex"]["v"])
        self.assertEqual(out["annual"][-1]["metrics"]["capex"]["src"], "us-gaap:PaymentsToAcquireProductiveAssets")

    def test_same_line_switch_is_used_and_labelled(self):
        cf = self.company()
        # the company renames its tag in 2026, restating 2025 under the new one
        gaap = cf["facts"]["us-gaap"]
        gaap["PaymentsToAcquirePropertyPlantAndEquipment"] = {"units": {"USD": [
            fact(10, "2025-03-31", "2025-01-01", filed="2026-05-01"), fact(10, "2026-03-31", "2026-01-01", filed="2026-05-01"),
            fact(20, "2026-06-30", "2026-01-01", filed="2026-08-01"), fact(30, "2026-09-30", "2026-01-01", filed="2026-11-01")]}}
        q = {r["end"]: r["metrics"]["capex"] for r in F.extract(cf)["quarterly"]}
        self.assertEqual(q["2026-06-30"]["v"], 10)
        self.assertIn("the company tagged this period as PaymentsToAcquirePropertyPlantAndEquipment", q["2026-06-30"]["src"])

    def test_bank_revenue_is_one_method(self):
        b = Builder().annual("InterestIncomeExpenseNet", [4e9] * 5).annual("NoninterestIncome", [2e9] * 5).annual("NetIncomeLoss", [1e9] * 5)
        b.add("RevenueFromContractWithCustomerIncludingAssessedTax", [fact(1e8, "2021-12-31", "2021-01-01")])
        out = F.extract(b.json(), "6022")
        self.assertEqual([r["metrics"]["revenue"]["v"] for r in out["annual"]], [6e9] * 5)

    def test_capex_below_a_component_is_flagged(self):
        b = standard()
        b.annual("PaymentsToAcquireProductiveAssets", [20e9] * 5)   # a broader aggregate: not a part
        b.annual("PaymentsToAcquireRealEstate", [30e9] * 5)          # acquisitions: not a part
        self.assertNotIn("flag", F.extract(b.json())["annual"][-1]["metrics"]["capex"])
        b.annual("PaymentsForCapitalImprovements", [20e9] * 5)
        out = F.extract(b.json())
        self.assertIn("below a single capex line", out["annual"][-1]["metrics"]["capex"]["flag"])
        self.assertTrue(any(c["check"] == "capex_below_component" for c in out["checks"]))

    def quarters_only(self, annual, quarterly):
        b = Builder().annual("Revenues", [400] * 5).annual("NetIncomeLoss", [40] * 5)
        for tag, vals in annual.items():
            b.annual(tag, vals)
        for tag, v in quarterly.items():
            b.add(tag, [fact(v, "2026-03-31", "2026-01-01")])
        b.add("Revenues", [fact(100, "2026-03-31", "2026-01-01")])
        return {r["end"]: r["metrics"] for r in F.extract(b.json())["quarterly"]}["2026-03-31"]

    def test_close_partial_lines_stand_in_with_a_label(self):
        m = self.quarters_only({"DepreciationDepletionAndAmortization": [100] * 5, "Depreciation": [97] * 5}, {"Depreciation": 25})
        self.assertEqual((m["d_and_a"]["v"], m["d_and_a"]["label"]), (25, "depreciation only"))
        m = self.quarters_only({"DepreciationDepletionAndAmortization": [100] * 5, "Depreciation": [80] * 5}, {"Depreciation": 25})
        self.assertIsNone(m["d_and_a"]["v"])            # depreciation is 20% short of D&A: never a stand-in
        m = self.quarters_only({"InterestExpense": [100] * 5, "InterestIncomeExpenseNet": [-95] * 5}, {"InterestIncomeExpenseNet": -24})
        self.assertEqual((m["interest_expense"]["v"], m["interest_expense"]["label"]), (24, "net interest"))
        m = self.quarters_only({"InterestExpense": [100] * 5, "InterestIncomeExpenseNet": [-60] * 5}, {"InterestIncomeExpenseNet": -15})
        self.assertIsNone(m["interest_expense"]["v"])   # interest income of 40% of expense: never a stand-in

    def test_restated_year_is_labelled_not_flagged(self):
        b = Builder()
        add = lambda v, s_, e, form, filed: b.add("Revenues", [fact(v, e, s_, form=form, filed=filed)])
        b.annual("NetIncomeLoss", [10] * 5)
        for y in (2021, 2022, 2023, 2024):
            add(400, f"{y}-01-01", f"{y}-12-31", "10-K", f"{y + 1}-02-15")
        add(400, "2025-01-01", "2025-12-31", "10-K", "2026-02-15")
        for i, (s_, e) in enumerate((("2025-01-01", "2025-03-31"), ("2025-04-01", "2025-06-30"), ("2025-07-01", "2025-09-30"))):
            add(100, s_, e, "10-Q", f"2025-{3 * i + 4:02d}-30")
            add(80, s_, e, "10-Q", f"2026-{3 * i + 4:02d}-30")   # recast after a spin-off
        add(80, "2025-10-01", "2025-12-31", "10-K", "2026-02-15")
        out = F.extract(b.json())
        cell = out["annual"][-1]["metrics"]["revenue"]
        self.assertNotIn("flag", cell)
        self.assertEqual(cell["label"], "restated")
        self.assertTrue(any(c["check"] == "quarters_vs_year_restated" for c in out["checks"]))


class TrailingTwelveMonths(unittest.TestCase):
    def test_ttm_rows(self):
        out = F.extract(quarterly_company())
        rows = {r["end"]: r for r in out["ttm"]}
        last = rows["2026-09-30"]["metrics"]
        # revenue, filed by quarter: Q4 2025 (440 - 330) + three quarters of 120
        self.assertEqual(last["revenue"]["v"], 470)
        self.assertIn("four quarters", last["revenue"]["src"])
        # OCF: 100 + 90 - 80; capex across tags: 40 + 29 - 29
        self.assertEqual(last["ocf"]["v"], 110)
        self.assertIn("sum of the last four quarters", last["ocf"]["src"])
        self.assertEqual(last["capex"]["v"], 40)
        self.assertIn("PaymentsToAcquireProductiveAssets", last["capex"]["src"])
        self.assertEqual(last["fcf"]["v"], 70)
        # a fiscal year-end row is the 10-K's own year
        self.assertEqual(rows["2025-12-31"]["metrics"]["revenue"]["v"], 440)
        self.assertEqual(rows["2025-12-31"]["basis"], "fiscal year")
        self.assertIn("not derived", last["eps_diluted"]["why"])
        self.assertAlmostEqual(last["revenue_growth"]["v"], 470 / rows["2025-09-30"]["metrics"]["revenue"]["v"] - 1)

    def test_screen_row_carries_ttm_and_latest_filing(self):
        c = F.extract(quarterly_company())
        c.update(ticker="Q", name="Q Co", sector="Tech", gics_industry="Software",
                 filings=[{"form": "10-Q", "filed": "2026-11-01", "period": "2026-09-30", "url": "u"}])
        r = analysis.screen_row(c)
        self.assertEqual(r["ttm"]["end"], "2026-09-30")
        self.assertEqual(r["ttm"]["rev"], 470)
        self.assertEqual(r["lf"], {"form": "10-Q", "filed": "2026-11-01", "url": "u"})
        self.assertEqual(build.lagging([dict(c, filings=[{"form": "10-Q", "period": "2026-12-31"}])]),
                         {"Q": ["2026-09-30", "2026-12-31"]})
        self.assertEqual(build.lagging([c]), {})


FILING_INSTANCE = b"""<?xml version="1.0"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
 <xbrli:context id="q3"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:context id="q3sub"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier><xbrli:segment>
  <xbrldi:explicitMember dimension="dei:LegalEntityAxis">x:SubsidiaryMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
  <xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:context id="i"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:instant>2026-09-30</xbrli:instant></xbrli:period></xbrli:context>
 <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
 <xbrli:unit id="eps"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator>
  <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
 <us-gaap:Revenues contextRef="q3" unitRef="usd" decimals="-6">9101000000</us-gaap:Revenues>
 <us-gaap:Revenues contextRef="q3sub" unitRef="usd" decimals="-6">7000000000</us-gaap:Revenues>
 <us-gaap:Revenues contextRef="q3" unitRef="usd" decimals="-6">9101000000</us-gaap:Revenues>
 <us-gaap:EarningsPerShareDiluted contextRef="q3" unitRef="eps" decimals="2">1.99</us-gaap:EarningsPerShareDiluted>
 <us-gaap:LongTermDebtNoncurrent contextRef="i" unitRef="usd" decimals="-6">88000000000</us-gaap:LongTermDebtNoncurrent>
 <us-gaap:SomethingNobodyReads contextRef="i" unitRef="usd">1</us-gaap:SomethingNobodyReads>
</xbrli:xbrl>"""


class FilingFacts(unittest.TestCase):
    def test_parent_facts_only(self):
        got = filingfacts.parse_instance(FILING_INSTANCE)
        self.assertEqual(got["Revenues"], {"USD": [["2026-07-01", "2026-09-30", 9101000000]]})
        self.assertEqual(got["EarningsPerShareDiluted"], {"USD/shares": [["2026-07-01", "2026-09-30", 1.99]]})
        self.assertEqual(got["LongTermDebtNoncurrent"]["USD"], [[None, "2026-09-30", 88000000000]])
        self.assertNotIn("SomethingNobodyReads", got)

    def test_missing_filings_merge_and_label(self):
        cf = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [
            {"start": "2026-01-01", "end": "2026-03-31", "val": 8, "accn": "a1", "form": "10-Q", "filed": "2026-05-05"}]}}}}}
        sub = {"filings": {"recent": {
            "form": ["10-Q", "8-K", "10-Q", "10-Q"], "accessionNumber": ["a3", "x", "a2", "a1"],
            "primaryDocument": ["q3.htm", "k.htm", "q2.htm", "q1.htm"],
            "filingDate": ["2026-11-05", "2026-11-04", "2026-08-04", "2026-05-05"],
            "reportDate": ["2026-09-30", "", "2026-06-30", "2026-03-31"], "isXBRL": [1, 0, 1, 1]}}}
        self.assertEqual([f["accession"] for f in filingfacts.missing_filings(cf, sub, 1)], ["a2", "a3"])
        fetched = []
        def fetch(url):
            fetched.append(url)
            if "q2" in url:
                raise type("HTTPError", (Exception,), {"code": 404})()
            return FILING_INSTANCE
        cache = {}
        parsed = filingfacts.collect(1, cf, sub, fetch, cache)
        self.assertEqual([p["accession"] for p in parsed], ["a3"])
        self.assertIn("/data/1/a3/q3_htm.xml", fetched[-1])
        self.assertIn("error", cache["a2"])
        supplied = filingfacts.merge(cf, parsed)
        self.assertEqual(list(supplied), ["2026-09-30"])
        rec = {"quarterly": [{"end": "2026-09-30", "metrics": {"revenue": {"v": 9101000000, "src": "us-gaap:Revenues"},
                                                                "eps_diluted": {"v": None, "why": "not reported"}}}]}
        filingfacts.label(rec, supplied, 1)
        row = rec["quarterly"][0]
        self.assertEqual(row["from_filing"]["accession"], "a3")
        self.assertIn("SEC companyfacts does not include", row["metrics"]["revenue"]["src"])
        self.assertNotIn("src", row["metrics"]["eps_diluted"])
        # the merged facts read like companyfacts
        m = F.extract(cf)["quarterly"][-1]
        self.assertEqual((m["end"], m["metrics"]["revenue"]["v"]), ("2026-09-30", 9101000000))


class Peers(unittest.TestCase):
    def test_sub_industry_then_industry_then_sic(self):
        cs = [company("A", "3674", .1, "Semiconductors", "Semis"), company("B", "3674", .2, "Semiconductors", "Semis"),
              company("C", "3674", .3, "Semiconductors", "Semis"), company("D", "3559", .4, "Semiconductors", "Semis"),
              company("E", "3559", .5, "Semi Equipment", "Semis"),
              company("F", "7372", .6, "App Software", "Software"), company("G", "7372", .6, "Sys Software", "Software"),
              company("H", "7372", .6, "Sys Software", "Software"), company("I", "7372", .6, "Other", "Other"),
              company("J", "2834", .6, "Lonely", "Lonely")]
        g = analysis.peer_groups(cs)
        self.assertEqual((g["A"]["basis"], g["A"]["name"], g["A"]["tickers"]), ("gics_sub_industry", "Semiconductors", ["B", "C", "D"]))
        self.assertEqual((g["E"]["basis"], g["E"]["name"], g["E"]["tickers"]), ("gics_industry", "Semis", ["A", "B", "C", "D"]))
        self.assertEqual([t["peers"] for t in g["E"]["tried"]], [0, 4])
        self.assertEqual((g["F"]["basis"], g["F"]["name"], g["F"]["tickers"]), ("sic4", "SIC 7372", ["G", "H", "I"]))
        self.assertEqual(g["J"]["tickers"], [])
        for t, grp in g.items():
            self.assertNotIn(t, grp["tickers"])

    def test_largest_group_when_none_reaches_three(self):
        cs = [company("A", "1000", .1, "X", "Y"), company("B", "1000", .2, "X", "Y"), company("C", "2000", .3, "Z", "Y")]
        g = analysis.peer_groups(cs)
        self.assertEqual((g["A"]["basis"], g["A"]["tickers"]), ("gics_industry", ["B", "C"]))

    def test_median_and_rank(self):
        cs = {c["ticker"]: c for c in [company("A", "1", .3), company("B", "1", .1), company("C", "1", .3), company("D", "1", .5)]}
        row = next(r for r in analysis.peer_table(cs["A"], ["B", "C", "D"], cs) if r["metric"] == "operating_margin")
        self.assertEqual(row["median"], .3)
        self.assertEqual((row["rank"], row["of"]), (2, 4))
        self.assertEqual(row["peer_count"], 3)


NUM = re.compile(r"-?\$?\d[\d,]*(?:\.\d+)?(?:%|x| billion| million| trillion| points)?")


class Notes(unittest.TestCase):
    def note_for(self, cf, peers=None):
        c = {"ticker": "T", "name": "T", "sic": "3571", **F.extract(cf, "3571")}
        others = peers or []
        everyone = {x["ticker"]: x for x in [c] + others}
        rows = analysis.peer_table(c, [o["ticker"] for o in others], everyone)
        return analysis.research_note(c, rows, {"basis": "sic4", "name": "SIC 3571"})

    def test_four_parts_and_no_repeated_number(self):
        peer = {"ticker": "P", "name": "P", "sic": "3571", **F.extract(standard(oi=(10, 10, 10, 10, 10)).json(), "3571")}
        for cf in (standard().json(), standard(oi=(20, 22, 25, 27, 10)).json(), standard(rev=(100, 110, 120, 130, 120)).json()):
            n = self.note_for(cf, [peer])
            self.assertEqual(set(n), {"changed", "explains", "matters", "question"})
            self.assertEqual(n["question"].count("?"), 1)
            nums = NUM.findall(" ".join(n.values()))
            self.assertEqual(len(nums), len(set(nums)), nums)

    def test_small_gaps_read_as_in_line(self):
        c = {"ticker": "T", "name": "T", "sic": "3571", **F.extract(standard().json(), "3571")}
        om = c["annual"][-1]["metrics"]["operating_margin"]["v"]
        nd = c["annual"][-1]["metrics"]["net_debt_to_ebitda"]["v"]
        rows = [{"metric": "operating_margin", "value": om, "median": om - 0.009, "rank": 2, "of": 5, "peer_count": 4},
                {"metric": "net_debt_to_ebitda", "value": nd, "median": nd + 0.24, "rank": 3, "of": 5, "peer_count": 4}]
        n = analysis.research_note(c, rows, {"basis": "sic4", "name": "SIC 3571"})
        self.assertIn("in line with their median", n["matters"])
        self.assertIn("in line with the peer median", n["matters"])
        rows[0]["median"], rows[1]["median"] = om - 0.02, nd + 0.5
        n = analysis.research_note(c, rows, {"basis": "sic4", "name": "SIC 3571"})
        self.assertIn("above their median", n["matters"])
        self.assertIn("less leverage", n["matters"])

    def test_needs_two_years(self):
        b = Builder()
        b.add("Revenues", [fact(1e9, "2025-12-31", "2025-01-01")])
        self.assertIsNone(self.note_for(b.json()))


class Filings(unittest.TestCase):
    def test_filter_and_links(self):
        sub = {"filings": {"recent": {
            "form": ["10-Q", "8-K", "8-K", "4", "10-K", "10-K"],
            "items": ["", "2.02,9.01", "5.07", "", "", ""],
            "filingDate": ["2026-11-01", "2026-10-28", "2026-09-01", "2026-08-01", "2026-02-01", "2020-02-01"],
            "reportDate": ["2026-09-30", "2026-10-28", "", "", "2025-12-31", "2019-12-31"],
            "accessionNumber": ["0000000001-26-000001", "0000000001-26-000002", "x", "y", "0000000001-26-000003", "z"],
            "primaryDocument": ["q.htm", "ex.htm", "", "", "k.htm", ""],
        }}}
        out = build.filings(sub, 1, today=date(2026, 12, 18))
        self.assertEqual([f["form"] for f in out], ["10-Q", "8-K Item 2.02", "10-K"])
        self.assertEqual(out[0]["url"], "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/q.htm")

    def test_light_check_spots_new_filings_only(self):
        def sub(forms, items, accns):
            n = len(forms)
            return {"filings": {"recent": {"form": forms, "items": items, "filingDate": ["2026-11-0%d" % (i + 1) for i in range(n)],
                                           "reportDate": ["2026-09-30"] * n, "accessionNumber": accns,
                                           "primaryDocument": ["d.htm"] * n}}}
        old = sub(["10-Q"], [""], ["0000000001-26-000001"])
        prev = {"filings": build.filings(old, 1)}
        self.assertFalse(build.has_new_filings(prev, old, 1))
        # an 8-K that is not an earnings release does not trigger a rebuild
        other = sub(["10-Q", "8-K"], ["", "5.07"], ["0000000001-26-000001", "0000000001-26-000002"])
        self.assertFalse(build.has_new_filings(prev, other, 1))
        for form, item in (("10-K", ""), ("10-Q", ""), ("8-K", "2.02,9.01")):
            newer = sub(["10-Q", form], ["", item], ["0000000001-26-000001", "0000000001-26-000009"])
            self.assertTrue(build.has_new_filings(prev, newer, 1), form)

    def test_rivals_file_names_universe_tickers(self):
        rivals = json.loads((ROOT / "site" / "rivals.json").read_text(encoding="utf-8"))
        universe = {line.split(",")[0] for line in (ROOT / "universe.csv").read_text(encoding="utf-8").splitlines()[1:]}
        self.assertTrue(rivals["pairs"])
        for pair in rivals["pairs"]:
            self.assertEqual(len(pair), 2)
            self.assertNotEqual(pair[0], pair[1])
            for t in pair:
                self.assertIn(t, universe)

    def test_former_cik_filings_link_under_old_cik(self):
        new = {"filings": {"recent": {"form": ["10-Q"], "items": [""], "filingDate": ["2026-11-01"], "reportDate": ["2026-09-30"],
                                      "accessionNumber": ["0000000002-26-000001"], "primaryDocument": ["a.htm"]}}}
        old = {"filings": {"recent": {"form": ["10-K"], "items": [""], "filingDate": ["2026-02-01"], "reportDate": ["2025-12-31"],
                                      "accessionNumber": ["0000000001-26-000001"], "primaryDocument": ["b.htm"]}}}
        out = build.filings(build.merge_submissions(old, new, 1), 2, today=date(2026, 12, 18))
        self.assertIn("/data/2/", out[0]["url"])
        self.assertIn("/data/1/", out[1]["url"])

    def test_merge_facts_newer_registrant_wins(self):
        old = standard().json()
        new = Builder().add("RevenueFromContractWithCustomerExcludingAssessedTax",
                            [fact(999e9, "2025-12-31", "2025-01-01", filed="2026-11-01")]).json()
        m = latest_metrics(build.merge_facts(old, new))
        self.assertEqual(m["revenue"]["v"], 999e9)
        self.assertEqual(m["operating_margin"]["v"], 33e9 / 999e9)


class EndToEnd(unittest.TestCase):
    def test_offline_build_and_coverage(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "universe.csv").write_text(
                "Symbol,Security,GICS Sector,GICS Sub-Industry,Headquarters Location,Date added,CIK,Founded\n"
                "AAA,Alpha,Tech,Semiconductors,x,2000-01-01,1,1900\nBBB,Beta,Tech,Semiconductors,x,2000-01-01,2,1900\n"
                "CCC,Gamma Bank,Financials,Regional Banks,x,2000-01-01,3,1900\n")
            sub = lambda sic: {"sic": sic, "sicDescription": "D", "fiscalYearEnd": "1231", "filings": {"recent": {}}}
            (d / "1-facts.json").write_text(json.dumps(standard().json()))
            (d / "1-submissions.json").write_text(json.dumps(sub("3571")))
            (d / "2-facts.json").write_text(json.dumps(standard(oi=(10, 10, 10, 10, 10)).json()))
            (d / "2-submissions.json").write_text(json.dumps(sub("3571")))
            (d / "3-submissions.json").write_text(json.dumps(sub("6022")))
            out = d / "out"
            build.main(["--offline", str(d), "--out", str(out)])
            index = json.loads((out / "index.json").read_text())
            self.assertEqual([c["t"] for c in index], ["AAA", "BBB", "CCC"])
            a = json.loads((out / "companies" / "AAA.json").read_text())
            self.assertEqual(a["peers"]["tickers"], [{"ticker": "BBB", "name": "Beta"}])
            self.assertEqual((a["peers"]["basis"], a["peers"]["name"]), ("gics_sub_industry", "Semiconductors"))
            self.assertEqual(a["gics_industry"], "Semiconductors & Semiconductor Equipment")
            self.assertIsNotNone(a["notes"]["annual"]["revenue"])
            self.assertEqual(set(a["notes"]["annual"]), set(F.METRIC_KEYS))
            self.assertIs(json.loads((out / "companies" / "CCC.json").read_text())["bank"], True)
            s = json.loads((out / "summary.json").read_text())
            self.assertEqual((s["companies"], s["complete"]), (3, 2))
            self.assertEqual((s["non_financial"], s["non_financial_complete"]), (2, 2))
            for f in (out / "companies").iterdir():
                json.loads(f.read_text(), parse_constant=lambda c: self.fail(f"non-finite value in {f.name}"))


class AccuracyPass(unittest.TestCase):
    """Debt: no current-only or zero total when long-term debt is tagged, implied-rate check;
    notes for every metric and view; ranks; EBITDA and ROIC definitions."""

    def debt(self, interest=None, sic="", **tags):
        b = Builder().annual("Revenues", [1e9] * 5)
        if interest is not None:
            b.annual("InterestExpense", [interest] * 5)
        for tag, v in tags.items():
            b.instant(tag, v if isinstance(v, list) else [v] * 5)
        return latest_metrics(b.json(), sic)["total_debt"]

    def test_zero_short_term_never_stands_for_total_debt(self):
        d = self.debt(ShortTermBorrowings=0, UnsecuredLongTermDebt=3.4223e9)   # CME
        self.assertEqual(d["v"], 3.4223e9)
        self.assertIn("UnsecuredLongTermDebt", d["src"])
        d = self.debt(LongTermDebtCurrent=5e8, ConvertibleNotesPayable=2e9)
        self.assertEqual(d["v"], 2e9)

    def test_current_only_quarter_rejected_when_year_end_has_long_term_debt(self):
        b = standard()
        b.add("ShortTermBorrowings", [fact(6e9, "2025-09-30", form="10-Q")])
        b.add("RevenueFromContractWithCustomerExcludingAssessedTax", [fact(3e10, f"2025-{m}", f"2025-{s}", "10-Q") for s, m in
                                  (("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30"))])
        b.add("InterestExpense", [fact(5e8, f"2025-{m}", f"2025-{s}", "10-Q") for s, m in
                                  (("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30"))])
        q = {r["end"]: r["metrics"]["total_debt"] for r in F.extract(b.json())["quarterly"]}
        self.assertIsNone(q["2025-09-30"]["v"])
        self.assertIn("long-term debt is tagged at", q["2025-09-30"]["why"])
        self.assertEqual(q["2025-09-30"]["rejected"], 6e9)

    def test_implied_rate_tries_wider_combinations_then_flags(self):
        # LongTermDebt alone implies 20%; adding the current portion tagged beside it passes.
        d = self.debt(interest=1e9, LongTermDebt=5e9, LongTermDebtCurrent=4e9)
        self.assertEqual(d["v"], 9e9)
        self.assertIn("chosen over us-gaap:LongTermDebt", d["src"])
        self.assertEqual(d["replaced"]["v"], 5e9)
        # nothing passes: kept, with a flag
        d = self.debt(interest=1e9, LongTermDebt=5e9)
        self.assertEqual(d["v"], 5e9)
        self.assertIn("above 12%", d["flag"])
        # at or below 12% stands; lenders are exempt
        self.assertNotIn("flag", self.debt(interest=6e8, LongTermDebt=5e9))
        self.assertNotIn("flag", self.debt(interest=1e9, sic="6211", LongTermDebt=5e9))

    def test_debt_repaid_during_the_year_is_not_flagged(self):
        d = self.debt(interest=1e9, LongTermDebt=[9e9, 9e9, 9e9, 9e9, 1e9])
        self.assertEqual(d["v"], 1e9)
        self.assertNotIn("flag", d)

    def test_optional_override_component(self):
        spec = {"components": [{"label": "A", "tag": "us-gaap:ShortTermBorrowings"},
                               {"label": "B", "tag": "us-gaap:DueToAffiliateNoncurrent", "optional": True}]}
        values = {"ShortTermBorrowings|": {"2025-12-31": 5.0, "2024-12-31": 4.0},
                  "DueToAffiliateNoncurrent|": {"2024-12-31": 1.5}}
        out = overrides.debt_by_end(spec, values)
        self.assertEqual(out["2025-12-31"]["total"], 5.0)
        self.assertEqual(out["2024-12-31"]["total"], 5.5)

    def test_ebitda_and_roic_sources_name_their_definitions(self):
        m = latest_metrics(standard().json())
        self.assertIn("operating income + reported D&A (not company-adjusted)", m["ebitda"]["src"])
        self.assertIn("operating income + reported D&A (not company-adjusted)", m["net_debt_to_ebitda"]["src"])
        self.assertIn("21% US statutory rate", m["roic"]["src"])
        self.assertNotIn("label", m["roic"])
        b = standard()
        b.tags.pop("IncomeTaxExpenseBenefit")
        m = latest_metrics(b.json())
        self.assertEqual(m["roic"]["label"], "21% tax")

    def test_no_rank_when_no_peer_reports(self):
        c = {"ticker": "T", "name": "T", "sic": "3571", **F.extract(standard().json(), "3571")}
        p = {"ticker": "P", "name": "P", "sic": "3571", "annual": [], "quarterly": []}
        rows = {r["metric"]: r for r in analysis.peer_table(c, ["P"], {"T": c, "P": p})}
        self.assertIsNone(rows["revenue"]["rank"])
        self.assertIsNone(rows["revenue"]["of"])

    def test_notes_follow_every_metric_without_repeating_numbers(self):
        c = {"ticker": "T", "name": "T", "sic": "3571", **F.extract(standard().json(), "3571")}
        peer = {"ticker": "P", "name": "P", "sic": "3571", **F.extract(standard(oi=(10, 10, 10, 10, 10)).json(), "3571")}
        rows = analysis.peer_table(c, ["P"], {"T": c, "P": peer})
        notes = analysis.all_notes(c, rows, {"basis": "sic4", "name": "SIC 3571"})
        self.assertEqual(set(notes["annual"]), set(F.METRIC_KEYS))
        for key, n in notes["annual"].items():
            self.assertEqual(set(n), {"changed", "explains", "matters", "question"})
            self.assertEqual(n["question"].count("?"), 1)
            nums = NUM.findall(" ".join(n.values()))
            self.assertEqual(len(nums), len(set(nums)), (key, nums))
        self.assertTrue(notes["annual"]["fcf"]["changed"].startswith("Free cash flow"))
        self.assertTrue(notes["annual"]["gross_margin"]["changed"].startswith("Gross margin"))
        self.assertIn("not company-adjusted", notes["annual"]["net_debt_to_ebitda"]["changed"])


class Batch2(unittest.TestCase):
    """Derived metrics, financial flags, screener rows, 10-K values over mis-tagged 10-Q years."""

    def test_derived_metrics(self):
        b = standard()
        b.annual("WeightedAverageNumberOfDilutedSharesOutstanding", [100, 99, 98, 97, 95], unit="shares")
        m = latest_metrics(b.json())
        self.assertAlmostEqual(m["revenue_growth"]["v"], 150 / 130 - 1)
        self.assertAlmostEqual(m["revenue_cagr_3y"]["v"], (150 / 110) ** (1 / 3) - 1)
        self.assertAlmostEqual(m["net_margin"]["v"], 33 * 0.75 / 150)
        self.assertAlmostEqual(m["fcf_margin"]["v"], (33 * 1.2 - 12) / 150)
        self.assertAlmostEqual(m["capex_to_revenue"]["v"], 12 / 150)
        self.assertAlmostEqual(m["ebitda_margin"]["v"], (33 + 4) / 150)
        self.assertAlmostEqual(m["share_change"]["v"], 95 / 97 - 1)
        self.assertIn("not company-adjusted", m["ebitda_margin"]["src"])
        # banks: EBITDA, capex and FCF margins are not meaningful; net margin and growth apply
        bank = latest_metrics(b.json(), "6021")
        self.assertIn("not meaningful", bank["ebitda_margin"]["why"])
        self.assertIsNotNone(bank["net_margin"]["v"])
        # a loss-making base year makes growth not meaningful
        b2 = standard(rev=(100, 110, 120, 0, 150))
        self.assertIn("not meaningful", latest_metrics(b2.json())["revenue_growth"]["why"])

    def test_ten_q_never_replaces_a_ten_k_full_year(self):
        b = Builder()
        b.add("Revenues", [fact(9.1e9, "2025-12-31", "2025-01-01", "10-K", "2026-02-19"),
                           fact(1.8e9, "2025-12-31", "2025-01-01", "10-Q", "2026-04-23"),
                           fact(7.0e9, "2024-12-31", "2024-01-01", "10-K")])
        self.assertEqual(latest_metrics(b.json())["revenue"]["v"], 9.1e9)

    def test_financial_flags(self):
        c = F.extract(standard(rev=(100, 110, 120, 130, 150), oi=(20, 22, 25, 30, 30)).json())
        flags = analysis.financial_flags(c)["annual"]
        squeeze = next(f for f in flags if f["rule"] == "margin_squeeze")
        self.assertEqual(squeeze["periods"], ["FY Dec 2024", "FY Dec 2025"])
        self.assertEqual([n["label"] for n in squeeze["numbers"]], ["Revenue", "Operating margin"])
        self.assertEqual(squeeze["numbers"][1]["before"], pct_text(30 / 130))
        # steady margins trigger nothing
        self.assertEqual(analysis.financial_flags(F.extract(standard(rev=(100,) * 5, oi=(20,) * 5).json()))["annual"], [])

    def test_coverage_falling_two_periods(self):
        b = standard()
        b.tags["InterestExpense"]["units"]["USD"] = [fact(v * 1e9, f"{y}-12-31", f"{y}-01-01") for y, v in zip(YEARS, (1, 1, 2, 3, 5))]
        rules = [f["rule"] for f in analysis.financial_flags(F.extract(b.json()))["annual"]]
        self.assertIn("coverage_falling", rules)

    def test_screen_row_marks_not_meaningful(self):
        c = {"ticker": "B", "name": "Bank", "sector": "Financials", **F.extract(standard().json(), "6021")}
        r = analysis.screen_row(c)
        self.assertIn("nd", r["nm"])
        self.assertIsNone(r["nd"])
        self.assertIsNotNone(r["g"])


def pct_text(v):
    return analysis.pct(v)


if __name__ == "__main__":
    unittest.main()
