"""Peer groups by SIC code, peer medians and ranks, rule-based research notes and data coverage."""
from datetime import date
from statistics import median
from pathlib import Path
import json

from facts import METRICS, METRIC_KEYS, MONTHS

MIN_PEERS = 3
# Gaps this small read as "in line with peers" in research notes.
MARGIN_BAND = 0.01     # 1 percentage point, for margins and returns
LEVERAGE_BAND = 0.25   # 0.25x, for leverage ratios
BANK_SIC = {"6021", "6022", "6029", "6035", "6036"}
BANK_MONITOR = "https://bth230-hue.github.io/regional-bank-monitor/"
# Tickers of the parents covered by Regional Bank Monitor.
BANK_MONITOR_TICKERS = {"RF", "CFG", "KEY", "MTB", "HBAN", "FITB", "FCNCA", "ZION", "FHN", "EWBC", "PNFP", "WAL"}


def latest(company, key):
    rows = company.get("annual") or []
    if not rows:
        return None
    return rows[-1]["metrics"].get(key, {}).get("v")


LEVELS = [
    ("gics_sub_industry", "GICS sub-industry", lambda c: c.get("industry") or None),
    ("gics_industry", "GICS industry", lambda c: c.get("gics_industry") or None),
    ("sic4", "SIC code", lambda c: (c.get("sic") or "")[:4] if len(c.get("sic") or "") >= 4 else None),
    ("sic3", "3-digit SIC group", lambda c: (c.get("sic") or "")[:3] if len(c.get("sic") or "") >= 3 else None),
    ("sic2", "2-digit SIC group", lambda c: (c.get("sic") or "")[:2] if len(c.get("sic") or "") >= 2 else None),
]


def group_name(basis, key):
    return f"SIC {key}" if basis.startswith("sic") else key


def peer_groups(companies):
    """For each ticker, its peers and the grouping used.

    Peers share the company's GICS sub-industry. When fewer than three other companies do, the
    group falls back to the GICS industry, then to the SIC code (4, 3 and 2 digits). If no
    grouping reaches three peers, the largest one is used, the earliest on a tie. The company
    itself is never its own peer. `tried` lists each grouping looked at, with its peer count."""
    # One ticker per issuer: share classes (GOOG/GOOGL, FOX/FOXA, NWS/NWSA) share a CIK, are never
    # each other's peers, and count once, as the alphabetically first ticker, in other groups.
    issuer = lambda c: c.get("cik") or c["ticker"]
    first = {}
    for c in sorted(companies, key=lambda c: c["ticker"]):
        first.setdefault(issuer(c), c["ticker"])
    out = {}
    for c in companies:
        tried, best = [], None
        for basis, label, key_of in LEVELS:
            key = key_of(c)
            if not key:
                continue
            tickers = sorted(o["ticker"] for o in companies if issuer(o) != issuer(c)
                             and first[issuer(o)] == o["ticker"] and key_of(o) == key)
            group = {"basis": basis, "label": label, "name": group_name(basis, key), "tickers": tickers}
            tried.append({"label": label, "name": group["name"], "peers": len(tickers)})
            if best is None or len(tickers) > len(best["tickers"]):
                best = group
            if len(tickers) >= MIN_PEERS:
                best = group
                break
        best = best or {"basis": None, "label": None, "name": None, "tickers": []}
        best["tried"] = tried
        out[c["ticker"]] = best
    return out


def rank_of(value, others):
    """Rank among the company and its peers, highest first; ties share a rank."""
    return 1 + sum(1 for o in others if o > value)


def peer_table(company, peers, by_ticker):
    rows = []
    for key in METRIC_KEYS:
        own = latest(company, key)
        vals = [v for v in (latest(by_ticker[t], key) for t in peers) if v is not None]
        rows.append({
            "metric": key,
            "value": own,
            "median": median(vals) if vals else None,
            "peer_count": len(vals),
            "rank": rank_of(own, vals) if own is not None else None,
            "of": len(vals) + 1 if own is not None else None,
        })
    return rows


# --- formatting for notes -------------------------------------------------------------------

def money(v, extra=0):
    a = abs(v)
    sign = "-" if v < 0 else ""
    if a >= 1e12:
        return f"{sign}${a / 1e12:.{2 + extra}f} trillion"
    if a >= 1e9:
        return f"{sign}${a / 1e9:.{1 + extra}f} billion"
    if a >= 1e6:
        return f"{sign}${a / 1e6:.{extra}f} million"
    return f"{sign}${a:,.0f}"


