"""Turn one company's SEC companyfacts JSON into annual and quarterly metrics.

Every value records where it came from: the XBRL tag (for example
`us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax`), or the formula and the tags
behind it. A value that the filings do not report, or that fails a check, is stored as
null with the reason, and the page shows "not reported" instead of a guess.
"""
import math
import re
from datetime import date, timedelta

FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"}
ANNUAL_DAYS = (350, 380)
QUARTER_DAYS = (80, 115)  # 16-week fourth quarters run 112 days
ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"}
STATUTORY_TAX = 0.21
YEARS = 5
QUARTERS = 8

# Each metric lists XBRL tag variants in order of preference. The first tag that reports a
# value for the period is used. Revenue takes the larger of its two main tags, because some
# companies report contract revenue alongside a larger total that includes other revenue.
TAGS = {
    "revenue_total": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"],
    "revenue_fallback": [
        "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
        "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "RevenuesNetOfInterestExpense",
        "RegulatedAndUnregulatedOperatingRevenue", "ElectricUtilityRevenue",
        "RealEstateRevenueNet", "OperatingLeasesIncomeStatementLeaseRevenue",
    ],
    "cost_of_revenue": [
        "CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices",
        "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
        "CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization",
    ],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "diluted_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"],
    "eps_diluted": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted",
                    "IncomeLossFromContinuingOperationsPerDilutedShare"],
    "ocf": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
        "PaymentsForCapitalImprovements", "PaymentsToAcquireOtherPropertyPlantAndEquipment",
        "PaymentsToAcquireRealEstate", "PaymentsToAcquireOtherProductiveAssets",
    ],
    "interest_expense": [
        "InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
        "InterestAndDebtExpense", "InterestExpenseBorrowings", "InterestExpenseOperating",
        "InterestExpenseLongTermDebt", "InterestCostsIncurred",
    ],
    "d_and_a": [
        "DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet", "Depreciation",
    ],
    "income_tax": ["IncomeTaxExpenseBenefit"],
    "interest_paid": ["InterestPaidNet", "InterestPaid"],
    "pretax_income": [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
    ],
    "cash": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
    ],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    # Debt: a long-term total including current maturities, or its two halves, plus short-term borrowings.
    "lt_debt_total": [
        "LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        "DebtLongtermAndShorttermCombinedAmount", "UnsecuredLongTermDebt",
        "DebtInstrumentCarryingAmount", "NotesPayable", "LongTermNotesPayable",
    ],
    "lt_debt_noncurrent": [
        "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebtAndFinanceLeaseObligationsNoncurrent", "SeniorLongTermNotes", "LongTermNotesAndLoans",
    ],
    "lt_debt_current": [
        "LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "DebtCurrent", "NotesPayableCurrent",
    ],
    "st_debt": ["ShortTermBorrowings", "CommercialPaper", "OtherShortTermBorrowings", "OtherBorrowings"],
}

MATURITY_TAGS = [
    ("Next 12 months", "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths", 1),
    ("Year 2", "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo", 2),
    ("Year 3", "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree", 3),
    ("Year 4", "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFour", 4),
    ("Year 5", "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive", 5),
    ("After year 5", "LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive", None),
]

# Metrics shown on the page, in order. `kind` sets the format.
METRICS = [
    ("revenue", "Revenue", "usd"),
    ("revenue_growth", "Revenue growth YoY", "pct"),
    ("revenue_cagr_3y", "3-year revenue CAGR", "pct"),
    ("gross_margin", "Gross margin", "pct"),
    ("operating_margin", "Operating margin", "pct"),
    ("ebitda_margin", "EBITDA margin", "pct"),
    ("net_margin", "Net margin", "pct"),
    ("net_income", "Net income", "usd"),
    ("eps_diluted", "Diluted EPS", "eps"),
    ("share_change", "Diluted share count change YoY", "pct"),
    ("ocf", "Operating cash flow", "usd"),
    ("capex", "Capital expenditures", "usd"),
    ("capex_to_revenue", "Capex / revenue", "pct"),
    ("fcf", "Free cash flow", "usd"),
    ("fcf_margin", "FCF margin", "pct"),
    ("total_debt", "Total debt", "usd"),
    ("cash", "Cash and equivalents", "usd"),
    ("interest_expense", "Interest expense", "usd"),
    ("roic", "ROIC", "pct"),
    ("net_debt_to_ebitda", "Net debt / EBITDA", "x"),
    ("interest_coverage", "Interest coverage", "x"),
]
METRIC_KEYS = [m[0] for m in METRICS]
# One-line definitions shown on hover wherever a metric is named.
METRIC_DEFS = {
    "revenue": "Total revenue (sales) for the period, as tagged in the filing.",
    "revenue_growth": "Revenue against the same period a year earlier.",
    "revenue_cagr_3y": "Compound annual growth rate of revenue over three years.",
    "gross_margin": "Gross profit (revenue less cost of revenue) as a share of revenue.",
    "operating_margin": "Operating income as a share of revenue; EBIT margin when no operating income line is filed.",
    "ebitda_margin": "EBITDA (operating income + reported depreciation and amortization) as a share of revenue.",
    "net_margin": "Net income attributable to shareholders as a share of revenue.",
    "net_income": "Net income attributable to the company's shareholders.",
    "eps_diluted": "Net income per share, counting options and convertibles that would add shares.",
    "share_change": "Change in the weighted-average diluted share count against a year earlier; negative means buybacks outpaced issuance.",
    "ocf": "Cash generated by operations (cash flow statement).",
    "capex": "Cash spent on property, plant and equipment.",
    "capex_to_revenue": "Capital expenditures as a share of revenue.",
    "fcf": "Operating cash flow less capital expenditures.",
    "fcf_margin": "Free cash flow as a share of revenue.",
    "total_debt": "Borrowings at period end: long-term debt, current maturities and short-term borrowings; operating leases are excluded, and finance leases count only where the company's own total includes them.",
    "cash": "Cash and cash equivalents at period end.",
    "interest_expense": "Interest expense on borrowings for the period.",
    "roic": "Return on invested capital: operating income after tax over average (total debt + equity - cash).",
    "net_debt_to_ebitda": "Total debt less cash, divided by twelve months of EBITDA; lower means less leverage.",
    "interest_coverage": "Operating income divided by interest expense; how many times earnings cover interest.",
}
# Metrics added in batch 2, derived from the others; "complete for its industry" still counts
# only the original fourteen (CORE_KEYS), so the coverage measure stays comparable.
DERIVED_KEYS = ["revenue_growth", "revenue_cagr_3y", "ebitda_margin", "net_margin", "share_change",
                "capex_to_revenue", "fcf_margin"]
CORE_KEYS = [k for k in METRIC_KEYS if k not in DERIVED_KEYS]
# Quarterly values of these use the trailing four quarters.
TTM_METRICS = ["revenue_cagr_3y", "ebitda_margin", "roic", "net_debt_to_ebitda", "interest_coverage"]
EBITDA_DEF = "operating income + reported D&A (not company-adjusted)"
# Definitions shown with a metric wherever it appears.
METRIC_HINTS = {"net_debt_to_ebitda": "EBITDA = " + EBITDA_DEF, "ebitda_margin": "EBITDA = " + EBITDA_DEF}
EXTRA_KEYS = ["gross_profit", "operating_income", "ebitda", "net_debt", "d_and_a", "tax_rate", "diluted_shares"]

NOT_REPORTED = "not reported"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def days(start, end):
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def ok(v, src):
    return {"v": v, "src": src}


def missing(why=NOT_REPORTED, src=None):
    out = {"v": None, "why": why}
    if src:
        out["src"] = src
    return out


