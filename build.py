"""Build the equity research site data from SEC EDGAR.

    python build.py            # fetch every S&P 500 company from SEC and write site/data
    python build.py --limit 20 # only the first 20 tickers (for a quick check)
    python build.py --tickers AAPL,MSFT
    python build.py --cache /tmp/sec     # keep raw SEC responses and reuse them on the next run

The SEC asks automated clients to identify themselves: set SEC_USER_AGENT to a name and
contact address, for example "Example Research admin@example.com". See
https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data

Writes:
  site/data/index.json          ticker, name, sector and SIC for the search box
  site/data/companies/T.json    one file per ticker: metrics, peers, filings, note, credit
  site/data/summary.json        build time and data coverage
"""
import argparse
import csv
import gzip
import io
import json
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import analysis
import classeps
import filingfacts
import facts as F
import overrides
import shares

ROOT = Path(__file__).resolve().parent
UNIVERSE = ROOT / "universe.csv"
FORMER = ROOT / "former_ciks.json"
CLASS_EPS_CACHE = ROOT / "data" / "class_eps.json"
FILING_FACTS_CACHE = ROOT / "data" / "filing_facts.json"
SHARE_COUNT_CACHE = ROOT / "data" / "share_counts.json"
OVERRIDE_CACHE = ROOT / "data" / "override_facts.json"
DEBT_OVERRIDES = overrides.load()
GICS = json.loads((ROOT / "gics.json").read_text(encoding="utf-8"))
OUT = ROOT / "site" / "data"
CONSTITUENTS = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
COMPANYFACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK{:010d}.json"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{}/{}/{}"
FILING_INDEX = "https://www.sec.gov/Archives/edgar/data/{}/{}/"
FILING_YEARS = 3
PAUSE = 0.12  # SEC allows 10 requests a second


# --- universe -------------------------------------------------------------------------------

def read_universe(text):
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        ticker = (r.get("Symbol") or "").strip().upper()
        cik = (r.get("CIK") or "").strip()
        if not ticker or not cik.isdigit():
            continue
        rows.append({"ticker": ticker, "name": r.get("Security", "").strip(), "cik": int(cik),
                     "sector": r.get("GICS Sector", "").strip(),
                     "industry": r.get("GICS Sub-Industry", "").strip()})
    return rows


def refresh_universe():
    """Update universe.csv from the public S&P 500 constituents list when it looks sane."""
    try:
        text = get(CONSTITUENTS, sec=False).decode("utf-8")
    except (HTTPError, URLError, TimeoutError) as e:
        print(f"Kept the saved company list: could not download it ({e}).")
        return
    rows = read_universe(text)
    if not 490 <= len(rows) <= 510:
        print(f"Kept the saved company list: the download had {len(rows)} companies.")
        return
    UNIVERSE.write_text(text, encoding="utf-8")


# --- SEC access -----------------------------------------------------------------------------

def get(url, sec=True, tries=4):
    headers = {"Accept-Encoding": "gzip"}
    if sec:
        agent = os.environ.get("SEC_USER_AGENT", "").strip()
        if not agent:
            sys.exit("Set SEC_USER_AGENT to a name and contact email, as the SEC requires.")
        headers["User-Agent"] = agent
    for attempt in range(tries):
        try:
            with urlopen(Request(url, headers=headers), timeout=60) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                if sec:
                    time.sleep(PAUSE)
                return body
        except HTTPError as e:
            if e.code == 404 or attempt == tries - 1:
                raise
            time.sleep(2 ** attempt * (5 if e.code in (403, 429) else 1))
        except (URLError, TimeoutError):
            if attempt == tries - 1:
                raise
            time.sleep(2 ** attempt)


CACHE = None  # folder for raw SEC responses (--cache), for repeated local builds


def fetch_json(url):
    if CACHE:
        path = Path(CACHE) / ("-".join(url.split("/")[-2:]))
        if path.exists():
            return json.loads(path.read_text())
        body = get(url)
        path.write_bytes(body)
        return json.loads(body)
    return json.loads(get(url))