def pct(v, extra=0):
    return f"{v * 100:.{1 + extra}f}%"


def pts(v, extra=0):
    return f"{abs(v) * 100:.{1 + extra}f} points"


def times(v, extra=0):
    return f"{v:.{1 + extra}f}x"


def fy_label(end):
    return f"the fiscal year ended {MONTHS[int(end[5:7]) - 1]} {end[:4]}"


def growth(a, b):
    if a is None or b is None or b <= 0:
        return None
    return a / b - 1


def ordinal(n):
    words = {2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth",
             9: "ninth", 10: "tenth"}
    if n in words:
        return words[n]
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def group_label(group):
    if not group.get("basis"):
        return "its industry"
    if group["basis"].startswith("sic"):
        return group["name"]
    return f"{group['label']} {group['name']}"


def relation(shown, other, higher, up, down):
    """Word for how a value compares with another, "in line with" when they look the same."""
    if shown == other:
        return "in line with"
    return up if higher else down


def research_note(company, peers_rows, group):
    """Four parts: what changed, what explains it, why it matters, and one question.

    Built from rules over the latest two fiscal years. No number appears twice."""
    rows = company.get("annual") or []
    if len(rows) < 2:
        return None
    cur, prev = rows[-1]["metrics"], rows[-2]["metrics"]
    seen = set()

    def once(fmt, value):
        """Format a number so that it differs from every number already in the note,
        adding a decimal place when two figures would otherwise read the same."""
        for extra in range(4):
            text = fmt(value, extra)
            if text not in seen:
                break
        seen.add(text)
        return text

    v = lambda m, k: m.get(k, {}).get("v")
    period = fy_label(rows[-1]["end"])
    rev, rev0 = v(cur, "revenue"), v(prev, "revenue")
    g = growth(rev, rev0)
    om, om0 = v(cur, "operating_margin"), v(prev, "operating_margin")
    gm, gm0 = v(cur, "gross_margin"), v(prev, "gross_margin")
    ni, ni0 = v(cur, "net_income"), v(prev, "net_income")
    d_om = om - om0 if om is not None and om0 is not None else None
    margin_name = "EBIT margin" if cur.get("operating_margin", {}).get("label") else "operating margin"
    if (cur.get("operating_margin", {}).get("label") or None) != (prev.get("operating_margin", {}).get("label") or None):
        d_om = None  # do not compare an EBIT margin with an operating margin
    d_gm = gm - gm0 if gm is not None and gm0 is not None else None

    # What changed.
    if g is not None and d_om is not None:
        verb = "grew" if g >= 0 else "fell"
        mv = "widened" if d_om > 0.0005 else ("narrowed" if d_om < -0.0005 else "held")
        changed = (f"Revenue {verb} {once(pct, abs(g))} in {period} to {once(money, rev)}, and {margin_name} "
                   + (f"{mv} {once(pts, d_om)} to {once(pct, om)}." if mv != "held"
                      else f"held at {once(pct, om)}."))
    elif g is not None:
        verb = "grew" if g >= 0 else "fell"
        changed = f"Revenue {verb} {once(pct, abs(g))} in {period} to {once(money, rev)}."
    elif ni is not None and ni0 is not None:
        changed = f"Net income was {once(money, ni)} in {period}, against {once(money, ni0)} a year earlier."
    else:
        return None

    # What explains it: related metrics together.
    explain = []
    if d_om is not None and d_gm is not None:
        opex = d_om - d_gm
        if abs(d_gm) < 0.0005:
            gross = "Gross margin was steady"
        else:
            gross = f"Gross margin {'rose' if d_gm > 0 else 'fell'} {once(pts, d_gm)}"
        if abs(opex) < 0.0005:
            explain.append(f"{gross}, and operating expenses kept pace with revenue.")
        else:
            join = "and" if abs(d_gm) < 0.0005 or (d_gm > 0) == (opex > 0) else "but"
            cost = "grew more slowly than revenue" if opex > 0 else "grew faster than revenue"
            effect = "added" if opex > 0 else "took"
            prep = "to" if opex > 0 else "from"
            size = once(pts, opex)
            explain.append(f"{gross}, {join} operating expenses {cost} and {effect} {size} {prep} {margin_name}.")
    elif d_om is not None and g is not None:
        oi, oi0 = v(cur, "operating_income"), v(prev, "operating_income")
        og = growth(oi, oi0)
        if og is not None:
            explain.append(f"Operating income {'grew' if og >= 0 else 'fell'} {once(pct, abs(og))}, "
                           f"{'better' if og > g else 'worse'} than revenue; the filings do not report a gross margin to split the cost side.")
    ocf, ocf0 = v(cur, "ocf"), v(prev, "ocf")
    cap, cap0 = v(cur, "capex"), v(prev, "capex")
    fcf = v(cur, "fcf")
    og, cg = growth(ocf, ocf0), growth(cap, cap0)
    if fcf is not None and og is not None and cg is not None:
        explain.append(f"Free cash flow came to {once(money, fcf)}: operating cash flow "
                       f"{'rose' if og >= 0 else 'fell'} {once(pct, abs(og))} while capital spending "
                       f"{'rose' if cg >= 0 else 'fell'} {once(pct, abs(cg))}.")
    elif ni is not None and ni0 is not None and g is not None:
        ng = growth(ni, ni0)
        if ng is not None:
            explain.append(f"Net income {'rose' if ng >= 0 else 'fell'} {once(pct, abs(ng))}.")
    if not explain:
        explain.append("The filings do not report the margin and cash-flow detail needed to explain the change.")

    # Why it matters: position against peers.
    by_metric = {r["metric"]: r for r in peers_rows}
    matters = []
    level = group_label(group)
    om_row = by_metric.get("operating_margin", {})
    if om is not None and om_row.get("median") is not None:
        side = "in line with" if abs(om - om_row["median"]) <= MARGIN_BAND else ("above" if om > om_row["median"] else "below")
        r, of = om_row["rank"], om_row["of"]
        place = ("ranks first" if r == 1 else "ranks last" if r == of else f"ranks {ordinal(r)}")
        median_text = " of " + once(pct, om_row["median"])
        matters.append(f"That margin {place} among {of} companies in its peer group ({level}), "
                       f"{side} their median{median_text}, which sets how much room the company has to absorb cost pressure.")
    nd = by_metric.get("net_debt_to_ebitda", {})
    if nd.get("value") is not None and nd.get("median") is not None:
        if abs(nd["value"] - nd["median"]) <= LEVERAGE_BAND:
            lead = (f"Cash exceeds debt by {once(times, -nd['value'])} EBITDA" if nd["value"] < 0
                    else f"Net debt stands at {once(times, nd['value'])} EBITDA")
            matters.append(f"{lead}, in line with the peer median of {once(times, nd['median'])}, "
                           "which affects how freely it can fund buybacks, acquisitions or a downturn.")
        elif abs(nd["value"]) < 0.05:
            matters.append("Net debt is close to zero, so leverage does not constrain its choices, while the "
                           f"peer median is {once(times, nd['median'])} EBITDA.")
        else:
            side = "more" if nd["value"] > nd["median"] else "less"
            lead = (f"Cash exceeds debt by {once(times, -nd['value'])} EBITDA" if nd["value"] < 0
                    else f"Net debt stands at {once(times, nd['value'])} EBITDA")
            matters.append(f"{lead}, {side} leverage than the peer median"
                           f" of {once(times, nd['median'])}, which affects how freely it can fund buybacks, acquisitions or a downturn.")
    elif v(cur, "net_debt") is not None and v(cur, "net_debt") < 0:
        matters.append("Cash exceeds debt, so leverage does not constrain its choices.")
    if not matters:
        matters.append("Too few peers report comparable figures to place the result against the industry.")

    # One question.
    nd_v = v(cur, "net_debt_to_ebitda")
    if (company.get("sic") or "")[:2] in ("60", "61", "62"):
        q = "How much of the change in earnings came from net interest income, and how much from credit costs?"
    elif fcf is not None and og is not None and cg is not None and cg > 0 and cg - og > 0.10 and fcf < (v(prev, "fcf") or fcf):
        q = "Which projects are behind the higher capital spending, and when should they start adding to operating cash flow?"
    elif nd_v is not None and nd_v > 3:
        due = max(company.get("maturities") or [], key=lambda m: m["v"], default=None)
        when = (f" coming due in the year to {due['label'].split(' to ')[1]}"
                if due and due["label"].startswith("12") else "")
        q = f"How will the company refinance the debt{when}, and at what interest rate?"
    elif d_om is not None and d_om < -0.02:
        q = "Which costs drove the margin decline, and how much of it does management expect to reverse?"
    elif d_om is not None and d_om > 0.02:
        q = "Did the margin gain come from pricing, mix or cost cuts, and which part is likely to last?"
    elif g is not None and g < 0:
        q = "Is the revenue decline from volume or price, and has it stopped in the latest quarter?"
    elif om is not None and om_row.get("median") is not None:
        q = f"What would have to change for the company to move its {margin_name} relative to the peer median?"
    else:
        q = "Which business line drove the change in revenue, and is that trend continuing in the latest quarter?"
    return {"changed": changed, "explains": " ".join(explain), "matters": " ".join(matters), "question": q}


