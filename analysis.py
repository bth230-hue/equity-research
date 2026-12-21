"""Peer groups by SIC code, peer medians and ranks, rule-based research notes and data coverage."""
from datetime import date
from statistics import median
from pathlib import Path
import json
import re

from facts import METRICS, METRIC_KEYS, CORE_KEYS, TTM_METRICS, MONTHS

# EBITDA's definition inside a sentence's parentheses.
EBITDA_DEF = "operating income + reported D&A, not company-adjusted"

MIN_PEERS = 3
# Gaps this small read as "in line with peers" in research notes.
MARGIN_BAND = 0.01     # 1 percentage point, for margins and returns
LEVERAGE_BAND = 0.25   # 0.25x, for leverage ratios
BANK_SIC = {"6021", "6022", "6029", "6035", "6036"}
# Bank holding companies treated as banks even when their SIC code is not a bank code.
EXTRA_BANK_TICKERS = {"RF", "CFG", "KEY", "MTB", "HBAN", "FITB", "FCNCA", "ZION", "FHN", "EWBC", "PNFP", "WAL"}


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
            # No rank when no peer reports the metric: first of one says nothing.
            "rank": rank_of(own, vals) if own is not None and vals else None,
            "of": len(vals) + 1 if own is not None and vals else None,
        })
    return rows


# Peer medians the scenario tab shows beside each projected line, for the latest fiscal year and
# the latest trailing twelve months, so they match the starting point the reader picks.
SCENARIO_KEYS = ["revenue", "revenue_growth", "operating_margin", "operating_income", "ebitda", "fcf", "net_debt",
                 "net_debt_to_ebitda", "interest_coverage", "capex_to_revenue", "tax_rate"]


def scenario_medians(peers, by_ticker):
    out = {}
    for freq in ("annual", "ttm"):
        meds = {}
        for key in SCENARIO_KEYS:
            vals = []
            for t in peers:
                rows = by_ticker[t].get(freq) or []
                v = rows[-1]["metrics"].get(key, {}).get("v") if rows else None
                if v is not None:
                    vals.append(v)
            if vals:
                meds[key] = {"median": median(vals), "n": len(vals)}
        out[freq] = meds
    return out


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