# --- filings --------------------------------------------------------------------------------

def filings(submissions, cik, today=None):
    """10-K, 10-Q and earnings 8-K (Item 2.02) filings from the last three years, newest first."""
    today = today or date.today()
    since = (today - timedelta(days=365 * FILING_YEARS)).isoformat()
    recent = submissions.get("filings", {}).get("recent", {})
    cols = ("form", "items", "filingDate", "reportDate", "accessionNumber", "primaryDocument")
    out = []
    ciks = recent.get("cik") or [None] * len(recent.get("form", []))
    for form, items, filed, report, accn, doc, owner in zip(*(recent.get(c, []) for c in cols), ciks):
        owner = owner or cik
        if filed < since:
            continue
        base = form.replace("/A", "")
        if base == "8-K":
            if "2.02" not in (items or "").split(","):
                continue
            kind = "8-K Item 2.02"
        elif base in ("10-K", "10-Q"):
            kind = form
        else:
            continue
        folder = accn.replace("-", "")
        url = ARCHIVE.format(owner, folder, doc) if doc else FILING_INDEX.format(owner, folder)
        out.append({"form": kind, "filed": filed, "period": report or None, "url": url})
    out.sort(key=lambda f: f["filed"], reverse=True)
    unique, seen = [], set()
    for f in out:  # a former and a current registrant can file the same report
        key = (f["form"], f["filed"], f["period"])
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def add_older_filings(sub, today=None):
    """The submissions file lists about the latest 1,000 filings. Append older pages that
    overlap the filings window, so busy filers still show three years."""
    today = today or date.today()
    since = (today - timedelta(days=365 * FILING_YEARS)).isoformat()
    recent = sub.get("filings", {}).get("recent", {})
    for page in sub.get("filings", {}).get("files", []):
        if page.get("filingTo", "") < since:
            continue
        older = fetch_json("https://data.sec.gov/submissions/" + page["name"])
        for col in ("form", "items", "filingDate", "reportDate", "accessionNumber", "primaryDocument"):
            recent.setdefault(col, []).extend(older.get(col, [""] * len(older.get("form", []))))


def fetch_company(cik):
    try:
        cf = fetch_json(COMPANYFACTS.format(cik))
    except HTTPError as e:
        if e.code != 404:
            raise
        cf = None
    sub = fetch_json(SUBMISSIONS.format(cik))
    add_older_filings(sub)
    return cf, sub


def merge_facts(old, new):
    """Facts of a former registrant first, then the current one, so newer filings win."""
    if not old or not new:
        return new or old
    merged = {"cik": new.get("cik"), "entityName": new.get("entityName"), "facts": {"us-gaap": {}}}
    out = merged["facts"]["us-gaap"]
    for src in (old, new):
        for tag, body in src.get("facts", {}).get("us-gaap", {}).items():
            units = out.setdefault(tag, {"units": {}})["units"]
            for unit, entries in body.get("units", {}).items():
                units.setdefault(unit, []).extend(entries)
    return merged


def merge_submissions(old, new, old_cik):
    """Add a former registrant's filings to the current list, with links under its own CIK."""
    if not old:
        return new
    cols = ("form", "items", "filingDate", "reportDate", "accessionNumber", "primaryDocument")
    recent = new.setdefault("filings", {}).setdefault("recent", {})
    o = old.get("filings", {}).get("recent", {})
    n = len(o.get("form", []))
    for col in cols:
        recent.setdefault(col, []).extend(o.get(col, [""] * n))
    recent.setdefault("cik", [None] * (len(recent["form"]) - n)).extend([old_cik] * n)
    return new


def needs_share_count(rec):
    """True when the latest quarter, TTM and fiscal year all lack a diluted share count."""
    last = lambda rows: (rows or [{}])[-1].get("metrics", {}).get("diluted_shares", {}).get("v")
    return not any(last(rec.get(k)) for k in ("quarterly", "ttm", "annual"))


def needs_class_eps(rec):
    rows = rec.get("annual") or []
    return bool(rows) and rows[-1]["metrics"]["eps_diluted"].get("v") is None