def complete(company):
    rows = company.get("annual") or []
    if not rows:
        return False
    return all(rows[-1]["metrics"][k].get("v") is not None for k in METRIC_KEYS)


NOT_STANDARD = "not standard for this industry"
GROSS_MARGIN_MIN_SHARE = 0.25


def applies(cell):
    """A metric applies unless it is marked not meaningful for this kind of company, or not
    standard for its industry."""
    why = str(cell.get("why", ""))
    return not (why.startswith("not meaningful") or why.startswith(NOT_STANDARD))


GROSS_MARGIN_LIST = Path(__file__).resolve().parent / "gross_margin_not_standard.json"


def gross_margin_groups(path=GROSS_MARGIN_LIST):
    return json.loads(Path(path).read_text(encoding="utf-8"))["groups"]


def not_standard_group(c, groups):
    """The listed group (with its reason) that covers this company, or None."""
    for g in groups:
        if g.get("sector") and c.get("sector") == g["sector"] and c.get("gics_industry") not in g.get("except_industries", []):
            return g
        if c.get("gics_industry") in g.get("industries", []) or c.get("industry") in g.get("sub_industries", []):
            return g
    return None


def mark_gross_margin_not_standard(companies, groups=None):
    """Gross margin reads "not standard for this industry":

    - for every company in an industry listed in gross_margin_not_standard.json, reported or
      not, with the listed reason stored on the company (`gross_margin_reason`); and
    - elsewhere, where fewer than 25% of a GICS industry's own companies report a gross margin
      (cost of revenue) for their latest fiscal year; then only missing values are marked.
    Returns {group or industry: share of its companies reporting}."""
    groups = gross_margin_groups() if groups is None else groups

    def share(members):
        cells = [c["annual"][-1]["metrics"]["gross_margin"] for c in members]
        eligible = [x for x in cells if not str(x.get("why", "")).startswith("not meaningful")]
        return sum(1 for x in eligible if x.get("v") is not None) / len(eligible) if eligible else None

    def mark(c, replace_values):
        for row in (c.get("annual") or []) + (c.get("quarterly") or []):
            for key in ("gross_margin", "gross_profit"):
                cell = row["metrics"].get(key)
                if cell is None or str(cell.get("why", "")).startswith("not meaningful"):
                    continue
                if replace_values or (cell.get("v") is None and str(cell.get("why", "")).startswith("not reported")):
                    row["metrics"][key] = {"v": None, "why": NOT_STANDARD}

    with_data = [c for c in companies if c.get("annual")]
    marked, listed, by_industry = {}, {}, {}
    for c in with_data:
        g = not_standard_group(c, groups)
        if g:
            listed.setdefault(g["name"], []).append(c)
            c["gross_margin_reason"] = g["reason"]
        elif c.get("gics_industry"):
            by_industry.setdefault(c["gics_industry"], []).append(c)
    for name, members in listed.items():
        marked[name + " (listed)"] = share(members)
        for c in members:
            mark(c, True)
    for industry, members in by_industry.items():
        sh = share(members)
        if sh is None or sh >= GROSS_MARGIN_MIN_SHARE:
            continue
        marked[industry] = sh
        for c in members:
            mark(c, False)
            if c["annual"][-1]["metrics"]["gross_margin"].get("why") == NOT_STANDARD:
                c["gross_margin_reason"] = (f"Fewer than a quarter of S&P 500 companies in {industry} "
                                        "report cost of revenue.")
    return marked


