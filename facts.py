"""Turn one company's SEC companyfacts JSON into annual and quarterly metrics.

Every value records where it came from: the XBRL tag (for example
`us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax`), or the formula and the tags
behind it. A value that the filings do not report, or that fails a check, is stored as
null with the reason, and the page shows "not reported" instead of a guess.
"""
import math
from datetime import date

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
    "eps_diluted": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"],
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
        "DebtLongtermAndShorttermCombinedAmount", "DebtInstrumentCarryingAmount", "NotesPayable",
    ],
    "lt_debt_noncurrent": [
        "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebtAndFinanceLeaseObligationsNoncurrent", "SeniorLongTermNotes",
    ],
    "lt_debt_current": [
        "LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "DebtCurrent",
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
    ("gross_margin", "Gross margin", "pct"),
    ("operating_margin", "Operating margin", "pct"),
    ("net_income", "Net income", "usd"),
    ("eps_diluted", "Diluted EPS", "eps"),
    ("ocf", "Operating cash flow", "usd"),
    ("capex", "Capital expenditures", "usd"),
    ("fcf", "Free cash flow", "usd"),
    ("total_debt", "Total debt", "usd"),
    ("cash", "Cash and equivalents", "usd"),
    ("interest_expense", "Interest expense", "usd"),
    ("roic", "ROIC", "pct"),
    ("net_debt_to_ebitda", "Net debt / EBITDA", "x"),
    ("interest_coverage", "Interest coverage", "x"),
]
METRIC_KEYS = [m[0] for m in METRICS]
EXTRA_KEYS = ["gross_profit", "operating_income", "ebitda", "net_debt", "d_and_a"]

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

    def __init__(self, companyfacts):
        self.raw = companyfacts.get("facts", {}).get("us-gaap", {})
        self.durations = {}   # tag -> {(start, end): val}
        self.instants = {}    # tag -> {end: val}
        self.annual_keys = {}  # tag -> periods filed in an annual report

    def _load(self, tag):
        if tag in self.durations:
            return
        units = self.raw.get(tag, {}).get("units", {})
        unit = "USD" if "USD" in units else ("USD/shares" if "USD/shares" in units else None)
        dur, inst, filed, annual_keys = {}, {}, {}, set()
        for e in units.get(unit, []) if unit else []:
            if e.get("form") not in FORMS or not finite(e.get("val")) or not e.get("end"):
                continue
            key = (e.get("start"), e["end"])
            if e["form"] in ANNUAL_FORMS:
                annual_keys.add(key)
            if key in filed and filed[key] > e.get("filed", ""):
                continue
            filed[key] = e.get("filed", "")
            if e.get("start"):
                dur[key] = e["val"]
            else:
                inst[e["end"]] = e["val"]
        self.durations[tag] = dur
        self.instants[tag] = inst
        self.annual_keys[tag] = annual_keys

    def has(self, tag):
        return tag in self.raw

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

    def quarter(self, tag, end, allow_derived=True):
        """Three-month value ending at `end`, as (value, derived_from) or (None, None).

        When only year-to-date values are filed (as for cash flows), the quarter is the
        year-to-date value less the year-to-date value that ended one quarter earlier."""
        self._load(tag)
        periods = self.durations[tag]
        for (s, e), v in periods.items():
            if e == end and QUARTER_DAYS[0] <= days(s, e) <= QUARTER_DAYS[1]:
                return v, None
        if not allow_derived:
            return None, None
        for (s, e), v in periods.items():
            if e != end or days(s, e) <= QUARTER_DAYS[1]:
                continue
            for (s2, e2), v2 in periods.items():
                if s2 == s and e2 < end and QUARTER_DAYS[0] <= days(e2, end) - 1 <= QUARTER_DAYS[1]:
                    span = "annual" if days(s, e) >= ANNUAL_DAYS[0] else "year-to-date"
                    return v - v2, f"{span} value less year-to-date value one quarter earlier"
        for (s, e), v in periods.items():
            if e != end or days(s, e) < ANNUAL_DAYS[0]:
                continue
            parts = [v2 for (s2, e2), v2 in periods.items()
                     if s <= s2 and e2 < end and QUARTER_DAYS[0] <= days(s2, e2) <= QUARTER_DAYS[1]]
            if len(parts) == 3:
                return v - sum(parts), "annual value less the three reported quarters"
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
    """First tag in the lists `names` with a value from `getter(tag)`; returns (value, src)."""
    for name in names:
        for tag in TAGS[name]:
            got = getter(tag)
            if got is not None and got[0] is not None:
                return got[0], tag_src(tag, got[1])
    return None, None


def tag_src(tag, derived=None):
    return f"us-gaap:{tag}" + (f" ({derived})" if derived else "")