# --- company record -------------------------------------------------------------------------

def company_record(entry, companyfacts, submissions, debt_override=None):
    data = F.extract(companyfacts, (submissions or {}).get("sic"), debt_override) if companyfacts else {"annual": [], "quarterly": [], "maturities": [], "maturities_as_of": None}
    sic = str((submissions or {}).get("sic") or "")
    rec = {
        "ticker": entry["ticker"],
        "name": entry["name"],
        "cik": entry["cik"],
        "sector": entry.get("sector", ""),
        "industry": entry.get("industry", ""),
        "gics_industry": GICS.get(entry.get("industry", ""), ""),
        "sic": sic,
        "sic_description": (submissions or {}).get("sicDescription") or "",
        "fiscal_year_end": (submissions or {}).get("fiscalYearEnd") or "",
        "edgar": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={entry['cik']:010d}&type=&dateb=&owner=include&count=40",
        "filings": filings(submissions, entry["cik"]) if submissions else [],
        **data,
    }
    if sic in analysis.BANK_SIC or entry["ticker"] in analysis.EXTRA_BANK_TICKERS:
        rec["bank"] = True
    return rec


def lagging(companies):
    """Tickers whose latest period trails their latest 10-K or 10-Q: {ticker: [data, filing]}."""
    out = {}
    for c in companies:
        ends = [r["end"] for r in (c.get("annual") or []) + (c.get("quarterly") or [])]
        periods = [f["period"] for f in c.get("filings") or [] if f["form"] in ("10-K", "10-Q") and f.get("period")]
        if ends and periods and max(periods) > max(ends):
            out[c["ticker"]] = [max(ends), max(periods)]
    return out


def finish(companies):
    """Add peers, peer tables and notes, then return the coverage summary."""
    by_ticker = {c["ticker"]: c for c in companies}
    not_standard = analysis.mark_gross_margin_not_standard(companies)
    groups = analysis.peer_groups(companies)
    by_cik = {}
    for c in companies:
        by_cik.setdefault(c.get("cik"), []).append(c["ticker"])
    for c in companies:
        others = sorted(t for t in by_cik.get(c.get("cik"), []) if t != c["ticker"])
        c["share_classes"] = others  # other tickers of the same issuer
    for c in companies:
        g = groups[c["ticker"]]
        rows = analysis.peer_table(c, g["tickers"], by_ticker)
        c["peers"] = {
            "basis": g["basis"], "label": g["label"], "name": g["name"], "tried": g["tried"],
            "tickers": [{"ticker": t, "name": by_ticker[t]["name"]} for t in g["tickers"]],
            "rows": rows,
            "scenario": analysis.scenario_medians(g["tickers"], by_ticker),
        }
        c["notes"] = analysis.all_notes(c, rows, g)
        c["flags"] = analysis.financial_flags(c)
    outliers = []
    for c in companies:
        c["quarter_outliers"] = analysis.quarter_outliers(c)
        outliers += c["quarter_outliers"]
    summary = analysis.coverage(companies)
    summary["quarter_outliers"] = outliers
    summary["recent_releases"] = recent_releases(companies)
    summary["gross_margin_not_standard"] = {k: round(v, 3) for k, v in sorted(not_standard.items())}
    return summary


def recent_releases(companies, n=12):
    """The latest earnings releases (8-K Item 2.02) across the index, newest first."""
    rows = [{"t": c["ticker"], "n": c["name"], "filed": f["filed"], "url": f["url"]}
            for c in companies for f in c.get("filings") or [] if f["form"].startswith("8-K Item 2.02")]
    return sorted(rows, key=lambda r: (r["filed"], r["t"]), reverse=True)[:n]


def previous_record(out, ticker):
    """Last published record for `ticker`, if it has data."""
    path = Path(out) / "companies" / f"{ticker}.json"
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if rec.get("annual") or rec.get("quarterly") else None