def complete_for_industry(company):
    """Every metric that applies to the company is reported for its latest fiscal year."""
    rows = company.get("annual") or []
    if not rows:
        return False
    m = rows[-1]["metrics"]
    return all(m[k].get("v") is not None for k in METRIC_KEYS if applies(m[k]))


def coverage(companies):
    """Share of companies whose latest fiscal year has each metric, and every metric."""
    n = len(companies)
    per = {}
    for key, label, _ in METRICS:
        have = sum(1 for c in companies if latest(c, key) is not None)
        applicable = sum(1 for c in companies if c.get("annual") and applies(c["annual"][-1]["metrics"][key]))
        per[key] = {"label": label, "count": have, "share": have / n if n else 0,
                    "applies": applicable, "share_where_applies": have / applicable if applicable else 0}
    full = sum(1 for c in companies if complete(c))
    fails = sum(1 for c in companies for r in (c.get("annual") or []) + (c.get("quarterly") or [])
                for cell in r["metrics"].values() if str(cell.get("why", "")).startswith("failed check"))
    non_fin = [c for c in companies if not (c.get("sic") or "").startswith(("60", "61", "62", "63", "64", "67"))]
    full_nf = sum(1 for c in non_fin if complete(c))
    sectors = {}
    for c in companies:
        sec = sectors.setdefault(c.get("sector") or "Unknown", {"companies": 0, "complete": 0})
        sec["companies"] += 1
        sec["complete"] += complete_for_industry(c)
    for sec in sectors.values():
        sec["share"] = sec["complete"] / sec["companies"]
    fit = sum(1 for c in companies if complete_for_industry(c))
    return {
        "companies": n,
        "complete_for_industry": fit,
        "complete_for_industry_share": fit / n if n else 0,
        "by_sector": dict(sorted(sectors.items())),
        "complete": full,
        "complete_share": full / n if n else 0,
        "non_financial": len(non_fin),
        "non_financial_complete": full_nf,
        "non_financial_complete_share": full_nf / len(non_fin) if non_fin else 0,
        "with_annual_data": sum(1 for c in companies if c.get("annual")),
        "failed_checks": fails,
        "metrics": per,
    }