class Facts:
    """Index of one company's us-gaap facts by tag, keeping the latest filing of each period."""

    def __init__(self, companyfacts, debt_override=None):
        self.raw = companyfacts.get("facts", {}).get("us-gaap", {})
        self.year_ends = set()
        self.debt_override = debt_override or {}  # end -> {"total", "finance", "src", "parts"}
        self.durations = {}   # tag -> {(start, end): val}
        self.instants = {}    # tag -> {end: val}
        self.annual_keys = {}  # tag -> periods filed in an annual report
        self.issues = {}       # (tag, end) -> reason a value was withheld
        self.filed = {}        # tag -> {(start, end): filing date of the value kept}
        self.history = {}      # tag -> {(start, end): [(filed, value), ...]} every filing's value
        self.restated = set()  # (tag, end) quarters derived from figures as filed before a restatement
        self.sic = ""
        self.plan = {}         # metric name -> tag (or revenue method) chosen once for the company
        self.compatible = {}   # metric name -> other tags that carry the same line
        self.standin = {}      # metric name -> {tag: label}: close partial lines allowed in quarters

    def _load(self, tag):
        if tag in self.durations:
            return
        if "+" in tag:  # a combination of tags: their sum wherever every part is reported
            parts = tag.split("+")
            for t in parts:
                self._load(t)
            common = lambda store: set.intersection(*(set(store[t]) for t in parts))
            self.durations[tag] = {k: sum(self.durations[t][k] for t in parts) for k in common(self.durations)}
            self.instants[tag] = {k: sum(self.instants[t][k] for t in parts) for k in common(self.instants)}
            self.filed[tag] = {k: max(self.filed[t].get(k, "") for t in parts) for k in self.durations[tag]}
            self.history[tag] = {}
            self.annual_keys[tag] = set.intersection(*(self.annual_keys[t] for t in parts))
            return
        units = self.raw.get(tag, {}).get("units", {})
        unit = next((u for u in ("USD", "USD/shares", "shares") if u in units), None)
        dur, inst, filed, annual_keys, history, rank_of_key = {}, {}, {}, set(), {}, {}
        for e in units.get(unit, []) if unit else []:
            if e.get("form") not in FORMS or not finite(e.get("val")) or not e.get("end"):
                continue
            key = (e.get("start"), e["end"])
            if e.get("start"):
                history.setdefault(key, []).append((e.get("filed", ""), e["val"]))
            if e["form"] in ANNUAL_FORMS:
                annual_keys.add(key)
            # Latest filing wins, except that a 10-Q never replaces a 10-K's value for a full
            # year (Comfort Systems' Q1 2026 10-Q tags its Q1 2025 revenue with a full-year 2025 context).
            rank = (bool(e.get("start")) and e["form"] in ANNUAL_FORMS and days(e["start"], e["end"]) >= ANNUAL_DAYS[0],
                    e.get("filed", ""))
            if key in filed and rank_of_key[key] > rank:
                continue
            rank_of_key[key] = rank
            filed[key] = e.get("filed", "")
            if e.get("start"):
                dur[key] = e["val"]
            else:
                inst[e["end"]] = e["val"]
        if tag in SCALE_TAGS:
            restore_lost_year(dur, annual_keys, filed, history)
        self.durations[tag] = dur
        self.filed[tag] = filed
        self.history[tag] = {k: sorted(v) for k, v in history.items()}
        self.instants[tag] = inst
        self.annual_keys[tag] = annual_keys

    def has(self, tag):
        return all(t in self.raw for t in tag.split("+"))

    def annual(self, tag, end):
        self._load(tag)
        for (s, e), v in self.durations[tag].items():
            if e == end and ANNUAL_DAYS[0] <= days(s, e) <= ANNUAL_DAYS[1]:
                return v
        return None

    def annual_sum(self, tag, end):
        """(value, note): the annual value, or the sum of four reported quarters that run
        back-to-back and end at `end` when the year itself is not tagged."""
        v = self.annual(tag, end)
        if v is not None:
            return v, None
        quarters = {e: (s, v) for (s, e), v in self.durations[tag].items()
                    if QUARTER_DAYS[0] <= days(s, e) <= QUARTER_DAYS[1]}
        total, cursor = 0, end
        for _ in range(4):
            if cursor not in quarters:
                return None, None
            s, v = quarters[cursor]
            total += v
            cursor = date.fromordinal(date.fromisoformat(s).toordinal() - 1).isoformat()
        if not ANNUAL_DAYS[0] <= days(cursor, end) - 1 <= ANNUAL_DAYS[1]:
            return None, None
        return total, "sum of four reported quarters"

    def ttm(self, tag, end):
        """(value, note): twelve months to `end`. A fiscal year's own value at a year-end;
        otherwise the last fiscal year plus this year-to-date less the same year-to-date a year
        earlier (how cash flows, filed only year-to-date, add up); failing that, four quarters."""
        self._load(tag)
        periods = self.durations[tag]
        v = self.annual(tag, end)
        if v is not None:
            return v, None
        fy = max((e for e in self.year_ends if e < end and days(e, end) <= 380), default=None)
        if fy is not None and self.annual(tag, fy) is not None:
            start = (date.fromisoformat(fy) + timedelta(days=1)).isoformat()
            ytd = periods.get((start, end))
            prior_fy = max((e for e in self.year_ends if e < fy and 330 <= days(e, fy) <= 400), default=None)
            ytd0 = None
            if prior_fy and ytd is not None:
                start0 = (date.fromisoformat(prior_fy) + timedelta(days=1)).isoformat()
                ytd0 = next((val for (s, e), val in periods.items()
                             if s == start0 and abs(days(e, end) - 364) <= 7), None)
            if ytd is not None and ytd0 is not None:
                return self.annual(tag, fy) + ytd - ytd0, f"fiscal year to {fy} plus year-to-date less the prior year-to-date"
        quarters = []
        cursor = end
        for _ in range(4):
            q, _note = self.quarter(tag, cursor)
            if q is None:
                return None, None
            quarters.append(q)
            prev = max((e for (s, e) in periods if e < cursor and 75 <= days(e, cursor) <= 105), default=None)
            if prev is None and len(quarters) < 4:
                prev = next((e for e in self.year_ends if 75 <= days(e, cursor) <= 105), None)
            if prev is None and len(quarters) < 4:
                return None, None
            cursor = prev
        return sum(quarters), "sum of the last four quarters"

    def ytd(self, tag, start, end, slack=0):
        """(value, None) for the period from `start` to `end` (end within `slack` days)."""
        self._load(tag)
        v = next((val for (s, e), val in self.durations[tag].items()
                  if s == start and abs((date.fromisoformat(e) - date.fromisoformat(end)).days) <= slack), None)
        return v, None

    def quarter(self, tag, end, allow_derived=True):
        """Three-month value ending at `end`, as (value, derived_from) or (None, None).

        When only year-to-date values are filed (as for cash flows), the quarter is the
        year-to-date value less the year-to-date value that ended one quarter earlier.

        Some 10-Ks tag the full-year amount with a three-month context (L3Harris, NiSource,
        Tractor Supply). A three-month value equal to the full-year value for the same end is
        treated as that error: the quarter is derived from the annual value instead, or left
        "not reported" with the reason in `self.issues` when it cannot be derived (EPS)."""
        self._load(tag)
        periods = self.durations[tag]
        direct = next(((s, e) for (s, e) in periods if e == end and QUARTER_DAYS[0] <= days(s, e) <= QUARTER_DAYS[1]), None)
        if direct:
            v = periods[direct]
            year = next((periods[(s, e)] for (s, e) in periods
                         if e == end and ANNUAL_DAYS[0] <= days(s, e) <= ANNUAL_DAYS[1]), None)
            if year is None or v != year or v == 0:
                return v, None
            got = self._derive_quarter(tag, end) if allow_derived else (None, None)
            if got[0] is not None and got[0] != 0:
                return got[0], got[1] + "; the filed three-month figure repeats the full year"
            if got[0] == 0:
                return v, None  # the other three quarters really sum to zero
            self.issues.setdefault((tag, end), REPEATS_YEAR)
            return None, None
        if not allow_derived:
            return None, None
        return self._derive_quarter(tag, end)

    def as_filed(self, tag, key, when):
        """The value of `key` as it stood on date `when` (the latest filing on or before it)."""
        vals = [v for f, v in self.history[tag].get(key, []) if f <= when]
        return vals[-1] if vals else None

    def prior_year_moved(self, key, when, tag=None):
        """True when the filing of date `when` restated the same span a year earlier, so that
        filing reports on a new basis (Occidental's 10-K after the OxyChem sale)."""
        s, e = key
        shift = lambda d: (date.fromisoformat(d) - timedelta(days=364)).isoformat()
        for t in [tag] if tag else [self._current]:
            for (s2, e2), versions in self.history[t].items():
                if abs(days(shift(s), s2)) > 8 or abs(days(shift(e), e2)) > 8:
                    continue
                prev = [v for f, v in versions if f < when]
                now = [v for f, v in versions if f == when]
                if prev and now and abs(now[-1] - prev[-1]) > BASIS_MOVE * max(abs(prev[-1]), 1):
                    return True
        return False

    def _derive_quarter(self, tag, end):
        """Year (or year-to-date) less the earlier year-to-date, or less the three quarters.

        Both sides must be on one reporting basis. The figures subtracted are taken as they stood
        when the larger figure was filed. If they were restated later (a spin-off or divestiture
        moved results to discontinued operations: Aptiv, IFF), the quarter uses the earlier,
        matching figures and is flagged in `self.restated`; if no matching figure was on file,
        the quarter is withheld as not comparable."""
        periods = self.durations[tag]
        self._current = tag

        def matched(minuend, keys):
            """(minuend value, subtrahend values, pre_restatement) on one reporting basis, or
            (None, None, False) when no matching set is on file."""
            fm, vm = self.filed[tag].get(minuend, ""), periods[minuend]
            asof = [self.as_filed(tag, k, fm) for k in keys]
            latest = [periods[k] for k in keys]
            same = lambda xs, ys: all(differs(x, y) is False for x, y in zip(xs, ys))
            versions = [[v for _, v in self.history[tag].get(k, [])] for k in keys]
            stable = all(not any(differs(v, vs[0]) for v in vs) for vs in versions)
            if stable or (None not in asof and same(asof, latest)):
                # The subtrahends stood unchanged. Was the minuend itself restated later?
                hist = self.history[tag].get(minuend, [])
                changed = [f for (f, v), (_, p) in zip(hist[1:], hist) if differs(v, p)]
                if not changed:
                    if self.prior_year_moved(minuend, fm) and not all(
                            self.prior_year_moved(k, self.filed[tag].get(k, "")) for k in keys):
                        return None, None, False   # the minuend's filing moved to a new basis; the rest did not
                    return vm, latest, False
                if min(self.filed[tag].get(k, "") for k in keys) >= changed[-1] or None in asof:
                    return vm, latest, False     # the subtrahends were filed on the new basis too
                first = [v for f, v in hist if f < changed[0]]
                when = max(f for f, v in hist if f < changed[0])
                old = [self.as_filed(tag, k, when) for k in keys]
                if None in old:
                    return None, None, False
                return first[-1], old, True      # the figures as first filed, one basis
            # The subtrahends were restated after the minuend was filed (a spin-off or sale).
            if self.prior_year_moved(minuend, fm):
                return vm, latest, False         # the minuend's filing was already on the new basis
            if None not in asof:
                return vm, asof, True
            return None, None, False

        def done(value, note, restated):
            if restated:
                self.restated.add((tag, end))
                note += "; both figures as filed before a later restatement, so not comparable with restated quarters"
            return value, note

        for (s, e), v in periods.items():
            if e != end or days(s, e) <= QUARTER_DAYS[1]:
                continue
            for (s2, e2) in periods:
                if s2 == s and e2 < end and QUARTER_DAYS[0] <= days(e2, end) - 1 <= QUARTER_DAYS[1]:
                    span = "annual" if days(s, e) >= ANNUAL_DAYS[0] else "year-to-date"
                    v, vals, restated = matched((s, e), [(s2, e2)])
                    if vals is None:
                        self.issues[(tag, end)] = NOT_COMPARABLE
                        return None, None
                    return done(v - vals[0], f"{span} value less year-to-date value one quarter earlier", restated)
        for (s, e), v in periods.items():
            if e != end or days(s, e) < ANNUAL_DAYS[0]:
                continue
            keys = [(s2, e2) for (s2, e2) in periods
                    if s <= s2 and e2 < end and QUARTER_DAYS[0] <= days(s2, e2) <= QUARTER_DAYS[1]]
            if len(keys) == 3:
                v, vals, restated = matched((s, e), keys)
                if vals is None:
                    self.issues[(tag, end)] = NOT_COMPARABLE
                    return None, None
                return done(v - sum(vals), "annual value less the three reported quarters", restated)
        return None, None

    def instant(self, tag, end):
        self._load(tag)
        return self.instants[tag].get(end)

    def annual_ends(self, tags):
        ends = set()
        for tag in tags:
            self._load(tag)
            for (s, e) in self.annual_keys[tag]:
                if s and ANNUAL_DAYS[0] <= days(s, e) <= ANNUAL_DAYS[1]:
                    ends.add(e)
        return thin(sorted(ends), 300)

    def quarter_ends(self, tags):
        ends = set()
        for tag in tags:
            self._load(tag)
            for (s, e) in self.durations[tag]:
                if QUARTER_DAYS[0] <= days(s, e) <= ANNUAL_DAYS[1]:
                    ends.add(e)
        return thin(sorted(ends), 75)