def pick_revenue(facts, getter):
    found = []
    for tag in TAGS["revenue_total"]:
        got = getter(tag)
        if got is not None and got[0] is not None:
            found.append((got[0], tag_src(tag, got[1])))
    if found:
        return max(found, key=lambda x: x[0])
    v, src = pick(facts, ["revenue_fallback"], getter)
    if v is not None:
        return v, src
    # Banks: net interest income plus noninterest income.
    nii, fee = getter("InterestIncomeExpenseNet"), getter("NoninterestIncome")
    if nii and fee and nii[0] is not None and fee[0] is not None:
        return nii[0] + fee[0], (f"{tag_src('InterestIncomeExpenseNet', nii[1])} + "
                                 f"{tag_src('NoninterestIncome', fee[1])}")
    return None, None


def flows(facts, getter):
    """Income-statement and cash-flow values for one period. Returns name -> (value, src)."""
    out = {"revenue": pick_revenue(facts, getter)}
    for name in ("cost_of_revenue", "gross_profit", "operating_income", "net_income", "ocf",
                 "capex", "interest_expense", "d_and_a", "income_tax", "pretax_income"):
        out[name] = pick(facts, [name], getter)
    return out


def eps(facts, getter):
    return pick(facts, ["eps_diluted"], getter)


def balances(facts, end):
    """Balance-sheet values at `end`. Returns name -> (value, src)."""
    get = lambda tag: (facts.instant(tag, end), None)
    out = {"cash": pick(facts, ["cash"], get), "equity": pick(facts, ["equity"], get)}
    lt, lt_src = pick(facts, ["lt_debt_total"], get)
    if lt is None:
        nc, nc_src = pick(facts, ["lt_debt_noncurrent"], get)
        cur, cur_src = pick(facts, ["lt_debt_current"], get)
        if nc is not None:
            lt = nc + (cur or 0)
            lt_src = nc_src + (f" + {cur_src}" if cur is not None else " (no current portion reported)")
        elif cur is not None:
            lt, lt_src = cur, cur_src
    st, st_src = pick(facts, ["st_debt"], get)
    if lt is None and st is None:
        out["total_debt"] = (None, None)
    else:
        parts = [s for s in (lt_src, st_src) if s]
        out["total_debt"] = ((lt or 0) + (st or 0), " + ".join(parts))
    return out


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

    for k in ("net_income", "ocf", "capex", "interest_expense", "d_and_a"):
        v, s = fl[k]
        m[k] = ok(v, s) if v is not None else missing()
    v, s = ep
    m["eps_diluted"] = ok(v, s) if v is not None else missing()

    ocf, capex = fl["ocf"][0], fl["capex"][0]
    m["fcf"] = (ok(ocf - capex, "operating cash flow less capital expenditures")
                if ocf is not None and capex is not None else missing())

    for k in ("total_debt", "cash"):
        v, s = bal[k]
        m[k] = ok(v, s) if v is not None else missing()
    debt, cash = bal["total_debt"][0], bal["cash"][0]
    net_debt = debt - cash if debt is not None and cash is not None else None
    m["net_debt"] = ok(net_debt, "total debt less cash") if net_debt is not None else missing()

    # Ratios on a twelve-month basis.
    t_oi, t_da, t_int = ttm.get("operating_income"), ttm.get("d_and_a"), ttm.get("interest_expense")
    basis = ttm.get("basis", "")
    ebit_name = "operating income"
    if t_oi is None and ttm.get("pretax_income") is not None and t_int is not None:
        # Companies that report no operating income line: EBIT = pretax income + interest expense.
        t_oi, ebit_name = ttm["pretax_income"] + t_int, "EBIT (pretax income + interest expense)"
    ebitda = t_oi + t_da if t_oi is not None and t_da is not None else None
    m["ebitda"] = ok(ebitda, f"{ebit_name} + depreciation and amortization{basis}") if ebitda is not None else missing()
    if net_debt is None or ebitda is None:
        m["net_debt_to_ebitda"] = missing()
    elif ebitda <= 0:
        m["net_debt_to_ebitda"] = missing("not meaningful (EBITDA is zero or negative)")
    else:
        m["net_debt_to_ebitda"] = ok(net_debt / ebitda, f"(total debt less cash) / EBITDA{basis}")
    if t_oi is None or t_int is None:
        m["interest_coverage"] = missing()
    elif t_int <= 0:
        m["interest_coverage"] = missing("not meaningful (no interest expense)")
    else:
        m["interest_coverage"] = ok(t_oi / t_int, f"{ebit_name} / interest expense{basis}")

    m["roic"] = roic(t_oi, ttm.get("income_tax"), ttm.get("pretax_income"), bal, prev_bal, basis, ebit_name)
    return validate(m)