def has_new_filings(prev, sub, cik):
    """True when the submissions list a 10-K, 10-Q or earnings 8-K (Item 2.02) that the
    published record does not have yet."""
    known = {f["url"] for f in prev.get("filings") or []}
    return any(f["url"] not in known for f in filings(sub, cik))


def previous_summary(out):
    try:
        return json.loads((Path(out) / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write(companies, summary, out=OUT):
    tmp = out.with_name(out.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / "companies").mkdir(parents=True)
    index = []
    for c in sorted(companies, key=lambda c: c["ticker"]):
        (tmp / "companies" / f"{c['ticker']}.json").write_text(json.dumps(c, separators=(",", ":")), encoding="utf-8")
        index.append({"t": c["ticker"], "n": c["name"], "s": c["sector"], "sic": c["sic"],
                      "d": c["sic_description"]})
    (tmp / "index.json").write_text(json.dumps(index, separators=(",", ":")), encoding="utf-8")
    screen = [analysis.screen_row(c) for c in sorted(companies, key=lambda c: c["ticker"])]
    (tmp / "screen.json").write_text(json.dumps(screen, separators=(",", ":")), encoding="utf-8")
    meta = {"metric_list": [{"key": k, "label": l, "kind": kind, "def": F.METRIC_DEFS[k], **({"hint": F.METRIC_HINTS[k]} if k in F.METRIC_HINTS else {}),
                             **({"ttm": True} if k in F.TTM_METRICS else {}), **({"core": True} if k in F.CORE_KEYS else {})}
                            for k, l, kind in F.METRICS]}
    (tmp / "summary.json").write_text(json.dumps({**summary, **meta}, indent=1), encoding="utf-8")
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int)
    p.add_argument("--tickers")
    p.add_argument("--offline", help="folder with universe.csv and <CIK>-facts.json / <CIK>-submissions.json")
    p.add_argument("--refresh-universe", action="store_true")
    p.add_argument("--out", default=str(OUT))
    p.add_argument("--cache", help="keep raw SEC responses in this folder and reuse them")
    p.add_argument("--light", action="store_true",
                   help="daily check: download only each company's filing list, and rebuild only companies "
                        "with a new 10-K, 10-Q or earnings 8-K; the others keep their published figures")
    args = p.parse_args(argv)
    global CACHE
    CACHE = args.cache
    if CACHE:
        Path(CACHE).mkdir(parents=True, exist_ok=True)

    if args.refresh_universe:
        refresh_universe()
    src = Path(args.offline) / "universe.csv" if args.offline else UNIVERSE
    universe = read_universe(src.read_text(encoding="utf-8"))
    if args.tickers:
        want = set(args.tickers.upper().split(","))
        universe = [u for u in universe if u["ticker"] in want]
    if args.limit:
        universe = universe[: args.limit]

    former = json.loads(FORMER.read_text()) if FORMER.exists() else {}
    former = {k: v for k, v in former.items() if not k.startswith("_")}
    companies, errors = [], []
    class_cache = classeps.load_cache(CLASS_EPS_CACHE)
    override_cache = overrides.load_cache(OVERRIDE_CACHE)
    filing_cache = classeps.load_cache(FILING_FACTS_CACHE)
    share_cache = shares.load_cache(SHARE_COUNT_CACHE)
    share_counts = []
    class_eps_used, kept, rebuilt, from_filings = [], [], [], {}
    previous_built = previous_summary(Path(args.out)).get("built")
    for i, entry in enumerate(universe, 1):
        cik = entry["cik"]
        if args.light and not args.offline:
            prev = previous_record(Path(args.out), entry["ticker"])
            try:
                if prev and not prev.get("kept_previous") and entry["ticker"] not in former \
                        and not has_new_filings(prev, fetch_json(SUBMISSIONS.format(cik)), cik):
                    companies.append(prev)
                    continue
            except Exception as e:  # the filing list failed: keep the published record
                if prev:
                    errors.append(f"{entry['ticker']}: filing list: {e}")
                    companies.append(prev)
                    continue
            rebuilt.append(entry["ticker"])
        try:
            if args.offline:
                folder = Path(args.offline)
                load = lambda name: json.loads((folder / name).read_text()) if (folder / name).exists() else None
                cf, sub = load(f"{cik}-facts.json"), load(f"{cik}-submissions.json")
            else:
                cf, sub = fetch_company(cik)
                for old in former.get(entry["ticker"], []):
                    old_cf, old_sub = fetch_company(old)
                    cf, sub = merge_facts(old_cf, cf), merge_submissions(old_sub, sub, old)
            supplied = {}
            if not args.offline and cf:
                # companyfacts can stop at an older filing; read newer 10-Q/10-K XBRL directly
                supplied = filingfacts.merge(cf, filingfacts.collect(entry["cik"], cf, sub, get, filing_cache))
            debt_override = None
            spec = DEBT_OVERRIDES.get(entry["ticker"])
            if spec and not args.offline:
                values = overrides.collect(entry["ticker"], entry["cik"], sub, spec, get, override_cache)
                debt_override = overrides.debt_by_end(spec, values)
            rec = company_record(entry, cf, sub, debt_override)
            if spec:
                rec["debt_override_note"] = spec["note"]
                if spec.get("finance_arm_included"):
                    # The filings do not split the finance arm's debt out: net debt is consolidated.
                    rec["finance_arm_included"] = spec["finance_arm_included"]
            if supplied:
                filingfacts.label(rec, supplied, entry["cik"])
                from_filings[entry["ticker"]] = sorted(supplied)
            if not args.offline and needs_class_eps(rec):
                parsed = classeps.collect(entry["cik"], sub, get, class_cache)
                used = classeps.fill(rec, parsed)
                if used:
                    class_eps_used.append(f"{entry['ticker']} ({used})")
            if not args.offline and sub and needs_share_count(rec):
                filing, found = shares.collect(entry["cik"], sub, get, share_cache)
                rec["share_count"] = shares.resolve(entry["ticker"], filing, found)
                share_counts.append(f"{entry['ticker']}: " + (f"{rec['share_count']['v']:,.0f} ({rec['share_count']['kind']}, {rec['share_count']['tag']})" if rec["share_count"]["v"] else rec["share_count"]["why"]))
            companies.append(rec)
        except Exception as e:  # keep going; report at the end
            errors.append(f"{entry['ticker']}: {e}")
            prev = previous_record(Path(args.out), entry["ticker"])
            if prev:
                # Keep last week's figures rather than publish gaps; the page says so.
                prev["kept_previous"] = {"reason": f"SEC download failed: {str(e)[:160]}",
                                         "since": (prev.get("kept_previous") or {}).get("since") or previous_built}
                companies.append(prev)
                kept.append(entry["ticker"])
            else:
                companies.append(company_record(entry, None, None))
        if i % 50 == 0:
            print(f"{i} of {len(universe)} companies", flush=True)

    unmapped = sorted({u["industry"] for u in universe if u["industry"] and u["industry"] not in GICS})
    if unmapped:
        print("Add these GICS sub-industries to gics.json: " + "; ".join(unmapped))
    if not args.offline:
        CLASS_EPS_CACHE.parent.mkdir(exist_ok=True)
        classeps.save_cache(class_cache, CLASS_EPS_CACHE)
        overrides.save_cache(override_cache, OVERRIDE_CACHE)
        classeps.save_cache(filing_cache, FILING_FACTS_CACHE)
        shares.save_cache(share_cache, SHARE_COUNT_CACHE)
        if share_counts:
            print(f"Share counts from filing XBRL ({len(share_counts)}):\n  " + "\n  ".join(share_counts))
    summary = finish(companies)
    summary["class_eps"] = class_eps_used
    summary["unmapped_sub_industries"] = unmapped
    summary["built"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary["errors"] = errors
    summary["kept_previous"] = kept
    summary["refresh"] = "light" if args.light else "full"
    summary["from_filings"] = from_filings
    if args.light:
        # Records kept from the last build already have gross margin replaced in listed
        # industries, so their reporting share reads 0. Keep the last full build's shares, and
        # its class EPS list for companies that were not rebuilt.
        last = previous_summary(Path(args.out))
        for name, value in (last.get("gross_margin_not_standard") or {}).items():
            if name.endswith(" (listed)") and name in summary.get("gross_margin_not_standard", {}):
                summary["gross_margin_not_standard"][name] = value
        summary["from_filings"] = {**{t: v for t, v in (last.get("from_filings") or {}).items() if t not in rebuilt},
                                   **from_filings}
        summary["class_eps"] = sorted(
            [e for e in last.get("class_eps") or [] if e.split(" ")[0] not in rebuilt] + class_eps_used)
    summary["lagging"] = lagging(companies)
    failed = [(c["ticker"], x) for c in companies for x in c.get("checks") or []]
    summary["checks"] = {
        "failures": sum(1 for _, x in failed if not x["check"].endswith("_restated")),
        "companies": len({t for t, x in failed if not x["check"].endswith("_restated")}),
        "by_check": {k: sum(1 for _, x in failed if x["check"] == k)
                     for k in ("ttm_vs_quarters", "quarters_vs_year", "quarters_vs_year_restated", "capex_below_component")},
        "companies_by_check": {k: sorted({t for t, x in failed if x["check"] == k})
                               for k in ("ttm_vs_quarters", "quarters_vs_year", "quarters_vs_year_restated", "capex_below_component")},
    }
    if args.light:
        summary["rebuilt"] = rebuilt
        print(f"Light check: rebuilt {len(rebuilt)} companies with new filings: {', '.join(rebuilt) or 'none'}")
    if len(errors) > max(10, len(universe) // 10):
        print("\n  ".join(errors[:30]))
        sys.exit(f"{len(errors)} companies failed; not writing the site data.")
    write(companies, summary, Path(args.out))
    print(f"Complete for their industry: {summary['complete_for_industry']} of {len(companies)} "
          f"({summary['complete_for_industry_share']:.0%})")
    for sector, sec in summary["by_sector"].items():
        print(f"  {sector:<24} {sec['complete']:>3} of {sec['companies']:<3} {sec['share']:.0%}")
    print(f"Wrote {len(companies)} companies. Complete data for {summary['complete']} "
          f"({summary['complete_share']:.0%}); non-financial {summary['non_financial_complete']} of "
          f"{summary['non_financial']} ({summary['non_financial_complete_share']:.0%}).")
    for key, m in summary["metrics"].items():
        print(f"  {m['label']:<22} {m['count']:>4}  {m['share']:.0%}")
    outliers = summary.get("quarter_outliers", [])
    print(f"Quarter outliers (revenue above {analysis.OUTLIER_HIGH}x or below {analysis.OUTLIER_LOW}x the median quarter): {len(outliers)}")
    for o in outliers:
        print(f"  {o['ticker']:<6} {o['end']}  {o['ratio']:>5.2f}x  {'derived' if o['derived'] else 'reported'}"
              f"{' (' + o['label'] + ')' if o['label'] else ''}  {o['src']}")
    lag = summary["lagging"]
    ch = summary["checks"]
    print(f"Reconciliation checks: {ch['failures']} flagged values at {ch['companies']} companies "
          + ", ".join(f"{k} {v}" for k, v in ch["by_check"].items()))
    for t, x in failed:
        print(f"  {t:<6} {x['freq']:<9} {x['end']}  {x['metric']:<16} {x['detail']}")
    print(f"Periods read from filing XBRL that companyfacts lacks: {len(summary['from_filings'])} companies "
          f"({', '.join(sorted(summary['from_filings']))})")
    print(f"Latest period still behind the latest 10-K/10-Q: {len(lag)}"
          + "".join(f"\n  {t:<6} data {v[0]}  filing {v[1]}" for t, v in sorted(lag.items())))
    if kept:
        print(f"Kept last published data for {len(kept)} companies whose SEC download failed: {', '.join(kept)}")
    if errors:
        print(f"{len(errors)} errors:\n  " + "\n  ".join(errors[:30]))


if __name__ == "__main__":
    main()