def screen_row(c):
    """Latest fiscal year against the one before, for the screener (site/data/screen.json).
    Growth and margin change need two fiscal years 330-400 days apart; otherwise they are None."""
    rows = c.get("annual") or []
    last = rows[-1] if rows else None
    prev = rows[-2] if len(rows) > 1 and 330 <= _days(rows[-2]["end"], rows[-1]["end"]) <= 400 else None
    v = lambda row, k: (row or {}).get("metrics", {}).get(k, {}).get("v")
    rev, rev0 = v(last, "revenue"), v(prev, "revenue")
    om, om0 = v(last, "operating_margin"), v(prev, "operating_margin")
    fcf = v(last, "fcf")
    return {
        "t": c["ticker"], "n": c["name"], "s": c.get("sector", ""), "i": c.get("gics_industry", ""),
        "end": last["end"] if last else None,
        "rev": rev,
        "g": (rev / rev0 - 1) if rev is not None and rev0 and rev0 > 0 else None,
        "om": om,
        "dm": (om - om0) if om is not None and om0 is not None else None,
        "fcf": fcf,
        "nd": v(last, "net_debt_to_ebitda"),
    }


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


OUTLIER_HIGH, OUTLIER_LOW = 1.8, 0.45


def quarter_outliers(c, key="revenue"):
    """Quarters more than 1.8x or below 0.45x the company's median quarter, each marked as
    derived (from year-to-date or annual figures) or reported."""
    cells = [(r["end"], r["metrics"][key]) for r in c.get("quarterly") or []]
    vals = [x["v"] for _, x in cells if x.get("v") is not None]
    if len(vals) < 4:
        return []
    mid = median(vals)
    if mid <= 0:
        return []
    out = []
    for end, x in cells:
        v = x.get("v")
        if v is None or OUTLIER_LOW * mid <= v <= OUTLIER_HIGH * mid:
            continue
        out.append({"ticker": c["ticker"], "metric": key, "end": end, "v": v, "median": mid,
                    "ratio": round(v / mid, 2), "derived": " less " in x.get("src", ""),
                    "label": x.get("label"), "src": x.get("src", "")})
    return out
