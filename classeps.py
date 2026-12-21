"""Diluted EPS for companies that report it only by share class.

SEC companyfacts leaves out every fact with a dimension, so a company that tags EPS only per
class of stock (Visa, Hershey, Monster and others) shows no EPS there. For those companies this
reads the XBRL instance of recent 10-K and 10-Q filings, takes EPS for the class with the most
shares outstanding (from the cover page), and labels the value with that class.

Parsed filings are kept in data/class_eps.json by accession number, since a filing never
changes, so the weekly job downloads only new filings.
"""
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from facts import ANNUAL_DAYS, QUARTER_DAYS, days

XBRLI = "{http://www.xbrl.org/2003/instance}"
XBRLDI = "{http://xbrl.org/2006/xbrldi}"
CLASS_AXIS = "StatementClassOfStockAxis"
EPS_TAGS = ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted")
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{}/{}/{}"
TEN_K_PICKS = (0, 2)       # the latest 10-K and the one two years earlier cover five years
TEN_Q_PICKS = (0, 1, 2, 3)  # each 10-Q also carries the same quarter a year earlier


def permanent(error):
    """A missing file (HTTP 404) or unreadable XML stays missing; network errors are retried."""
    return getattr(error, "code", None) == 404 or type(error).__name__ == "ParseError"


def local(name):
    return name.split("}")[-1].split(":")[-1]


def parse_instance(xml_bytes):
    """EPS by share class and shares outstanding by class from one XBRL instance."""
    root = ET.fromstring(xml_bytes)
    contexts = {}
    for c in root.iter(XBRLI + "context"):
        members = [m for m in c.iter(XBRLDI + "explicitMember")]
        if len(members) != 1 or local(members[0].get("dimension", "")) != CLASS_AXIS:
            continue
        period = c.find(XBRLI + "period")
        start, end, instant = (period.find(XBRLI + x) for x in ("startDate", "endDate", "instant"))
        contexts[c.get("id")] = {
            "class": local(members[0].text.strip()),
            "start": start.text.strip() if start is not None else None,
            "end": (end if end is not None else instant).text.strip(),
        }
    eps, shares = [], {}
    for el in root:
        ctx = contexts.get(el.get("contextRef"))
        if ctx is None or el.text is None:
            continue
        try:
            value = float(el.text.strip())
        except ValueError:
            continue
        name = local(el.tag)
        if name in EPS_TAGS and ctx["start"]:
            eps.append([ctx["class"], ctx["start"], ctx["end"], value, name])
        elif name == "EntityCommonStockSharesOutstanding":
            shares[ctx["class"]] = shares.get(ctx["class"], 0) + value
    return {"eps": eps, "shares": shares}


def class_label(member):
    """`CommonClassAMember` -> `Class A`; other names are spaced out."""
    name = re.sub(r"Member$", "", member)
    m = re.search(r"Class([A-Z0-9]+\w*)$", name)
    if m:
        return "Class " + re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", m.group(1))
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)


def pick_filings(submissions):
    recent = submissions.get("filings", {}).get("recent", {})
    cols = ("form", "accessionNumber", "primaryDocument", "filingDate")
    rows = list(zip(*(recent.get(c, []) for c in cols)))
    ks = [r for r in rows if r[0] == "10-K"]
    qs = [r for r in rows if r[0] == "10-Q"]
    picked = [ks[i] for i in TEN_K_PICKS if i < len(ks)] + [qs[i] for i in TEN_Q_PICKS if i < len(qs)]
    return [{"form": f, "accession": a, "doc": d, "filed": fd} for f, a, d, fd in picked if d]


def load_cache(path):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else {}


def save_cache(cache, path):
    Path(path).write_text(json.dumps(cache, separators=(",", ":"), sort_keys=True), encoding="utf-8")


def collect(cik, submissions, fetch, cache):
    """Parsed facts for the chosen filings, newest first. `fetch(url)` returns bytes or raises."""
    out = []
    for f in pick_filings(submissions):
        key = f["accession"]
        if key not in cache:
            folder = key.replace("-", "")
            url = ARCHIVE.format(cik, folder, re.sub(r"\.htm$", "_htm.xml", f["doc"]))
            try:
                cache[key] = parse_instance(fetch(url))
            except Exception as e:  # a filing without an extracted instance, or a network error
                missing = {"eps": [], "shares": {}, "error": str(e)[:120]}
                if not permanent(e):
                    out.append({**f, **missing})  # try again next run instead of caching the failure
                    continue
                cache[key] = missing
        out.append({**f, **cache[key]})
    return out


def fill(company, parsed):
    """Fill missing diluted EPS in `company` from class-level facts. Returns the class used."""
    shares = next((p["shares"] for p in parsed if p["shares"]), {})
    classes_with_eps = {e[0] for p in parsed for e in p["eps"]}
    candidates = [c for c in shares if c in classes_with_eps]
    if candidates:
        main = max(candidates, key=lambda c: shares[c])
        why = "the share class with the most shares outstanding"
    elif len(classes_with_eps) == 1:
        main = next(iter(classes_with_eps))
        why = "the only share class with EPS reported"
    else:
        return None
    label = class_label(main)
    values = {}
    for p in reversed(parsed):  # newest filing last, so it wins
        for cls, start, end, value, tag in p["eps"]:
            if cls == main:
                values[(start, end)] = (value, tag, p["accession"])
    filled = False
    for freq, span in (("annual", ANNUAL_DAYS), ("quarterly", QUARTER_DAYS)):
        for row in company.get(freq) or []:
            cell = row["metrics"]["eps_diluted"]
            if cell.get("v") is not None or str(cell.get("why", "")).startswith("not meaningful"):
                continue
            for (start, end), (value, tag, accn) in values.items():
                if end == row["end"] and span[0] <= days(start, end) <= span[1]:
                    row["metrics"]["eps_diluted"] = {
                        "v": value, "label": label,
                        "src": f"us-gaap:{tag}, {label} ({why}), "
                               f"read from filing {accn}",
                    }
                    filled = True
                    break
    return label if filled else None