DEBT_BELOW_INTEREST = "failed check (total debt is below one year of interest expense, so a debt line is probably missing; check the balance sheet)"
MAX_IMPLIED_RATE = 0.12
NEARBY_DAYS = 400


def current_only_reason(when, value):
    return (f"failed check (only short-term or current debt is tagged at this date, while {fmt_usd(value)} of "
            f"long-term debt is tagged at {when}, so the long-term line is missing here; check the balance sheet)")


def fmt_usd(v, places=1):
    sign = "-" if v < 0 else ""
    for div, unit in ((1e9, "B"), (1e6, "M")):
        if abs(v) >= div:
            return f"{sign}${abs(v) / div:.{places}f}{unit}"
    return f"{sign}${abs(v):,.0f}"
def restore_lost_year(dur, annual_keys, filed, history):
    """A 10-K that tags the full-year amount with a three-month context can leave companyfacts
    with no full-year fact at all, because the SEC keeps one fact per calendar frame (L3Harris
    revenue and cost of sales for fiscal 2025). When a 10-K three-month value is at least 1.2
    times the nine-month value that ends the day before (days() counts both ends), it is the full year: it is restored as
    the annual value, and the quarter is then derived as annual less nine months."""
    for (s, e), v in list(dur.items()):
        if (s, e) not in annual_keys or not QUARTER_DAYS[0] <= days(s, e) <= QUARTER_DAYS[1]:
            continue
        if any(e2 == e and ANNUAL_DAYS[0] <= days(s2, e2) <= ANNUAL_DAYS[1] for (s2, e2) in dur):
            continue
        for (s9, e9), v9 in list(dur.items()):
            if days(e9, s) == 2 and 235 <= days(s9, e9) <= 300 and v9 > 0 and v >= 1.2 * v9:
                dur[(s9, e)] = v
                annual_keys.add((s9, e))
                filed[(s9, e)] = filed.get((s, e), "")
                history[(s9, e)] = [(filed[(s9, e)], v)]
                break


BASIS_MOVE = 0.03   # a prior-year comparative restated by more than 3%: a new reporting basis


def differs(a, b):
    """More than 0.5% apart: a restatement rather than rounding."""
    return abs(a - b) > 0.005 * max(abs(a), abs(b), 1)


NOT_COMPARABLE = "not comparable after restatement (no full-year and year-to-date figures on one basis are on file)"
REPEATS_YEAR = "not reported (the filing tags the full-year figure as this quarter, and the quarter cannot be derived)"


def thin(ends, gap):
    """Drop period ends closer than `gap` days to the next one (transition periods)."""
    out = []
    for e in ends:
        if out and days(out[-1], e) < gap:
            out[-1] = e
        else:
            out.append(e)
    return out


SPINE_TAGS = TAGS["revenue_total"] + TAGS["revenue_fallback"][:3] + ["NetIncomeLoss", "ProfitLoss"] + TAGS["ocf"]


def pick(facts, names, getter):
    """Value of a metric for one period: the company's planned tag for that metric (one tag per
    company per metric, the same for annual, quarterly and TTM values), or a tag the company
    switched to for this period. Without a plan, the first tag in `names` with a value.
    Returns (value, src)."""
    for name in names:
        planned = facts.plan.get(name) if facts is not None else None
        if planned:
            return pick_planned(facts, name, getter)
        for tag in TAGS[name]:
            got = getter(tag)
            if got is not None and got[0] is not None:
                return got[0], tag_src(tag, got[1])
    return None, None


def pick_planned(facts, name, getter):
    planned = facts.plan[name]
    got = getter(planned)
    if got is not None and got[0] is not None and sign_ok(name, planned, got[0]):
        return value_src(name, planned, got)
    for tag in facts.compatible.get(name, []):
        got = getter(tag)
        if got is not None and got[0] is not None and sign_ok(name, tag, got[0]):
            v, src = value_src(name, tag, got)
            return v, src + f"; the company tagged this period as {plain(tag)} rather than {plain(planned)}"
    for tag, label in facts.standin.get(name, {}).items():
        got = getter(tag)
        if got is not None and got[0] is not None and sign_ok(name, tag, got[0]):
            v, src = value_src(name, tag, got)
            return v, src + f" [{label}]"
    return None, None


STANDIN_DEPRECIATION = 0.05   # depreciation within 5% of total D&A in the annual figures
STANDIN_NET_INTEREST = 0.10   # interest income under 10% of interest expense in the annual figures
STANDIN_LABELS = {"d_and_a": "depreciation only", "interest_expense": "net interest"}


def standins(facts, name, planned):
    """Partial lines close enough to stand in for the planned tag in periods it does not cover,
    judged on every fiscal year where both are filed (at least one)."""
    out = {}
    facts._load(planned)
    years = {k: v for k, v in facts.durations[planned].items() if k in facts.annual_keys[planned]
             and ANNUAL_DAYS[0] <= days(*k) <= ANNUAL_DAYS[1] and v > 0}
    if name == "d_and_a" and planned != "Depreciation" and facts.has("Depreciation"):
        facts._load("Depreciation")
        dep = facts.durations["Depreciation"]
        both = [k for k in years if k in dep]
        if both and all(abs(years[k] - dep[k]) <= STANDIN_DEPRECIATION * years[k] for k in both):
            out["Depreciation"] = "depreciation only"
    if name == "interest_expense" and planned not in NET_INTEREST_TAGS:
        for tag in NET_INTEREST_TAGS:
            if not facts.has(tag):
                continue
            facts._load(tag)
            net = facts.durations[tag]
            both = [k for k in years if k in net]
            # interest income = gross interest expense + net interest (negative when an expense)
            if both and all(net[k] < 0 and years[k] + net[k] < STANDIN_NET_INTEREST * years[k] for k in both):
                out[tag] = "net interest"
                break
    return out


def plain(tag):
    return " + ".join(tag.split("+"))


def sign_ok(name, tag, v):
    if name != "interest_expense":
        return True
    return v < 0 if tag in NET_INTEREST_TAGS else v >= 0


def value_src(name, tag, got):
    if name == "interest_expense" and tag in NET_INTEREST_TAGS:
        return -got[0], tag_src(tag, got[1]) + " (net interest expense: interest income already deducted)"
    return got[0], tag_src(tag, got[1])


# Metrics whose tag is chosen once per company (flows; balances keep their own rules).
PLANNED = ("cost_of_revenue", "gross_profit", "operating_income", "net_income", "ocf", "capex", "d_and_a",
           "income_tax", "pretax_income", "interest_paid", "interest_expense", "eps_diluted", "diluted_shares")
SAME_LINE = 0.02


# Tag combinations that can stand for a single tag, if the filings show they are the same line:
# Alliant Energy files total capital spending as PaymentsToAcquirePropertyPlantAndEquipment in
# 10-Qs but as its two parts in the 10-K.
BANK_REVENUE = "InterestIncomeExpenseNet+NoninterestIncome"
LANDLORD_REVENUE = "RevenueFromContractWithCustomerExcludingAssessedTax+OperatingLeaseLeaseIncome"
COMBOS = {"capex": ["PaymentsToAcquireOtherPropertyPlantAndEquipment+PaymentsToAcquireOtherProductiveAssets"],
          "revenue": [BANK_REVENUE, LANDLORD_REVENUE]}


def candidates(name):
    if name == "capex":
        return TAGS["capex"] + COMBOS["capex"]
    if name == "interest_expense":
        return TAGS["interest_expense"] + NET_INTEREST_TAGS
    if name == "revenue":
        return TAGS["revenue_total"] + TAGS["revenue_fallback"] + COMBOS["revenue"]
    return TAGS[name]


VOLATILE = ("net_income", "operating_income", "pretax_income", "income_tax")