def rank_place(r, of, nearby):
    """"ranks first", "ranks last" or "ranks 28th"; a position whose number already appears
    in `nearby` text (SIC 28) or equals the group size is given as a half or quarter instead,
    so no number repeats."""
    if r == 1:
        return "ranks first"
    if r == of:
        return "ranks last"
    if str(r) not in re.findall(r"\d+", nearby) and r != of:
        return f"ranks {ordinal(r)}"
    share = r / of
    return ("ranks in the top quarter" if share <= 0.25 else "ranks in the top half" if share <= 0.5
            else "ranks in the bottom half" if share <= 0.75 else "ranks in the bottom quarter")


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
    ebitda_def = (EBITDA_DEF if "EBIT (" not in str(cur.get("ebitda", {}).get("src", ""))
                  else "EBIT, pretax income + interest expense, + reported D&A, not company-adjusted")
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
        place = rank_place(r, of, group_label(group))
        median_text = " of " + once(pct, om_row["median"])
        matters.append(f"That margin {place} among {of} companies in its peer group ({level}), "
                       f"{side} their median{median_text}, which sets how much room the company has to absorb cost pressure.")
    nd = by_metric.get("net_debt_to_ebitda", {})
    if nd.get("value") is not None and nd.get("median") is not None:
        if abs(nd["value"] - nd["median"]) <= LEVERAGE_BAND:
            lead = (f"Cash exceeds debt by {once(times, -nd['value'])} EBITDA ({ebitda_def})" if nd["value"] < 0
                    else f"Net debt stands at {once(times, nd['value'])} EBITDA ({ebitda_def})")
            matters.append(f"{lead}, in line with the peer median of {once(times, nd['median'])}, "
                           "which affects how freely it can fund buybacks, acquisitions or a downturn.")
        elif abs(nd["value"]) < 0.05:
            matters.append("Net debt is close to zero, so leverage does not constrain its choices, while the "
                           f"peer median is {once(times, nd['median'])} EBITDA ({ebitda_def}).")
        else:
            side = "more" if nd["value"] > nd["median"] else "less"
            lead = (f"Cash exceeds debt by {once(times, -nd['value'])} EBITDA ({ebitda_def})" if nd["value"] < 0
                    else f"Net debt stands at {once(times, nd['value'])} EBITDA ({ebitda_def})")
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
    return all(rows[-1]["metrics"][k].get("v") is not None for k in CORE_KEYS)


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
    return all(m[k].get("v") is not None for k in CORE_KEYS if applies(m[k]))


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
    by_issuer = {}
    for c in companies:
        by_issuer.setdefault(c.get("cik") or c["ticker"], []).append(c)
    flagged = sum(1 for c in companies for r in (c.get("annual") or []) + (c.get("quarterly") or [])
                  for cell in r["metrics"].values() if cell.get("flag"))
    return {
        "companies": n,
        "tickers": n,
        "issuers": len(by_issuer),
        "share_class_issuers": sorted(re.sub(r"\s*\(Class \w+\)$", "", min(x["name"] for x in g))
                                      for g in by_issuer.values() if len(g) > 1),
        "flagged_checks": flagged,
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
    """Latest fiscal year against the one before, for the screener (site/data/screen.json),
    with the same fields on trailing twelve months under "ttm". Growth and margin change need
    two periods 330-400 days apart; otherwise they are None. `nm` lists the fields that are
    not meaningful for the company (leverage for banks). `lf` is the latest 10-K, 10-Q or
    earnings release."""
    row = {"t": c["ticker"], "n": c["name"], "s": c.get("sector", ""), "i": c.get("gics_industry", ""),
           **screen_fields(c.get("annual") or [])}
    ttm = screen_fields(c.get("ttm") or [])
    if ttm["end"]:
        row["ttm"] = ttm
    latest = (c.get("filings") or [None])[0]
    if latest:
        row["lf"] = {"form": latest["form"], "filed": latest["filed"], "url": latest["url"]}
    return row


def screen_fields(rows):
    last = rows[-1] if rows else None
    prev = next((r for r in reversed(rows[:-1]) if 330 <= _days(r["end"], last["end"]) <= 400), None) if last else None
    cell = lambda row, k: (row or {}).get("metrics", {}).get(k, {})
    v = lambda row, k: cell(row, k).get("v")
    rev, rev0 = v(last, "revenue"), v(prev, "revenue")
    om, om0 = v(last, "operating_margin"), v(prev, "operating_margin")
    fcf, fcf0 = v(last, "fcf"), v(prev, "fcf")
    fields = {"om": "operating_margin", "roic": "roic", "nd": "net_debt_to_ebitda", "cov": "interest_coverage",
              "fm": "fcf_margin", "fcf": "fcf"}
    nm = sorted(f for f, k in fields.items() if str(cell(last, k).get("why", "")).startswith("not meaningful"))
    if "om" in nm:
        nm.append("dm")
    same_basis = cell(last, "operating_margin").get("label") == cell(prev, "operating_margin").get("label")
    return {
        "end": last["end"] if last else None,
        "rev": rev,
        "g": (rev / rev0 - 1) if rev is not None and rev0 and rev0 > 0 else None,
        "om": om,
        "dm": (om - om0) if om is not None and om0 is not None and same_basis else None,
        "fcf": fcf,
        "fg": (fcf / fcf0 - 1) if fcf is not None and fcf0 and fcf0 > 0 else None,
        "fm": v(last, "fcf_margin"),
        "roic": v(last, "roic"),
        "nd": v(last, "net_debt_to_ebitda"),
        "cov": v(last, "interest_coverage"),
        "nm": nm,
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


# --- notes for every metric and view ----------------------------------------------------------

KINDS = {k: kind for k, _, kind in METRICS}
LABELS = {k: label for k, label, _ in METRICS}
LABELS["revenue_cagr_3y"] = "Three-year revenue CAGR"   # no digits in labels: notes never repeat a number
STOCKS = {"total_debt", "cash"}          # balance-sheet values: "at the end of" a period
TTM = set(TTM_METRICS)
LOWER_IS_BETTER = {"capex", "total_debt", "interest_expense", "net_debt_to_ebitda"}
WHY_IT_MATTERS = {
    "revenue": "which shows whether it is gaining scale against its industry",
    "gross_margin": "which sets how much pricing power and cost room it has before operating expenses",
    "operating_margin": "which sets how much room the company has to absorb cost pressure",
    "net_income": "which is the base for its dividends and buybacks",
    "eps_diluted": "which is what each shareholder's stake earns",
    "ocf": "which funds investment and shareholder returns without new borrowing",
    "capex": "which shows how much it reinvests to keep and grow the business",
    "fcf": "which sets how much it can return to shareholders or use to repay debt",
    "total_debt": "which affects how freely it can fund buybacks, acquisitions or a downturn",
    "cash": "which is its cushion against a downturn or a closed debt market",
    "interest_expense": "which shows how much of its operating profit goes to lenders",
    "roic": "which shows whether its investments earn more than they cost",
    "net_debt_to_ebitda": "which affects how freely it can fund buybacks, acquisitions or a downturn",
    "interest_coverage": "which shows how much operating profit could fall before interest is at risk",
    "revenue_growth": "which shows whether it is gaining or losing share against its industry",
    "revenue_cagr_3y": "which separates a lasting growth record from one strong year",
    "ebitda_margin": "which compares cash earnings before investment across companies with different depreciation",
    "net_margin": "which is how much of each dollar of sales reaches shareholders",
    "share_change": "which shows whether buybacks are shrinking the share count or issuance is diluting holders",
    "capex_to_revenue": "which shows how capital-intensive the business is",
    "fcf_margin": "which is how much of each dollar of sales turns into cash it can return or reinvest",
}


def eps_fmt(v, extra=0):
    return f"{'-' if v < 0 else ''}${abs(v):.{2 + extra}f}"


def fmt_for(kind):
    return {"usd": money, "pct": pct, "eps": eps_fmt, "x": times}[kind]


def quarter_label(end):
    return f"the quarter ended {MONTHS[int(end[5:7]) - 1]} {end[:4]}"


def ttm_label(end):
    return f"the twelve months to {MONTHS[int(end[5:7]) - 1]} {end[:4]}"


def year_ago(rows):
    """Index of the row about a year before the last one, or None."""
    if not rows:
        return None
    last = date.fromisoformat(rows[-1]["end"])
    for i in range(len(rows) - 2, -1, -1):
        gap = (last - date.fromisoformat(rows[i]["end"])).days
        if 340 <= gap <= 390:
            return i
        if gap > 390:
            break
    return None


def short_why(cell):
    why = str((cell or {}).get("why") or "not reported")
    return "not meaningful" if why.startswith("not meaningful") else "not standard for its industry" if why.startswith(NOT_STANDARD) \
        else "not reported" if not why.startswith("failed") else "withheld after a failed data check"


def metric_note(company, peers_rows, group, freq, key):
    """A note that follows one metric in one view (annual: the latest fiscal year against the
    one before; quarterly: the latest quarter against the same quarter a year earlier, with
    ratios on trailing four quarters). Same four parts and the same no-repeated-number rule as
    research_note."""
    rows = company.get(freq) or []
    j = year_ago(rows) if freq != "annual" else (len(rows) - 2 if len(rows) >= 2 else None)
    if j is None or not rows:
        return None
    cur, prev = rows[-1]["metrics"], rows[j]["metrics"]
    period = {"annual": fy_label, "quarterly": quarter_label, "ttm": ttm_label}[freq](rows[-1]["end"])
    v = lambda m, k: m.get(k, {}).get("v")
    seen = set()

    def once(fmt, value):
        for extra in range(4):
            text = fmt(value, extra)
            if text not in seen:
                break
        seen.add(text)
        return text

    label, kind = LABELS[key], KINDS[key]
    if key == "operating_margin" and cur.get(key, {}).get("label"):
        label = "EBIT margin"
    if key == "ebitda":
        label = "EBITDA"
    a, b = v(cur, key), v(prev, key)
    comparable = (cur.get(key, {}).get("label") or None) == (prev.get(key, {}).get("label") or None)
    lead = ""
    if a is None or b is None or not comparable:
        missing_cell = cur.get(key) if a is None else prev.get(key)
        if a is not None and b is not None:
            lead = f"{label} a year earlier is measured on a different basis, so this note follows revenue instead. "
        else:
            lead = f"{label} is {short_why(missing_cell)} for {period if a is None else 'a year earlier'}, so this note follows revenue instead. "
        if key == "revenue":
            return None
        note = metric_note(company, peers_rows, group, freq, "revenue")
        if not note:
            return None
        note["changed"] = lead + note["changed"]
        return note
    f = fmt_for(kind)
    ebitda_def = (EBITDA_DEF if "EBIT (" not in str(cur.get("ebitda", {}).get("src", ""))
                  else "EBIT, pretax income + interest expense, + reported D&A, not company-adjusted")
    named = f"Net debt / EBITDA ({ebitda_def})" if key == "net_debt_to_ebitda" else label
    if freq == "quarterly" and key in TTM:
        end = rows[-1]["end"]
        period = f"the four quarters to {MONTHS[int(end[5:7]) - 1]} {end[:4]}"

    # What changed.
    if kind in ("usd", "eps"):
        g = growth(a, b) if b and b > 0 and a >= 0 else None
        at = f"at the end of {period}" if key in STOCKS else f"in {period}"
        if freq == "ttm" and key in STOCKS:
            at = f"at the end of {MONTHS[int(rows[-1]['end'][5:7]) - 1]} {rows[-1]['end'][:4]}"
        if a == b:
            changed = f"{label} was {once(f, a)} {at}, unchanged from a year earlier."
        elif g is None:
            changed = f"{label} was {once(f, a)} {at}, against {once(f, b)} a year earlier."
        elif abs(g) < 0.0005:
            changed = f"{label} was unchanged {at} at {once(f, a)}."
        else:
            changed = f"{label} {'rose' if g > 0 else 'fell'} {once(pct, abs(g))} {at} to {once(f, a)}."
    elif kind == "pct":
        d = a - b
        word = ("widened", "narrowed") if key.endswith("margin") else ("rose", "fell")
        if abs(d) < 0.0005:
            changed = f"{label} held at {once(pct, a)} in {period}."
        else:
            changed = f"{label} {word[0] if d > 0 else word[1]} {once(pts, d)} to {once(pct, a)} in {period}."
    else:
        if abs(a - b) < 0.05:
            changed = f"{named} held near {once(times, a)} in {period}."
        else:
            changed = f"{named} {'rose' if a > b else 'fell'} to {once(times, a)} in {period}, from {once(times, b)} a year earlier."

    # What explains it: the metrics that drive this one, combined.
    gr = lambda k: growth(v(cur, k), v(prev, k))
    moved = lambda x: "rose" if x >= 0 else "fell"
    explain = []
    rev_g, oi_g, ni_g = gr("revenue"), gr("operating_income"), gr("net_income")
    om, om0, gm, gm0 = v(cur, "operating_margin"), v(prev, "operating_margin"), v(cur, "gross_margin"), v(prev, "gross_margin")
    if key in ("revenue", "operating_margin", "roic"):
        if om is not None and om0 is not None and gm is not None and gm0 is not None and key != "revenue" or \
                (key == "revenue" and om is not None and om0 is not None):
            d_om = om - om0
            if gm is not None and gm0 is not None:
                d_gm, opex = gm - gm0, (om - om0) - (gm - gm0)
                gross = "Gross margin was steady" if abs(d_gm) < 0.0005 else f"Gross margin {moved(d_gm)} {once(pts, d_gm)}"
                if abs(opex) < 0.0005:
                    explain.append(f"{gross}, and operating expenses kept pace with revenue.")
                else:
                    join = "and" if abs(d_gm) < 0.0005 or (d_gm > 0) == (opex > 0) else "but"
                    explain.append(f"{gross}, {join} operating expenses grew {'more slowly' if opex > 0 else 'faster'} than revenue.")
            elif key == "revenue":
                explain.append(f"Operating margin held at {once(pct, om)}." if abs(d_om) < 0.0005 else
                               f"Operating margin {'widened' if d_om > 0 else 'narrowed'} {once(pts, d_om)} to {once(pct, om)}.")
        if key == "roic" and oi_g is not None:
            explain.append(f"Operating income {moved(oi_g)} {once(pct, abs(oi_g))}, and the return also depends on how much capital "
                           "the business ties up in debt and equity.")
        if key == "revenue" and not explain and ni_g is not None:
            explain.append(f"Net income {moved(ni_g)} {once(pct, abs(ni_g))}.")
    elif key == "gross_margin":
        gp_g = gr("gross_profit")
        if gp_g is not None and rev_g is not None:
            explain.append(f"Gross profit {moved(gp_g)} {once(pct, abs(gp_g))} while revenue {moved(rev_g)} {once(pct, abs(rev_g))}, "
                           f"so cost of revenue grew {'more slowly' if gp_g > rev_g else 'faster'} than sales.")
    elif key == "net_income":
        if oi_g is not None:
            explain.append(f"Operating income {moved(oi_g)} {once(pct, abs(oi_g))}"
                           + (f" on revenue that {moved(rev_g)} {once(pct, abs(rev_g))}" if rev_g is not None else "") + ".")
        ie_g = gr("interest_expense")
        if ie_g is not None:
            explain.append(f"Interest expense {moved(ie_g)} {once(pct, abs(ie_g))}.")
    elif key == "eps_diluted":
        eg = gr("eps_diluted")
        if ni_g is not None and eg is not None:
            side = "faster" if eg > ni_g else "more slowly"
            shares = "fell" if eg > ni_g else "rose"
            explain.append(f"Net income {moved(ni_g)} {once(pct, abs(ni_g))}, and EPS moved {side} because the diluted share count {shares}.")
    elif key == "ocf":
        ni = v(cur, "net_income")
        if ni and ni > 0:
            explain.append(f"Operating cash flow came to {once(pct, a / ni)} of net income"
                           + (f", which {moved(ni_g)} {once(pct, abs(ni_g))}" if ni_g is not None else "") + "; the gap is working capital and non-cash items.")
    elif key == "capex":
        rev, rev0 = v(cur, "revenue"), v(prev, "revenue")
        if rev and rev0:
            explain.append(f"Capital spending equalled {once(pct, a / rev)} of revenue, against {once(pct, b / rev0)} a year earlier.")
        og = gr("ocf")
        if og is not None:
            explain.append(f"Operating cash flow {moved(og)} {once(pct, abs(og))}.")
    elif key == "fcf":
        og, cg = gr("ocf"), gr("capex")
        if og is not None and cg is not None:
            explain.append(f"Operating cash flow {moved(og)} {once(pct, abs(og))} while capital spending {moved(cg)} {once(pct, abs(cg))}.")
    elif key in ("total_debt", "interest_expense"):
        other = "interest_expense" if key == "total_debt" else "total_debt"
        og = gr(other)
        if og is not None:
            explain.append(f"{LABELS[other]} {moved(og)} {once(pct, abs(og))}"
                           + (" over the same period." if other == "interest_expense" else " over the year."))
        if freq != "quarterly":
            d, i = v(cur, "total_debt"), v(cur, "interest_expense")
            if d and i and d > 0:
                explain.append(f"Interest expense over year-end debt implies a rate of {once(pct, i / d)}.")
    elif key == "cash":
        fcf, dg = v(cur, "fcf"), gr("total_debt")
        if fcf is not None:
            explain.append(f"Free cash flow was {once(money, fcf)}"
                           + (f", and total debt {moved(dg)} {once(pct, abs(dg))}" if dg is not None else "")
                           + "; buybacks, dividends and acquisitions account for the rest.")
    elif key == "net_debt_to_ebitda":
        nd, nd0, eg = v(cur, "net_debt"), v(prev, "net_debt"), gr("ebitda")
        if nd is not None and nd0 is not None:
            explain.append(f"Net debt {'rose' if nd > nd0 else 'fell'} to {once(money, nd)}"
                           + (f", while EBITDA {moved(eg)} {once(pct, abs(eg))}" if eg is not None else "")
                           + ".")
    elif key == "interest_coverage":
        ig = gr("interest_expense")
        if oi_g is not None and ig is not None:
            explain.append(f"Operating income {moved(oi_g)} {once(pct, abs(oi_g))} while interest expense {moved(ig)} {once(pct, abs(ig))}.")
    elif key == "revenue_growth":
        rev = v(cur, "revenue")
        if rev is not None:
            explain.append(f"Revenue reached {once(money, rev)}"
                           + (f", and operating margin {'widened' if om > om0 else 'narrowed' if om < om0 else 'held'}"
                              + (f" {once(pts, om - om0)}" if om != om0 else "") if om is not None and om0 is not None else "") + ".")
    elif key == "revenue_cagr_3y":
        g1 = v(cur, "revenue_growth")
        if g1 is not None:
            explain.append(f"The latest year-on-year growth was {once(pct, g1)}, "
                           f"{'above' if g1 > a else 'below'} the three-year pace.")
    elif key in ("net_margin", "ebitda_margin"):
        if om is not None and om0 is not None:
            explain.append(f"Operating margin {'widened' if om >= om0 else 'narrowed'} {once(pts, om - om0)}"
                           + ("; interest, tax and other items account for the rest." if key == "net_margin"
                              else "; the rest is the change in depreciation and amortization relative to revenue."))
    elif key == "share_change":
        eg = gr("eps_diluted")
        if eg is not None and ni_g is not None:
            explain.append(f"Diluted EPS {moved(eg)} {once(pct, abs(eg))} against net income that {moved(ni_g)} {once(pct, abs(ni_g))}.")
    elif key == "capex_to_revenue":
        cg = gr("capex")
        if cg is not None and rev_g is not None:
            explain.append(f"Capital spending {moved(cg)} {once(pct, abs(cg))} while revenue {moved(rev_g)} {once(pct, abs(rev_g))}.")
    elif key == "fcf_margin":
        og, cg = gr("ocf"), gr("capex")
        if og is not None and cg is not None:
            explain.append(f"Operating cash flow {moved(og)} {once(pct, abs(og))} while capital spending {moved(cg)} {once(pct, abs(cg))}"
                           + (f", against revenue that {moved(rev_g)} {once(pct, abs(rev_g))}" if rev_g is not None else "") + ".")
    if not explain:
        explain.append("The filings do not report the related detail needed to explain the change.")

    # Why it matters: the latest fiscal year against peers.
    row = {r["metric"]: r for r in peers_rows}.get(key, {})
    matters = []
    own, med = row.get("value"), row.get("median")
    if own is not None and med is not None and row.get("peer_count"):
        if kind == "pct":
            side = "in line with" if abs(own - med) <= MARGIN_BAND else ("above" if own > med else "below")
        elif kind == "x":
            side = "in line with" if abs(own - med) <= LEVERAGE_BAND else ("above" if own > med else "below")
        else:
            side = "in line with" if med and abs(own / med - 1) <= 0.1 else ("above" if own > med else "below")
        r, of = row["rank"], row["of"]
        place = rank_place(r, of, group_label(group))
        intro = "In the latest fiscal year, its " if freq != "annual" else "Its "
        matters.append(f"{intro}{label[0].lower() + label[1:] if label[:2] != 'RO' and label[:3] != 'EBI' and label[:3] != 'EPS' else label} "
                       f"{place} among {of} companies in its peer group ({group_label(group)}), {side} their median of "
                       f"{once(fmt_for(kind), med)}, {WHY_IT_MATTERS[key]}.")
    else:
        matters.append(f"Too few peers report it to place the result against the industry; it matters because it is the measure "
                       f"{WHY_IT_MATTERS[key].removeprefix('which ')}.")

    # One question, for this metric.
    up = a > b
    nd_v = v(cur, "net_debt_to_ebitda")
    due = max(company.get("maturities") or [], key=lambda m: m["v"], default=None)
    refi = (f" coming due in the year to {due['label'].split(' to ')[1]}" if due and due["label"].startswith("12") else "")
    bank = (company.get("sic") or "")[:2] in ("60", "61", "62")
    questions = {
        "revenue": "Is the revenue decline from volume or price, and has it stopped in the latest quarter?" if not up
                   else "Which business line drove the revenue growth, and is it continuing in the latest quarter?",
        "gross_margin": "Did the gross margin gain come from pricing, mix or input costs, and which part is likely to last?" if up
                        else "Which input costs or pricing changes drove the gross margin decline, and how much will reverse?",
        "operating_margin": "Did the margin gain come from pricing, mix or cost cuts, and which part is likely to last?" if up
                            else "Which costs drove the margin decline, and how much of it does management expect to reverse?",
        "net_income": "How much of the change in net income came from net interest income, and how much from credit costs?" if bank
                      else "How much of the change in net income came from operations rather than one-time items, interest or tax?",
        "eps_diluted": "How much of the change in EPS came from buybacks rather than growth in earnings?",
        "ocf": "Which working capital items drove operating cash flow, and are they likely to reverse?",
        "capex": "Which projects are behind the capital spending, and when should they start adding to operating cash flow?",
        "fcf": "How will management split the free cash flow between buybacks, dividends, acquisitions and debt repayment?",
        "total_debt": f"How will the company refinance the debt{refi}, and at what interest rate?",
        "cash": "What does management plan to do with the cash balance, and how much does the business need to keep on hand?",
        "interest_expense": f"How will the company refinance the debt{refi}, and at what interest rate?",
        "roic": "Which businesses drive the change in returns, and do new investments earn more than the cost of capital?",
        "net_debt_to_ebitda": (f"How will the company refinance the debt{refi}, and at what interest rate?" if nd_v is not None and nd_v > 3
                               else "What leverage does management target, and what would it use the borrowing room for?"),
        "interest_coverage": "How would coverage hold up if debt is refinanced at today's interest rates?",
        "revenue_growth": ("What is driving the faster growth, and how much of it comes from acquisitions?" if up
                           else "What slowed growth, and does management expect it to recover?"),
        "revenue_cagr_3y": "Which businesses have driven three years of growth, and can they keep that pace?",
        "ebitda_margin": "How much of the EBITDA margin change came from pricing rather than costs?",
        "net_margin": "How much of the net margin change came from operations rather than interest, tax or one-time items?",
        "share_change": "How much is the company spending on buybacks, and how much stock-based pay offsets them?",
        "capex_to_revenue": "Is the capital spending for growth or upkeep, and when should it return to its usual share of revenue?",
        "fcf_margin": "How much of the free cash flow margin is likely to last once working capital normalizes?",
    }
    return {"changed": changed, "explains": " ".join(explain), "matters": " ".join(matters), "question": questions[key]}


def all_notes(company, peers_rows, group):
    """{freq: {metric: note}} for every metric and view; the annual revenue note is the overview
    note from research_note."""
    out = {}
    for freq in ("annual", "quarterly", "ttm"):
        out[freq] = {}
        for key in METRIC_KEYS:
            n = (research_note(company, peers_rows, group) if (freq, key) == ("annual", "revenue")
                 else metric_note(company, peers_rows, group, freq, key))
            if n:
                out[freq][key] = n
    return out


# --- financial flags ----------------------------------------------------------------------------

FLAG_RULES = [
    ("margin_squeeze", "Revenue up while operating margin fell"),
    ("earnings_vs_cash", "Net income up while free cash flow fell"),
    ("debt_outpacing_ebitda", "Debt growing faster than EBITDA"),
    ("eps_vs_net_income", "EPS growing much faster than net income"),
    ("coverage_falling", "Interest coverage down two periods in a row"),
]
MARGIN_DROP = 0.005      # operating margin down at least 0.5 points
FCF_DROP = 0.05          # free cash flow down at least 5%
GROWTH_GAP = 0.05        # 5 percentage points between two growth rates


def short_period(end, freq):
    return {"annual": "FY ", "quarterly": "Q ", "ttm": "TTM "}[freq] + f"{MONTHS[int(end[5:7]) - 1]} {end[:4]}"


def financial_flags(company):
    """Rule-based flags for each view: the latest period against the same period a year
    earlier (coverage: the last three periods). Each flag carries the numbers behind it."""
    out = {}
    for freq in ("annual", "quarterly", "ttm"):
        rows = company.get(freq) or []
        flags = []
        j = year_ago(rows) if freq != "annual" else (
            len(rows) - 2 if len(rows) >= 2 and 330 <= (date.fromisoformat(rows[-1]["end"]) - date.fromisoformat(rows[-2]["end"])).days <= 400 else None)
        if rows and j is not None:
            cur, prev = rows[-1]["metrics"], rows[j]["metrics"]
            now, then = short_period(rows[-1]["end"], freq), short_period(rows[j]["end"], freq)
            v = lambda m, k: m.get(k, {}).get("v")
            g = lambda k: growth(v(cur, k), v(prev, k))
            ttm = " (trailing four quarters)" if freq == "quarterly" else ""

            def add(rule, numbers, detail):
                flags.append({"rule": rule, "title": dict(FLAG_RULES)[rule], "detail": detail,
                              "numbers": numbers, "periods": [then, now]})

            def pair(label, k, fmt, suffix=""):
                return {"label": label + suffix, "before": fmt(v(prev, k)), "after": fmt(v(cur, k))}

            rg, om, om0 = g("revenue"), v(cur, "operating_margin"), v(prev, "operating_margin")
            if rg is not None and rg > 0 and om is not None and om0 is not None and om0 - om >= MARGIN_DROP \
                    and (cur["operating_margin"].get("label") == prev["operating_margin"].get("label")):
                add("margin_squeeze", [pair("Revenue", "revenue", money), pair("Operating margin", "operating_margin", pct)],
                    f"Revenue rose {pct(rg)} but operating margin fell {pts(om0 - om)}, so costs grew faster than sales.")
            ng, f1, f0 = g("net_income"), v(cur, "fcf"), v(prev, "fcf")
            if ng is not None and ng > 0 and f1 is not None and f0 is not None and f0 - f1 > FCF_DROP * abs(f0):
                add("earnings_vs_cash", [pair("Net income", "net_income", money), pair("Free cash flow", "fcf", money)],
                    f"Net income rose {pct(ng)} while free cash flow fell {money(f0 - f1)}: check working capital and capital spending.")
            dg, e1, e0 = g("total_debt"), v(cur, "ebitda"), v(prev, "ebitda")
            eg = growth(e1, e0) if e1 and e0 and e1 > 0 and e0 > 0 else None
            if dg is not None and dg > GROWTH_GAP and eg is not None and dg - eg > GROWTH_GAP:
                add("debt_outpacing_ebitda", [pair("Total debt", "total_debt", money), pair("EBITDA", "ebitda", money, ttm)],
                    f"Total debt rose {pct(dg)} while EBITDA {'rose' if eg >= 0 else 'fell'} {pct(abs(eg))}, so leverage is rising.")
            pg = g("eps_diluted")
            if pg is not None and ng is not None and v(prev, "eps_diluted") > 0 and v(prev, "net_income") > 0 \
                    and pg > 0 and pg - ng > GROWTH_GAP:
                nums = [pair("Diluted EPS", "eps_diluted", eps_fmt), pair("Net income", "net_income", money)]
                if v(cur, "share_change") is not None:
                    nums.append({"label": "Diluted share count change", "before": "", "after": pct(v(cur, "share_change"))})
                add("eps_vs_net_income", nums,
                    f"Diluted EPS rose {pct(pg)} against net income growth of {pct(ng)}; a shrinking share count (buybacks) explains the gap.")
        # Coverage: three consecutive periods, each lower than the one before.
        cov = [(r["end"], r["metrics"].get("interest_coverage", {}).get("v")) for r in rows[-3:]]
        step = (330, 400) if freq == "annual" else (75, 105)  # TTM: consecutive quarter-ends
        if len(cov) == 3 and all(x is not None for _, x in cov) and cov[0][1] > cov[1][1] > cov[2][1] and all(
                step[0] <= (date.fromisoformat(b[0]) - date.fromisoformat(a[0])).days <= step[1] for a, b in zip(cov, cov[1:])):
            flags.append({"rule": "coverage_falling", "title": dict(FLAG_RULES)["coverage_falling"],
                          "detail": "Operating income covers interest expense fewer times each period.",
                          "numbers": [{"label": "Interest coverage" + (" (trailing four quarters)" if freq == "quarterly" else ""),
                                       "series": [[short_period(e, freq), times(x)] for e, x in cov]}],
                          "periods": [short_period(cov[0][0], freq), short_period(cov[2][0], freq)]})
        out[freq] = flags
    return out