def invested_capital(bal):
    if not bal:
        return None
    debt, eq, cash = bal["total_debt"][0], bal["equity"][0], bal["cash"][0]
    if debt is None or eq is None or cash is None:
        return None
    return debt + eq - cash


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
    if rate is not None and pretax > 0 and 0 <= rate <= 0.5:
        rate_src = "effective tax rate"
    else:
        rate, rate_src = STATUTORY_TAX, "21% statutory tax rate (effective rate unavailable or outside 0-50%)"
    avg = "average " if ic_prev is not None else ""
    return ok(oi * (1 - rate) / ic,
              f"{ebit_name}{basis} x (1 - {rate_src}) / {avg}(total debt + equity - cash)")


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
    ni, e = m["net_income"].get("v"), m["eps_diluted"].get("v")
    if ni is not None and e is not None and ni * e < 0 and abs(ni) > 1e6 and abs(e) > 0.05:
        m["eps_diluted"] = missing("failed check (sign differs from net income)", m["eps_diluted"].get("src"))
    return m


def sum4(values):
    if len(values) < 4 or any(v is None for v in values):
        return None
    return sum(values)


# Measures that do not describe banks, lenders and brokers (SIC 60-62), whose debt funds
# lending, or insurers (SIC 63-64), whose costs are claims rather than cost of goods.
LENDER_SKIP = ("gross_margin", "gross_profit", "operating_margin", "operating_income", "roic",
               "net_debt_to_ebitda", "interest_coverage", "ebitda", "net_debt")
INSURER_SKIP = ("gross_margin", "gross_profit")


def not_meaningful(sic):
    if sic[:2] in ("60", "61", "62"):
        return LENDER_SKIP, "not meaningful for banks, lenders and brokers"
    if sic[:2] in ("63", "64"):
        return INSURER_SKIP, "not meaningful for insurers"
    return (), ""


def extract(companyfacts, sic=""):
    """Annual (up to 5 fiscal years) and quarterly (up to 8 quarters) metrics."""
    facts = Facts(companyfacts)
    annual_ends = facts.annual_ends(SPINE_TAGS)
    annual = []
    prev_bal = None
    for i, end in enumerate(annual_ends):
        fl = flows(facts, lambda tag, end=end: facts.annual_sum(tag, end))
        ep = eps(facts, lambda tag, end=end: (facts.annual(tag, end), None))
        bal = balances(facts, end)
        ttm = {k: fl[k][0] for k in ("operating_income", "d_and_a", "interest_expense", "income_tax", "pretax_income")}
        if i and days(annual_ends[i - 1], end) > 400:
            prev_bal = None
        annual.append({"end": end, "metrics": build_period(facts, end, fl, ep, bal, prev_bal, ttm)})
        prev_bal = bal
    annual = annual[-YEARS:]

    q_ends = facts.quarter_ends(SPINE_TAGS)
    q_flows, q_bal, quarterly = [], [], []
    for end in q_ends:
        getter = lambda tag, end=end: facts.quarter(tag, end)
        fl = flows(facts, getter)
        ep = eps(facts, lambda tag, end=end: facts.quarter(tag, end, allow_derived=False))
        bal = balances(facts, end)
        q_flows.append(fl)
        q_bal.append(bal)
        ttm = {"basis": " (trailing four quarters)"}
        n = len(q_flows)
        consecutive = n >= 4 and days(q_ends[n - 4], end) < 300
        for k in ("operating_income", "d_and_a", "interest_expense", "income_tax", "pretax_income"):
            ttm[k] = sum4([f[k][0] for f in q_flows[-4:]]) if consecutive else None
        prev = q_bal[-5] if n >= 5 and 330 <= days(q_ends[n - 5], end) <= 400 else None
        quarterly.append({"end": end, "metrics": build_period(facts, end, fl, ep, bal, prev, ttm)})
    quarterly = quarterly[-QUARTERS:]
    skip, why = not_meaningful(str(sic or ""))
    for row in annual + quarterly:
        row["metrics"] = {k: row["metrics"][k] for k in METRIC_KEYS + EXTRA_KEYS}
        for k in skip:
            row["metrics"][k] = missing(why)

    maturities = []
    if annual:
        end = annual[-1]["end"]
        for label, tag, offset in MATURITY_TAGS:
            v = facts.instant(tag, end)
            if finite(v) and v >= 0:
                when = f"12 months to {MONTHS[int(end[5:7]) - 1]} {int(end[:4]) + offset}" if offset else label
                maturities.append({"label": when, "v": v, "src": tag_src(tag)})
    return {"annual": annual, "quarterly": quarterly, "maturities": maturities,
            "maturities_as_of": annual[-1]["end"] if annual and maturities else None}