def same_line(facts, a, b, name=""):
    """True when tags a and b carry the same line for this company: equal (within 2%) in every
    period both report (the latest four), or, if they never overlap, a switch from one to the
    other with yearly rates within a factor of two."""
    facts._load(a), facts._load(b)
    flip = lambda t, d: {k: -v for k, v in d.items()} if t in NET_INTEREST_TAGS else d  # net interest is negative
    da, db = flip(a, facts.durations[a]), flip(b, facts.durations[b])
    both = sorted(set(da) & set(db), key=lambda k: k[1])[-4:]
    if both:
        return all(abs(da[k] - db[k]) <= SAME_LINE * max(abs(da[k]), abs(db[k]), 1) for k in both)
    if not da or not db:
        ia, ib = facts.instants.get(a, {}), facts.instants.get(b, {})
        return not da and not db and bool(ia) and bool(ib)
    def rate(d):  # median daily rate over the latest four periods
        recent = sorted(d.items(), key=lambda kv: kv[0][1])[-4:]
        vals = sorted(v / days(s, e) for (s, e), v in recent)
        return vals[len(vals) // 2]
    if name in VOLATILE:
        return True  # earnings swing in sign and size; a tag used in other periods is a switch
    ra, rb = rate(da), rate(db)
    if ra == 0 or rb == 0 or (ra > 0) != (rb > 0):
        return False
    return 0.5 <= ra / rb <= 2


def make_plan(facts, annual_ends, quarter_ends):
    """One tag per metric for the company, used for every annual, quarterly and TTM value: the
    first tag, in priority order, that (alone or with tags the filings show carry the same line)
    has a value in the latest 10-K (the latest quarter if there is no annual figure). Other tags
    are used only for periods where the company switched to one of those same-line tags."""
    facts.plan, facts.compatible = {}, {}
    ends = [lambda tag, e=e: (facts.annual(tag, e), None) for e in reversed(annual_ends)] + \
           [lambda tag, e=e: facts.quarter(tag, e) for e in reversed(quarter_ends)]
    for name in PLANNED:
        tags = [t for t in candidates(name) if facts.has(t)]
        if not tags:
            continue
        same = {t: [u for u in tags if u != t and same_line(facts, t, u, name)] for t in tags}
        for getter in ends:
            has = lambda u: (g := getter(u)) is not None and g[0] is not None and sign_ok(name, u, g[0])
            chosen = next((t for t in tags if t in TAGS.get(name, []) + NET_INTEREST_TAGS and any(has(u) for u in [t] + same[t])), None)
            if chosen:
                # The plan is the tag the latest 10-K itself uses; the rest of its line are the
                # tags the company used for the same line in other periods.
                used = next(u for u in [chosen] + same[chosen] if has(u))
                facts.plan[name] = used
                line = [chosen] + same[chosen] + same[used]
                facts.compatible[name] = [u for i, u in enumerate(line) if u != used and u not in line[:i]]
                if name in STANDIN_LABELS:
                    facts.standin[name] = {t: l for t, l in standins(facts, name, used).items() if t not in line}
                break
    for getter in ends:
        method = revenue_method(facts, getter)
        if method:
            method = {"bank": BANK_REVENUE, "landlord": LANDLORD_REVENUE}.get(method, method)
            facts.plan["revenue"] = method
            facts.compatible["revenue"] = [t for t in candidates("revenue") if t != method and facts.has(t)
                                           and same_line(facts, method, t)]
            break


def tag_src(tag, derived=None):
    return " + ".join(f"us-gaap:{t}" for t in tag.split("+")) + (f" ({derived})" if derived else "")


def revenue_method(facts, getter):
    """How revenue is measured for one period: a tag, "landlord" (contract revenue + rental
    income) or "bank" (net interest income + noninterest income)."""
    found = []
    for tag in TAGS["revenue_total"]:
        got = getter(tag)
        if got is not None and got[0] is not None:
            found.append((got[0], tag))
    lease = getter("OperatingLeaseLeaseIncome")
    rfcc = getter("RevenueFromContractWithCustomerExcludingAssessedTax")
    revs = getter("Revenues")
    if (lease and lease[0] is not None and rfcc and rfcc[0] is not None and lease[0] > rfcc[0]
            and not (revs and revs[0] is not None)):
        return "landlord"
    nii, fee = getter("InterestIncomeExpenseNet"), getter("NoninterestIncome")
    bank = nii and fee and nii[0] is not None and fee[0] is not None
    if bank and str(facts.sic)[:2] in ("60", "61", "62") and not found:
        return "bank"  # a bank's contract-revenue tags hold only part of its revenue (Regions)
    if found:
        return max(found)[1]
    for tag in TAGS["revenue_fallback"]:
        got = getter(tag)
        if got is not None and got[0] is not None:
            return tag
    return "bank" if bank else None


def pick_revenue(facts, getter):
    method = facts.plan.get("revenue") or revenue_method(facts, getter)
    method = {BANK_REVENUE: "bank", LANDLORD_REVENUE: "landlord"}.get(method, method)
    if method == "landlord":
        lease = getter("OperatingLeaseLeaseIncome")
        rfcc = getter("RevenueFromContractWithCustomerExcludingAssessedTax")
        if lease and lease[0] is not None and rfcc and rfcc[0] is not None:
            return rfcc[0] + lease[0], (f"{tag_src('RevenueFromContractWithCustomerExcludingAssessedTax', rfcc[1])} + "
                                        f"{tag_src('OperatingLeaseLeaseIncome', lease[1])} (rental income)")
        return compatible_revenue(facts, getter, LANDLORD_REVENUE)
    if method == "bank":
        nii, fee = getter("InterestIncomeExpenseNet"), getter("NoninterestIncome")
        if nii and fee and nii[0] is not None and fee[0] is not None:
            return nii[0] + fee[0], (f"{tag_src('InterestIncomeExpenseNet', nii[1])} + "
                                     f"{tag_src('NoninterestIncome', fee[1])}")
        return compatible_revenue(facts, getter, BANK_REVENUE)
    if method is None:
        return None, None
    got = getter(method)
    if got is not None and got[0] is not None:
        return got[0], tag_src(method, got[1])
    return compatible_revenue(facts, getter, method)


def compatible_revenue(facts, getter, method):
    for tag in facts.compatible.get("revenue", []):
        if tag in (BANK_REVENUE, LANDLORD_REVENUE):
            parts = [getter(t) for t in tag.split("+")]
            if all(p is not None and p[0] is not None for p in parts):
                return sum(p[0] for p in parts), " + ".join(tag_src(t, p[1]) for t, p in zip(tag.split("+"), parts)) + \
                    f"; the company tagged this period as {plain(tag)} rather than {plain(method)}"
            continue
        got = getter(tag)
        if got is not None and got[0] is not None:
            return got[0], tag_src(tag, got[1]) + f"; the company tagged this period as {plain(tag)} rather than {plain(method)}"
    return None, None


def flows(facts, getter):
    """Income-statement and cash-flow values for one period. Returns name -> (value, src)."""
    out = {"revenue": pick_revenue(facts, getter)}
    for name in ("cost_of_revenue", "gross_profit", "operating_income", "net_income", "ocf",
                 "capex", "d_and_a", "income_tax", "pretax_income", "interest_paid"):
        out[name] = pick(facts, [name], getter)
    out["interest_expense"] = pick_interest(getter, facts)
    return out


NET_INTEREST_TAGS = ["InterestIncomeExpenseNonoperatingNet", "InterestIncomeExpenseNet"]


def pick_interest(getter, facts=None):
    """Gross interest expense, skipping a tag whose value has the wrong sign. Otherwise net
    interest expense (interest income less interest expense), when the net figure is an expense.
    With a plan, the company's planned tag."""
    if facts is not None and facts.plan.get("interest_expense"):
        return pick_planned(facts, "interest_expense", getter)
    for tag in TAGS["interest_expense"]:
        got = getter(tag)
        if got is not None and got[0] is not None and got[0] >= 0:
            return got[0], tag_src(tag, got[1])
    for tag in NET_INTEREST_TAGS:
        got = getter(tag)
        if got is not None and got[0] is not None and got[0] < 0:
            return -got[0], tag_src(tag, got[1]) + " (net interest expense: interest income already deducted)"
    return None, None


def interest_reason(facts, end):
    """Why interest expense is missing, from the tags the company files."""
    has = lambda tag: facts.has(tag)
    gross = [t for t in TAGS["interest_expense"] if has(t)]
    if gross:
        for t in gross:
            facts._load(t)
        last = max((e for t in gross for (_, e) in facts.durations[t]), default=None)
        if last and days(last, end) > 400:
            return f"not reported (the company stopped tagging interest expense separately after {MONTHS[int(last[5:7]) - 1]} {last[:4]})"
        if any(v < 0 for t in gross for (_, e), v in facts.durations[t].items() if e == end):
            return "not reported (the interest expense tag has the wrong sign for this period)"
        return "not reported (no interest expense is tagged for this period)"
    if any(has(t) for t in NET_INTEREST_TAGS):
        return "not reported (only net interest income is tagged, and interest income exceeds expense)"
    if has("InterestPaidNet") or has("InterestPaid"):
        return "not reported (only cash interest paid is tagged, not interest expense)"
    return "not reported (interest expense is not tagged separately)"


def debt_reason(facts):
    if any(facts.has(t) for t in ("FinanceLeaseLiability", "FinanceLeaseLiabilityNoncurrent")):
        return "not reported (no debt line found in SEC data, only finance lease liabilities; check the balance sheet)"
    return "not reported (no debt line found in SEC data; check the balance sheet)"


def eps(facts, getter):
    return pick(facts, ["eps_diluted"], getter)


def balances(facts, end):
    """Balance-sheet values at `end`. Returns name -> (value, src)."""
    get = lambda tag: (facts.instant(tag, end), None)
    out = {"cash": pick(facts, ["cash"], get), "equity": pick(facts, ["equity"], get)}
    v, src, parts = total_debt(get)
    out["total_debt"] = (v, src)
    out["finance_debt"], out["debt_parts"], out["debt_components"] = 0, None, parts
    o = facts.debt_override.get(end)
    if o:
        out["total_debt"] = (o["total"], o["src"])
        out["finance_debt"], out["debt_parts"], out["debt_components"] = o["finance"], o["parts"], None
    return out


# Current portions that match each noncurrent tag's scope.
DEBT_PAIRS = {
    "LongTermDebtNoncurrent": "LongTermDebtCurrent",
    "LongTermDebtAndCapitalLeaseObligations": "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "LongTermDebtAndFinanceLeaseObligationsNoncurrent": "LongTermDebtAndFinanceLeaseObligationsCurrent",
    "LongTermNotesAndLoans": "NotesPayableCurrent",
}
# Totals that already include short-term borrowings.
ALL_DEBT_TOTALS = ["DebtLongtermAndShorttermCombinedAmount", "DebtAndCapitalLeaseObligations"]
# Tags that carry long-term debt (alone or within a total).
# Convertible notes count even when current: a whole issue due within a year is all the debt.
OTHER_DEBT_TAGS = ("ConvertibleNotesPayable", "ConvertibleDebtNoncurrent", "ConvertibleLongTermNotesPayable",
                   "ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent", "SeniorNotes", "UnsecuredDebt", "SecuredDebt", "SubordinatedDebt")
LONG_TERM_TAGS = set(TAGS["lt_debt_total"] + TAGS["lt_debt_noncurrent"] + ALL_DEBT_TOTALS) | set(OTHER_DEBT_TAGS)


# Instrument-level tags: often the principal (face) amount rather than the carrying value, or
# (LongTermNotesPayable) the noncurrent part in some years and the total in others, so
# they are used only when no balance-sheet total is at least half as large (PulteGroup, Host).
REPORTED_TOTAL_SHARE = 0.8
STRICT_SHORT_TERM = ("ShortTermBorrowings", "CommercialPaper", "OtherShortTermBorrowings")
SECONDARY_DEBT = ("DebtInstrumentCarryingAmount", "NotesPayable", "LongTermNotesPayable")


def debt_candidates(get):
    """Every way the filing's tags add up to total debt, each internally free of double counting,
    as (primary, secondary) lists."""
    val = lambda tag: get(tag)[0]
    close = lambda a, b: abs(a - b) <= 0.001 * max(abs(a), abs(b), 1)
    st = next(([(t, val(t))] for t in TAGS["st_debt"] if val(t) is not None), [])
    # Totals that already include short-term borrowings stand alone.
    primary = [[(t, val(t))] for t in ALL_DEBT_TOTALS if val(t) is not None]
    secondary = []
    for t in TAGS["lt_debt_total"]:
        if val(t) is None or t in ALL_DEBT_TOTALS:
            continue
        (secondary if t in SECONDARY_DEBT else primary).append([(t, val(t))] + st)
    totals = [val(t) for t in TAGS["lt_debt_total"] if val(t) is not None and t not in SECONDARY_DEBT]
    for nc in TAGS["lt_debt_noncurrent"]:
        if val(nc) is None:
            continue
        cur = next((t for t in (DEBT_PAIRS.get(nc), "DebtCurrent", *TAGS["lt_debt_current"])
                    if t and val(t) is not None), None)
        if cur and val(cur) and any(close(val(nc), x) for x in totals):
            continue   # the "noncurrent" tag carries the total including current maturities (Chevron)
        if cur == "DebtCurrent":   # DebtCurrent already includes short-term borrowings
            primary.append([(nc, val(nc)), (cur, val(cur))])
        else:
            primary.append([(nc, val(nc))] + ([(cur, val(cur))] if cur else []) + st)
    if not any(val(nc) is not None for nc in TAGS["lt_debt_noncurrent"]):
        cur = next((t for t in TAGS["lt_debt_current"] if val(t) is not None), None)
        if cur:   # only a current portion is tagged
            primary.append([(cur, val(cur))] + ([] if cur == "DebtCurrent" else st))
    other = other_debt(get)
    if other:
        primary.append(other + st)
    if not primary and not secondary and st:
        primary.append(st)
    # A current-only or zero candidate never stands in for total debt when long-term debt is tagged.
    if any(v for c in primary + secondary for t, v in c if t in LONG_TERM_TAGS):
        primary = [c for c in primary if has_long_term(c)]
    return primary, secondary


def has_long_term(parts):
    return any(t in LONG_TERM_TAGS for t, _ in parts)


def debt_size(parts):
    return sum(v for _, v in parts)


def debt_src(parts):
    src = " + ".join(tag_src(t) for t, _ in parts)
    if len(parts) == 1 and parts[0][0] in TAGS["lt_debt_noncurrent"]:
        src += " (no current portion reported)"
    return src


def pick_debt(primary, secondary, short_term=0):
    """The most complete total among the candidates: a small instrument line (Marriott's
    LongTermDebt of $23M) never wins over a fuller balance-sheet total."""
    best = max(primary, key=debt_size) if primary else None  # first of equal totals wins
    secondary = secondary or []
    # A reported total debt line (Host Hotels, Domino's) beats a sum of components, which can
    # count a line twice, unless it is much smaller than the components and so probably partial.
    # A total smaller than the components while short-term borrowings or commercial paper are
    # tagged usually leaves those out (Walmart's and Honeywell's "combined" line is long-term
    # debt alone), so the components stand then.
    reported = [c for c in primary if len(c) == 1 and c[0][0] in ALL_DEBT_TOTALS]
    if reported:
        line = max(reported, key=debt_size)
        size = debt_size(line)
        smaller = size < 0.995 * debt_size(best)
        # A smaller total equal to one component (Constellation's equals its noncurrent debt) is
        # that component alone.
        one_part = smaller and any(t not in ALL_DEBT_TOTALS and abs(v - size) <= 0.001 * max(size, 1)
                                   for c in primary + secondary for t, v in c)
        # Never below the biggest single debt line on the same date (Super Micro's convertible
        # notes). Instrument-level lines (often face amounts, such as Host's
        # DebtInstrumentCarryingAmount) are left out of this guard.
        biggest = max((v for c in primary for t, v in c if t not in ALL_DEBT_TOTALS and v is not None), default=0)
        if size >= biggest and size >= REPORTED_TOTAL_SHARE * debt_size(best) and not one_part and not (short_term and smaller):
            best = line
    alt = max(secondary, key=debt_size) if secondary else None
    if alt and (best is None or debt_size(best) < 0.5 * debt_size(alt)):
        best = alt
    return best


def total_debt(get):
    short_term = sum(get(t)[0] or 0 for t in STRICT_SHORT_TERM)
    best = pick_debt(*debt_candidates(get), short_term=short_term)
    return (debt_size(best), debt_src(best), best) if best else (None, None, None)


def debt_combinations(get):
    """Wider set of debt totals tried when the chosen one fails the implied-rate check: every
    candidate, plus each long-term candidate with short-term borrowings, current maturities or
    instrument-level debt it does not already contain. Sorted from smallest, so the least
    inclusive total that passes is the one used."""
    primary, secondary = debt_candidates(get)
    val = lambda tag: get(tag)[0]
    base = primary + secondary
    extras = [[(t, val(t))] for t in TAGS["st_debt"] + TAGS["lt_debt_current"] if val(t)]
    other = other_debt(get)
    if other:
        extras.append(other)
    combos = list(base)
    for c in base:
        if not has_long_term(c):
            continue
        tags = {t for t, _ in c}
        current_in = tags & set(TAGS["lt_debt_current"] + TAGS["st_debt"])
        for e in extras:
            etags = {t for t, _ in e}
            if etags & tags:
                continue
            # DebtCurrent includes short-term borrowings and current maturities: never stack them.
            if "DebtCurrent" in etags | tags and (etags | tags) & (set(TAGS["st_debt"]) | set(TAGS["lt_debt_current"])) - {"DebtCurrent"}:
                continue
            if current_in and etags <= set(TAGS["lt_debt_current"]):
                continue  # one current portion only
            combos.append(c + e)
    seen, out = set(), []
    for c in sorted(combos, key=debt_size):
        key = tuple(sorted(t for t, _ in c))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def other_debt(get):
    """Debt filed under instrument tags instead of a long-term debt total: convertible notes,
    or senior notes, unsecured and secured debt, lines of credit and subordinated debt (common
    for REITs and insurers). Senior notes count separately only when they exceed unsecured debt,
    which otherwise already contains them."""
    val = lambda tag: get(tag)[0]
    # Convertible notes: a total, or noncurrent plus current halves, whichever is larger.
    first = lambda tags: next(((t, val(t)) for t in tags if val(t) is not None), None)
    halves = [x for x in (first(("ConvertibleDebtNoncurrent", "ConvertibleLongTermNotesPayable")),
                          first(("ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent"))) if x]
    total = first(("ConvertibleNotesPayable",))
    conv = [total] if total and total[1] >= sum(v for _, v in halves) else halves
    if conv:
        return conv
    senior, unsecured = val("SeniorNotes"), val("UnsecuredDebt")
    parts = []
    if unsecured is not None:
        parts.append(("UnsecuredDebt", unsecured))
        if senior is not None and senior > unsecured:
            parts.append(("SeniorNotes", senior))
    elif senior is not None:
        parts.append(("SeniorNotes", senior))
    if parts:
        for t in ("SecuredDebt", "LineOfCredit", "SubordinatedDebt"):
            if val(t) is not None:
                parts.append((t, val(t)))
        return parts
    return []


def ratio(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b


def build_period(facts, end, fl, ep, bal, prev_bal, ttm):
    """All metrics for one period. `ttm` holds trailing-twelve-month flows used for ratios
    (the period itself for annual rows)."""
    m = {}
    rev, rev_src = fl["revenue"]
    m["revenue"] = ok(rev, rev_src) if rev is not None else missing()

    gp, gp_src = fl["gross_profit"]
    cogs, cogs_src = fl["cost_of_revenue"]
    if gp is None and cogs is not None and rev is not None:
        gp, gp_src = rev - cogs, f"revenue less {cogs_src}"
    m["gross_profit"] = ok(gp, gp_src) if gp is not None else missing()
    m["gross_margin"] = (ok(gp / rev, f"gross profit ({gp_src}) / revenue")
                         if gp is not None and rev else missing())

    oi, oi_src = fl["operating_income"]
    m["operating_income"] = ok(oi, oi_src) if oi is not None else missing()
    m["operating_margin"] = (ok(oi / rev, f"{oi_src} / revenue") if oi is not None and rev else missing())
    pre, pre_src = fl["pretax_income"]
    it, it_src = fl["interest_expense"]
    if oi is None and rev and pre is not None and it is not None:
        # No operating income line: EBIT margin instead, labelled as such.
        m["operating_margin"] = ok((pre + it) / rev, f"EBIT margin: (pretax income {pre_src} + interest expense {it_src}) / revenue")
        m["operating_margin"]["label"] = "EBIT margin"

    for k in ("net_income", "ocf", "capex", "interest_expense", "d_and_a"):
        v, s = fl[k]
        m[k] = ok(v, s) if v is not None else missing()
        for label in STANDIN_LABELS.values():
            if v is not None and f"[{label}" in (s or ""):
                m[k]["label"] = label
    v, s = ep
    m["eps_diluted"] = ok(v, s) if v is not None else missing()
    if s and "IncomeLossFromContinuingOperationsPerDilutedShare" in s:
        m["eps_diluted"]["label"] = "continuing operations"

    ocf, capex = fl["ocf"][0], fl["capex"][0]
    m["fcf"] = (ok(ocf - capex, "operating cash flow less capital expenditures")
                if ocf is not None and capex is not None else missing())

    for k in ("total_debt", "cash"):
        v, s = bal[k]
        m[k] = ok(v, s) if v is not None else missing()
    if m["total_debt"]["v"] is None:
        m["total_debt"] = missing(debt_reason(facts))
    if m["interest_expense"]["v"] is None:
        m["interest_expense"] = missing(interest_reason(facts, end))
    year_int = ttm.get("interest_expense")
    bal = check_debt(facts, end, m, bal, prev_bal, year_int)
    debt, cash = bal["total_debt"][0], bal["cash"][0]
    finance = bal.get("finance_debt", 0)
    if bal.get("debt_parts"):
        m["total_debt"]["parts"] = bal["debt_parts"]
    net_debt = debt - finance - cash if debt is not None and cash is not None else None
    nd_src = "total debt less finance-arm debt less cash" if finance else "total debt less cash"
    m["net_debt"] = ok(net_debt, nd_src) if net_debt is not None else missing()

    # Ratios on a twelve-month basis.
    t_oi, t_da, t_int = ttm.get("operating_income"), ttm.get("d_and_a"), ttm.get("interest_expense")
    basis = ttm.get("basis", "")
    ebit_name = "operating income"
    if t_oi is None and ttm.get("pretax_income") is not None and t_int is not None:
        # Companies that report no operating income line: EBIT = pretax income + interest expense.
        t_oi, ebit_name = ttm["pretax_income"] + t_int, "EBIT (pretax income + interest expense)"
    ebitda = t_oi + t_da if t_oi is not None and t_da is not None else None
    ebitda_def = EBITDA_DEF if ebit_name == "operating income" else f"{ebit_name} + reported D&A (not company-adjusted)"
    m["ebitda"] = ok(ebitda, f"EBITDA: {ebitda_def}{basis}") if ebitda is not None else missing()
    if net_debt is None or ebitda is None:
        m["net_debt_to_ebitda"] = missing()
    elif ebitda <= 0:
        m["net_debt_to_ebitda"] = missing("not meaningful (EBITDA is zero or negative)")
    else:
        m["net_debt_to_ebitda"] = ok(net_debt / ebitda, f"({nd_src}) / EBITDA [{ebitda_def}]{basis}")
    cash_paid = False
    if t_int is None and fl["interest_expense"][0] is None and ttm.get("interest_paid") is not None:
        # Only cash interest paid is tagged: use it for coverage, labelled.
        t_int, cash_paid = ttm["interest_paid"], True
    if t_oi is not None and t_int is None:
        m["interest_coverage"] = missing("not reported (no interest expense or cash interest paid is tagged for this period)")
    elif t_oi is None or t_int is None:
        m["interest_coverage"] = missing()
    elif t_int <= 0:
        m["interest_coverage"] = missing("not meaningful (no interest expense)")
    else:
        m["interest_coverage"] = ok(t_oi / t_int, f"{ebit_name} / {'cash interest paid (' + (fl['interest_paid'][1] or 'us-gaap:InterestPaidNet') + ')' if cash_paid else 'interest expense'}{basis}")
        if cash_paid:
            m["interest_coverage"]["label"] = "cash interest paid"

    m["roic"] = roic(t_oi, ttm.get("income_tax"), ttm.get("pretax_income"), bal, prev_bal, basis, ebit_name)
    m["tax_rate"] = tax_rate(ttm.get("income_tax"), ttm.get("pretax_income"), basis)
    return validate(m)


def tax_rate(tax, pretax, basis=""):
    """Effective tax rate (income tax / pretax income); used as the scenario's tax input.
    Kept only when pretax income is positive and the rate is within 0-50%."""
    if tax is None or pretax is None:
        return missing()
    if pretax <= 0:
        return missing("not meaningful (pretax income is zero or negative)")
    rate = tax / pretax
    if not 0 <= rate <= 0.5:
        return missing("not meaningful (effective rate outside 0-50%)")
    return ok(rate, f"income tax / pretax income{basis}")


def nearby_long_term(facts, end):
    """(date, value) of the closest period end within 400 days where long-term debt is tagged
    with a positive value (the largest such tag at that date)."""
    best = None
    for t in LONG_TERM_TAGS:
        if not facts.has(t):
            continue
        facts._load(t)
        for e, val in facts.instants[t].items():
            if not val or val <= 0 or e == end:
                continue
            gap = abs(days(e, end))
            if gap > NEARBY_DAYS:
                continue
            if best is None or gap < best[0] or (gap == best[0] and val > best[2]):
                best = (gap, e, val)
    return (best[1], best[2]) if best else None


def check_debt(facts, end, m, bal, prev_bal, year_int):
    """Checks on the chosen debt total; returns the balances to use for the ratios.

    1. Current-only or zero: candidates without long-term debt are already dropped in
       debt_candidates when long-term debt is tagged at the same date. At a quarter-end that is
       not a fiscal year-end, a current-only value is also rejected when a larger long-term
       total is tagged at a period end within 400 days: many companies tag their 10-Q debt
       lines with dimensions or company tags that companyfacts drops (T-Mobile, Baxter, Air
       Products), leaving only short-term borrowings at quarter-ends.
    2. Implied interest rate: a year of interest expense over total debt (or the year-ago
       total, if larger, for debt repaid during the year) above 12% means a debt line is
       probably missing. Wider combinations of the filing's debt tags are tried, smallest
       first; if none passes, a value below one year of interest is rejected and any other
       value is kept with a flag. Banks, lenders and brokers (SIC 60-62) are exempt: their
       interest expense is mostly on deposits and other funding outside debt."""
    v, src = bal["total_debt"]
    parts = bal.get("debt_components")
    if v is None:
        return bal
    if parts is not None and not has_long_term(parts) and end not in facts.year_ends:
        near = nearby_long_term(facts, end)
        if near and near[1] > v:
            m["total_debt"] = missing(current_only_reason(*near), src)
            m["total_debt"]["rejected"] = v
            return dict(bal, total_debt=(None, None))
    # A reported zero stands (the company may have repaid its debt during the year).
    if not v or not year_int or year_int <= 0 or facts.sic[:2] in ("60", "61", "62"):
        return bal
    prev = (prev_bal or {}).get("total_debt", (None,))[0] or 0
    rate = lambda d: year_int / max(d, prev) if max(d, prev) > 0 else float("inf")
    if rate(v) <= MAX_IMPLIED_RATE:
        return bal
    if parts is not None:
        get = lambda tag: (facts.instant(tag, end), None)
        for combo in debt_combinations(get):
            d = debt_size(combo)
            if d > v and rate(d) <= MAX_IMPLIED_RATE:
                new_src = debt_src(combo) + f" (chosen over {src}, which implies a {rate(v):.0%} interest rate)"
                m["total_debt"] = ok(d, new_src)
                m["total_debt"]["replaced"] = {"v": v, "src": src}
                return dict(bal, total_debt=(d, new_src))
    if v < year_int:
        m["total_debt"] = missing(DEBT_BELOW_INTEREST, src)
        m["total_debt"]["rejected"] = v
        return dict(bal, total_debt=(None, None))
    m["total_debt"]["flag"] = (f"implied interest rate of {rate(v):.0%} (a year of interest expense over total debt) "
                               "is above 12%, so a debt line may be missing; check the balance sheet")
    return bal


def invested_capital(bal):
    if not bal:
        return None
    debt, eq, cash = bal["total_debt"][0], bal["equity"][0], bal["cash"][0]
    if debt is None or eq is None or cash is None:
        return None
    return debt - bal.get("finance_debt", 0) + eq - cash


def roic(oi, tax, pretax, bal, prev_bal, basis, ebit_name="operating income"):
    if oi is None:
        return missing()
    ic_now, ic_prev = invested_capital(bal), invested_capital(prev_bal)
    if ic_now is None:
        return missing()
    ic = (ic_now + ic_prev) / 2 if ic_prev is not None else ic_now
    if ic <= 0:
        return missing("not meaningful (invested capital is zero or negative)")
    rate = ratio(tax, pretax)
    statutory = not (rate is not None and pretax > 0 and 0 <= rate <= 0.5)
    if statutory:
        rate, rate_src = STATUTORY_TAX, "21% US statutory tax rate, used because the effective rate is unavailable or outside 0-50%"
    else:
        rate_src = f"effective tax rate of {rate:.1%} (income tax / pretax income; the 21% US statutory rate is used when it is unavailable or outside 0-50%)"
    avg = "average " if ic_prev is not None else ""
    out = ok(oi * (1 - rate) / ic, f"{ebit_name}{basis} x (1 - {rate_src}) / {avg}(total debt + equity - cash)")
    if statutory:
        out["label"] = "21% tax"
    return out


# Checks: values must be finite, and ratios must be possible.
CHECKS = {
    "revenue": (0, None),
    "cash": (0, None),
    "total_debt": (0, None),
    "capex": (0, None),
    "interest_expense": (0, None),
    "gross_margin": (-1, 1),
    "operating_margin": (-5, 1),
}
# Possible but not meaningful: a tiny denominator makes the ratio uninformative.
LIMITS = {
    "roic": (-3, 3),
    "net_margin": (-5, 5),
    "fcf_margin": (-5, 5),
    "ebitda_margin": (-5, 5),
    "revenue_growth": (-1, 10),
    "revenue_cagr_3y": (-1, 10),
    "share_change": (-0.9, 10),
    "net_debt_to_ebitda": (-50, 50),
}


def validate(m):
    for k, cell in m.items():
        v = cell.get("v")
        if v is None:
            continue
        if not finite(v):
            m[k] = missing("failed check (not a finite number)", cell.get("src"))
            continue
        lo, hi = CHECKS.get(k, (None, None))
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            m[k] = missing("failed check (outside the possible range)", cell.get("src"))
            continue
        lo, hi = LIMITS.get(k, (None, None))
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            m[k] = missing("not meaningful (denominator too small)", cell.get("src"))
    return m


def back(rows, i, years):
    """Index of the row `years` years before row i (within 40 days), or None."""
    target = 365.25 * years
    for j in range(i - 1, -1, -1):
        gap = days(rows[j]["end"], rows[i]["end"]) - 1
        if abs(gap - target) <= 40:
            return j
        if gap > target + 40:
            return None
    return None


def share_of(num, den, src, den_name="revenue"):
    """A cell for num / den, carrying the reason when either side is missing."""
    for cell in (num, den):
        if cell.get("v") is None:
            return missing(cell.get("why") if str(cell.get("why", "")).startswith(("not meaningful", "failed")) else NOT_REPORTED)
    if den["v"] <= 0:
        return missing(f"not meaningful ({den_name} is zero or negative)")
    return ok(num["v"] / den["v"], src)


def change(now, before, src, what):
    if now is None or before is None:
        return missing(f"not reported (needs {what} for both periods)")
    if before <= 0 or now < 0:
        return missing(f"not meaningful ({what} is zero or negative in one of the periods)")
    return ok(now / before - 1, src)


def add_derived(rows, freq):
    """Revenue growth, 3-year revenue CAGR, margins on net income, FCF and EBITDA, capex /
    revenue and the diluted share count change, from each row and the rows before it.
    Quarterly growth compares a quarter with the same quarter a year earlier; quarterly
    3-year CAGR and EBITDA margin use trailing-four-quarter revenue."""
    period = {"annual": "fiscal year", "quarterly": "quarter", "ttm": "twelve months"}[freq]
    for i, row in enumerate(rows):
        m = row["metrics"]
        rev = m["revenue"]
        j1, j3 = back(rows, i, 1), back(rows, i, 3)
        prev = rows[j1] if j1 is not None else None
        m["revenue_growth"] = change(rev["v"], prev["metrics"]["revenue"]["v"] if prev else None,
                                     f"revenue / revenue of the same {period} a year earlier - 1", "revenue")
        if prev and prev["metrics"]["revenue"].get("label") != rev.get("label"):
            m["revenue_growth"] = missing("not comparable (revenue measured on a different basis a year earlier)")
        ttm_note = " (trailing four quarters)" if freq == "quarterly" else ""
        r3 = rows[j3]["_rev_ttm"] if j3 is not None else None
        c3 = change(row["_rev_ttm"], r3, "", "revenue")
        m["revenue_cagr_3y"] = (ok((1 + c3["v"]) ** (1 / 3) - 1, f"(revenue{ttm_note} / revenue three years earlier)^(1/3) - 1")
                                if c3["v"] is not None else missing(c3["why"].replace("both periods", "the period three years earlier")))
        m["net_margin"] = share_of(m["net_income"], rev, "net income / revenue")
        m["fcf_margin"] = share_of(m["fcf"], rev, "free cash flow / revenue")
        m["capex_to_revenue"] = share_of(m["capex"], rev, "capital expenditures / revenue")
        if freq != "quarterly":
            m["ebitda_margin"] = share_of(m["ebitda"], rev, f"{m['ebitda'].get('src', 'EBITDA')} / revenue")
        else:
            m["ebitda_margin"] = share_of(m["ebitda"], {"v": row["_rev_ttm"]}, f"{m['ebitda'].get('src', 'EBITDA')} / revenue (trailing four quarters)")
        sh, sh_src = row["_shares"]
        sh0 = rows[j1]["_shares"][0] if j1 is not None else None
        m["share_change"] = change(sh, sh0, f"{sh_src} / the same {period} a year earlier - 1" if sh_src else "", "the diluted share count")
        if m["share_change"]["v"] is None and (row.get("_q4") or (j1 is not None and rows[j1].get("_q4"))) and (sh is None or sh0 is None):
            m["share_change"] = missing("not reported (10-Ks tag the full-year average share count, not the fourth quarter's)")
        for k in DERIVED_KEYS:
            m[k] = validate({k: m[k]})[k]


def sum4(values):
    if len(values) < 4 or any(v is None for v in values):
        return None
    return sum(values)


# Measures that do not describe banks, lenders and brokers (SIC 60-62), whose debt funds
# lending, or insurers (SIC 63-64), whose costs are claims rather than cost of goods.
LENDER_SKIP = ("gross_margin", "gross_profit", "operating_margin", "operating_income", "roic",
               "net_debt_to_ebitda", "interest_coverage", "ebitda", "net_debt", "ebitda_margin",
               "capex_to_revenue", "fcf_margin")
INSURER_SKIP = ("gross_margin", "gross_profit")


def not_meaningful(sic):
    if sic[:2] in ("60", "61", "62"):
        return LENDER_SKIP, "not meaningful for banks, lenders and brokers"
    if sic[:2] in ("63", "64"):
        return INSURER_SKIP, "not meaningful for insurers"
    return (), ""


# Revenue and cost tags, the only ones where a quarter larger than the nine months before it
# cannot be a real quarter (see restore_lost_year).
SCALE_TAGS = set()  # filled below, once TAGS is complete

# Tag groups behind each metric, to carry a withheld quarter's reason to the cells it empties.
METRIC_GROUPS = {
    "revenue": ("revenue_total", "revenue_fallback"), "gross_margin": ("cost_of_revenue", "gross_profit"),
    "operating_margin": ("operating_income",), "net_income": ("net_income",), "eps_diluted": ("eps_diluted",),
    "ocf": ("ocf",), "capex": ("capex",), "fcf": ("ocf", "capex"), "interest_expense": ("interest_expense",),
}


SCALE_TAGS.update(t for g in ("revenue_total", "revenue_fallback", "cost_of_revenue") for t in TAGS[g])


def flag_repeats(facts, end, m):
    """Carry a withheld quarter's reason to the cells it empties, and label quarters derived
    from figures as filed before a later restatement."""
    for k, cell in m.items():
        if cell.get("v") is not None and "later restatement" in cell.get("src", "") and not cell.get("label"):
            cell["label"] = "pre-restatement"
    bad = {tag: why for (tag, e), why in facts.issues.items() if e == end}
    if not bad:
        return
    for k, groups in METRIC_GROUPS.items():
        cell = m.get(k)
        hit = [bad[t] for g in groups for t in TAGS.get(g, []) if t in bad]
        if cell and cell.get("v") is None and hit:
            m[k] = missing(hit[0])


def fourth_quarter_across_tags(facts, end, fl):
    """A fourth quarter whose 10-K and 10-Qs file the line under different same-line tags
    (Alliant's capital spending): the fiscal year less the nine months to the third quarter."""
    prior = max((e for e in facts.year_ends if e < end and 330 <= days(e, end) <= 400), default=None)
    if not prior:
        return
    start = (date.fromisoformat(prior) + timedelta(days=1)).isoformat()
    q3 = (date.fromisoformat(end) - timedelta(days=91)).isoformat()
    year = flows(facts, lambda tag: (facts.annual(tag, end), None))
    nine = flows(facts, lambda tag: facts.ytd(tag, start, q3, slack=10))
    for k, (v, _) in fl.items():
        # Only across tags: with one tag the quarter's own rules (restatements) already decided.
        if v is None and year[k][0] is not None and nine[k][0] is not None \
                and year[k][1].split(" (")[0].split(";")[0] != nine[k][1].split(" (")[0].split(";")[0]:
            fl[k] = (year[k][0] - nine[k][0], f"{year[k][1]} for the fiscal year - {nine[k][1]} for the nine months before")


# True parts of capital spending for the capex check: not property or business acquisitions
# (PaymentsToAcquireRealEstate) and not broader aggregates (PaymentsToAcquireProductiveAssets).
CAPEX_PARTS = ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsForCapitalImprovements",
               "PaymentsToAcquireOtherPropertyPlantAndEquipment", "PaymentsToAcquireOtherProductiveAssets")


def restated_year(facts, key, fy_end):
    """True when a filing restated this metric for the fiscal year or one of its quarters by
    more than 3% (a spin-off or divestiture recast the figures), judged on the planned tag."""
    tag = facts.plan.get(key)
    if not tag:
        return False
    fy_start = (date.fromisoformat(fy_end) - timedelta(days=380)).isoformat()
    for t in tag.split("+"):
        facts._load(t)
        for (s0, e0), versions in facts.history.get(t, {}).items():
            if not (fy_start < e0 <= fy_end):
                continue
            vals = [v for _, v in versions]
            if len(vals) > 1 and max(vals) - min(vals) > BASIS_MOVE * max(abs(max(vals)), abs(min(vals)), 1):
                return True
    return False


RECONCILE_KEYS = ("revenue", "operating_income", "net_income", "ocf", "capex")
TTM_TOLERANCE = 0.005   # TTM against the sum of the last four quarters
YEAR_TOLERANCE = 0.02   # four quarters against the fiscal year


def gap(a, b):
    return abs(a - b) / max(abs(a), abs(b), 1)


def reconcile(facts, out):
    """Checks across views; each failure flags the cell and is listed in out["checks"]:
    TTM flows equal the sum of the last four quarters; four quarters equal the fiscal year
    within 2%; capex is not below any single capex line for the same period."""
    checks = []
    q = {r["end"]: r for r in out["quarterly"]}
    q_ends = sorted(q)

    def flag(row, key, text, check, freq):
        cell = row["metrics"][key]
        cell["flag"] = (cell.get("flag") + "; " if cell.get("flag") else "") + text
        checks.append({"check": check, "freq": freq, "end": row["end"], "metric": key, "detail": text})

    def last_four(end):
        if end not in q:
            return None
        i = q_ends.index(end)
        four = q_ends[i - 3:i + 1] if i >= 3 else []
        if len(four) < 4 or days(four[0], end) > 300:
            return None
        return [q[e] for e in four]

    for row in out["ttm"]:
        four = last_four(row["end"])
        if not four:
            continue
        for k in RECONCILE_KEYS:
            v, vals = row["metrics"][k].get("v"), [r["metrics"][k].get("v") for r in four]
            if v is None or any(x is None for x in vals):
                continue
            if gap(v, sum(vals)) > TTM_TOLERANCE:
                flag(row, k, f"twelve months ({fmt_usd(v, 3)}) differ from the sum of the last four quarters ({fmt_usd(sum(vals), 3)})",
                     "ttm_vs_quarters", "ttm")
    for row in out["annual"]:
        four = last_four(row["end"])
        if not four:
            continue
        for k in RECONCILE_KEYS:
            v, vals = row["metrics"][k].get("v"), [r["metrics"][k].get("v") for r in four]
            if v is None or any(x is None for x in vals):
                continue
            if gap(v, sum(vals)) > YEAR_TOLERANCE:
                text = f"the four quarters add to {fmt_usd(sum(vals))} against {fmt_usd(v)} for the fiscal year"
                if restated_year(facts, k, row["end"]):
                    # A known restatement: the quarters were recast after the 10-K, not a data error.
                    cell = row["metrics"][k]
                    cell["restated"] = text + "; later filings restated this year's figures (a spin-off or divestiture recast them)"
                    cell.setdefault("label", "restated")
                    checks.append({"check": "quarters_vs_year_restated", "freq": "annual", "end": row["end"], "metric": k, "detail": text})
                else:
                    flag(row, k, text, "quarters_vs_year", "annual")
    getters = {"annual": lambda tag, e: (facts.annual(tag, e), None), "quarterly": lambda tag, e: facts.quarter(tag, e),
               "ttm": lambda tag, e: facts.ttm(tag, e)}
    for freq, get in getters.items():
        for row in out[freq]:
            cell = row["metrics"]["capex"]
            if cell.get("v") is None:
                continue
            parts = [(t, get(t, row["end"])[0]) for t in CAPEX_PARTS if facts.has(t)]
            parts = [(t, v) for t, v in parts if v is not None]
            if parts:
                t, top = max(parts, key=lambda x: x[1])
                if top > cell["v"] * (1 + YEAR_TOLERANCE):
                    flag(row, "capex", f"capital expenditures ({fmt_usd(cell['v'])}) are below a single capex line, us-gaap:{t} ({fmt_usd(top)})",
                         "capex_below_component", freq)
    out["checks"] = checks


def ttm_row(facts, end, bal, prev_bal, shares, four=None):
    """Trailing twelve months to a quarter end: flows from Facts.ttm (the 10-K's own figures
    when the quarter closes a fiscal year), balances at the quarter end, ratios on the same
    twelve months. EPS is the 10-K's at a fiscal year-end and otherwise not derived, since
    EPS does not add up across periods."""
    year_end = end in facts.year_ends
    fl = flows(facts, lambda tag: facts.ttm(tag, end))
    if four and not year_end:
        # The sum of the last four quarters comes first, so TTM always equals the quarters shown
        # (quarters already keep one reporting basis across restatements).
        for k in fl:
            total = sum4([f[k][0] for f in four])
            if total is not None:
                names = []
                for f in four:
                    src = f[k][1] or ""
                    tags = re.findall(r"us-gaap:[A-Za-z]+", src)
                    units = [" + ".join(tags)] if " + us-gaap" in src and " for the " not in src else tags
                    names += [u for u in units if u and u not in names]
                marks = sorted({l for f in four for l in STANDIN_LABELS.values() if f"[{l}]" in (f[k][1] or "")})
                fl[k] = (total, " / ".join(names) + " (sum of the last four quarters)" + "".join(f" [{l} in some quarters]" for l in marks))
    ep = eps(facts, lambda tag: (facts.annual(tag, end), None)) if year_end else (None, None)
    fy = max((e for e in facts.year_ends if e < end and days(e, end) <= 380), default=None)
    prior_fy = max((e for e in facts.year_ends if fy and e < fy and 330 <= days(e, fy) <= 400), default=None)
    if not year_end and prior_fy and any(v is None for v, _ in fl.values()):
        # The 10-K and the 10-Qs can file a line under different tags (Marriott's capital
        # spending): add them up line by line instead of tag by tag.
        day_after = lambda d: (date.fromisoformat(d) + timedelta(days=1)).isoformat()
        year_ago = (date.fromisoformat(end) - timedelta(days=364)).isoformat()
        parts = (flows(facts, lambda tag: facts.annual_sum(tag, fy)),
                 flows(facts, lambda tag: facts.ytd(tag, day_after(fy), end)),
                 flows(facts, lambda tag: facts.ytd(tag, day_after(prior_fy), year_ago, slack=7)))
        for k, (v, _) in fl.items():
            if v is None and all(p[k][0] is not None for p in parts):
                fl[k] = (parts[0][k][0] + parts[1][k][0] - parts[2][k][0],
                         f"{parts[0][k][1]} for the fiscal year to {fy} + {parts[1][k][1]} year-to-date "
                         f"- {parts[2][k][1]} for the prior year-to-date")
    ttm = {k: fl[k][0] for k in TTM_KEYS}
    ttm["basis"] = "" if year_end else " (trailing twelve months)"
    m = build_period(facts, end, fl, ep, bal, prev_bal, ttm)
    if m["eps_diluted"].get("v") is None and not year_end:
        m["eps_diluted"] = missing("not derived for trailing twelve months (EPS does not add up across periods); see the annual view")
    return {"end": end, "metrics": m, "_shares": shares, "_rev_ttm": fl["revenue"][0], "_q4": year_end,
            "basis": "fiscal year" if year_end else "trailing twelve months"}


TTM_KEYS = ("operating_income", "d_and_a", "interest_expense", "income_tax", "pretax_income", "interest_paid")


def extract(companyfacts, sic="", debt_override=None):
    """Annual (up to 5 fiscal years) and quarterly (up to 8 quarters) metrics.

    `debt_override` maps period ends to total debt built from company-specific tags
    (see overrides.py); it replaces the standard debt tags for those periods."""
    facts = Facts(companyfacts, debt_override)
    facts.sic = str(sic or "")
    annual_ends = facts.annual_ends(SPINE_TAGS)
    facts.year_ends = set(annual_ends)
    make_plan(facts, annual_ends, facts.quarter_ends(SPINE_TAGS))
    annual = []
    prev_bal = None
    for i, end in enumerate(annual_ends):
        fl = flows(facts, lambda tag, end=end: facts.annual_sum(tag, end))
        ep = eps(facts, lambda tag, end=end: (facts.annual(tag, end), None))
        bal = balances(facts, end)
        ttm = {k: fl[k][0] for k in TTM_KEYS}
        if i and days(annual_ends[i - 1], end) > 400:
            prev_bal = None
        annual.append({"end": end, "metrics": build_period(facts, end, fl, ep, bal, prev_bal, ttm),
                       "_shares": pick(facts, ["diluted_shares"], lambda tag, end=end: (facts.annual(tag, end), None)),
                       "_rev_ttm": fl["revenue"][0]})
        prev_bal = bal
    add_derived(annual, "annual")
    annual = annual[-YEARS:]

    q_ends = facts.quarter_ends(SPINE_TAGS)
    q_flows, q_bal, quarterly, ttm_rows = [], [], [], []
    for end in q_ends:
        getter = lambda tag, end=end: facts.quarter(tag, end)
        fl = flows(facts, getter)
        if end in facts.year_ends and any(v is None for v, _ in fl.values()):
            fourth_quarter_across_tags(facts, end, fl)
        ep = eps(facts, lambda tag, end=end: facts.quarter(tag, end, allow_derived=False))
        bal = balances(facts, end)
        q_flows.append(fl)
        q_bal.append(bal)
        ttm = {"basis": " (trailing four quarters)"}
        n = len(q_flows)
        consecutive = n >= 4 and days(q_ends[n - 4], end) < 300
        for k in TTM_KEYS:
            ttm[k] = sum4([f[k][0] for f in q_flows[-4:]]) if consecutive else None
        prev = q_bal[-5] if n >= 5 and 330 <= days(q_ends[n - 5], end) <= 400 else None
        m = build_period(facts, end, fl, ep, bal, prev, ttm)
        flag_repeats(facts, end, m)
        quarterly.append({"end": end, "metrics": m,
                          "_shares": pick(facts, ["diluted_shares"], lambda tag, end=end: facts.quarter(tag, end, allow_derived=False)),
                          "_rev_ttm": sum4([f["revenue"][0] for f in q_flows[-4:]]) if consecutive else None,
                          "_q4": end in facts.year_ends})
        ttm_rows.append(ttm_row(facts, end, bal, prev, quarterly[-1]["_shares"], q_flows[-4:] if consecutive else None))
    add_derived(quarterly, "quarterly")
    quarterly = quarterly[-QUARTERS:]
    ttm_rows = [r for r in ttm_rows if r["metrics"]["revenue"].get("v") is not None or r["metrics"]["net_income"].get("v") is not None]
    add_derived(ttm_rows, "ttm")
    ttm_rows = ttm_rows[-QUARTERS:]
    skip, why = not_meaningful(str(sic or ""))
    for row in annual + quarterly + ttm_rows:
        sh, sh_src = row.get("_shares") or (None, None)
        # Weighted-average diluted shares for the period (the valuation calculator's share count).
        row["metrics"]["diluted_shares"] = ok(sh, sh_src) if finite(sh) and sh > 0 else missing()
        row.pop("_shares", None), row.pop("_rev_ttm", None), row.pop("_q4", None)
        row["metrics"] = {k: row["metrics"][k] for k in METRIC_KEYS + EXTRA_KEYS}
        for k in skip:
            row["metrics"][k] = missing(why)

    out = {"annual": annual, "quarterly": quarterly, "ttm": ttm_rows}
    reconcile(facts, out)

    maturities = []
    if annual:
        end = annual[-1]["end"]
        for label, tag, offset in MATURITY_TAGS:
            v = facts.instant(tag, end)
            if finite(v) and v >= 0:
                when = f"12 months to {MONTHS[int(end[5:7]) - 1]} {int(end[:4]) + offset}" if offset else label
                maturities.append({"label": when, "v": v, "src": tag_src(tag)})
    return {"annual": annual, "quarterly": quarterly, "ttm": ttm_rows, "checks": out["checks"], "maturities": maturities,
            "maturities_as_of": annual[-1]["end"] if annual and maturities else None}
