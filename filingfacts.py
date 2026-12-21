"""Facts from 10-K and 10-Q filings that SEC companyfacts has not taken in.

For some companies companyfacts stops at an older filing even though later 10-Qs and 10-Ks
are on EDGAR with XBRL. Most are utilities and REITs that file one combined report with their
subsidiaries or operating partnership; Citigroup is another. Their filings still tag the
parent's own figures in contexts with no dimension, so this module reads the XBRL instance of
each missing filing, keeps those facts for the tags facts.py uses, and merges them into the
companyfacts JSON as if the SEC had. build.py labels every value of a period that only these
filings supply.

Parsed filings are kept in data/filing_facts.json by accession number: a filing never changes.
"""
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import classeps

XBRLI = "{http://www.xbrl.org/2003/instance}"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{}/{}/{}"
REPORT_FORMS = ("10-K", "10-Q")
MAX_FILINGS = 4  # each 10-Q also carries last year's quarter; four cover a year of gaps


def _tag_names():
    """Every us-gaap tag name facts.py can read (its quoted CamelCase literals)."""
    src = (Path(__file__).resolve().parent / "facts.py").read_text(encoding="utf-8")
    return set(re.findall(r'"([A-Z][A-Za-z0-9]{3,})"', src))


TAG_NAMES = _tag_names()


def _unit(unit_el):
    """companyfacts unit names: USD, shares, USD/shares, pure."""
    if unit_el is None:
        return None
    def names(el):
        return [m.text.strip().split(":")[-1] for m in el.iter(XBRLI + "measure") if m.text]
    divide = unit_el.find(XBRLI + "divide")
    if divide is not None:
        num = names(divide.find(XBRLI + "unitNumerator"))
        den = names(divide.find(XBRLI + "unitDenominator"))
        return "/".join(num + den)
    parts = names(unit_el)
    return parts[0] if len(parts) == 1 else None


def parse_instance(xml_bytes, tags=None):
    """Non-dimensional us-gaap facts: {tag: {unit: [[start, end, value], ...]}}."""
    tags = TAG_NAMES if tags is None else tags
    root = ET.fromstring(xml_bytes)
    contexts = {}
    for c in root.iter(XBRLI + "context"):
        entity = c.find(XBRLI + "entity")
        if entity is not None and entity.find(XBRLI + "segment") is not None:
            continue  # a subsidiary, segment or other dimension, not the parent's own figure
        if c.find(XBRLI + "scenario") is not None:
            continue
        period = c.find(XBRLI + "period")
        start, end, instant = (period.find(XBRLI + x) for x in ("startDate", "endDate", "instant"))
        end = end if end is not None else instant
        if end is None:
            continue
        contexts[c.get("id")] = (start.text.strip() if start is not None else None, end.text.strip())
    units = {u.get("id"): _unit(u) for u in root.iter(XBRLI + "unit")}
    out, seen = {}, set()
    for el in root:
        if not el.tag.startswith("{http://fasb.org/us-gaap/"):
            continue
        name = el.tag.split("}")[-1]
        ctx = contexts.get(el.get("contextRef"))
        unit = units.get(el.get("unitRef"))
        if name not in tags or ctx is None or not unit or el.text is None:
            continue
        if el.get("{http://www.w3.org/2001/XMLSchema-instance}nil") == "true":
            continue
        try:
            value = float(el.text.strip())
        except ValueError:
            continue
        if value == int(value):
            value = int(value)
        key = (name, unit, ctx)
        if key in seen:
            continue  # the same fact repeated in another statement
        seen.add(key)
        out.setdefault(name, {}).setdefault(unit, []).append([ctx[0], ctx[1], value])
    return out


def companyfacts_accessions(companyfacts):
    """Accession numbers and the latest 10-K/10-Q filing date companyfacts has."""
    accns, last = set(), ""
    for v in (companyfacts or {}).get("facts", {}).get("us-gaap", {}).values():
        for entries in v.get("units", {}).values():
            for e in entries:
                accns.add(e.get("accn"))
                if e.get("form", "").replace("/A", "") in REPORT_FORMS:
                    last = max(last, e.get("filed", ""))
    return accns, last


def missing_filings(companyfacts, submissions, cik):
    """10-K/10-Q filings of this registrant that are newer than anything companyfacts has,
    oldest first, at most MAX_FILINGS."""
    accns, last = companyfacts_accessions(companyfacts)
    recent = (submissions or {}).get("filings", {}).get("recent", {})
    cols = ("form", "accessionNumber", "primaryDocument", "filingDate", "reportDate", "isXBRL")
    rows = list(zip(*(recent.get(c, []) for c in cols)))
    owners = recent.get("cik") or [None] * len(rows)
    out = []
    for (form, accn, doc, filed, period, is_xbrl), owner in zip(rows, owners):
        if form not in REPORT_FORMS or accn in accns or not doc or filed <= last:
            continue
        if owner not in (None, cik) or (is_xbrl is not None and not is_xbrl):
            continue
        out.append({"form": form, "accession": accn, "doc": doc, "filed": filed, "period": period})
    out.sort(key=lambda f: f["filed"])
    return out[-MAX_FILINGS:]


def collect(cik, companyfacts, submissions, fetch, cache):
    """Parsed facts of each missing filing, oldest first. `fetch(url)` returns bytes or raises."""
    out = []
    for f in missing_filings(companyfacts, submissions, cik):
        key = f["accession"]
        if key not in cache:
            url = ARCHIVE.format(cik, key.replace("-", ""), re.sub(r"\.htm$", "_htm.xml", f["doc"]))
            try:
                cache[key] = {"facts": parse_instance(fetch(url))}
            except Exception as e:  # no extracted instance, or a network error
                if not classeps.permanent(e):
                    continue  # try again next run
                cache[key] = {"facts": {}, "error": str(e)[:120]}
        if cache[key]["facts"]:
            out.append({**f, "facts": cache[key]["facts"]})
    return out


def merge(companyfacts, parsed):
    """Add the parsed filings' facts to companyfacts in its own format. Returns the
    {period end: filing} map of report periods that only these filings supply."""
    gaap = companyfacts.setdefault("facts", {}).setdefault("us-gaap", {})
    for f in parsed:
        for tag, units in f["facts"].items():
            dest = gaap.setdefault(tag, {"units": {}})["units"]
            for unit, rows in units.items():
                for start, end, value in rows:
                    e = {"end": end, "val": value, "accn": f["accession"], "form": f["form"],
                         "filed": f["filed"], "from_filing": True}
                    if start:
                        e["start"] = start
                    dest.setdefault(unit, []).append(e)
    return {f["period"]: f for f in parsed if f.get("period")}


def label(record, supplied, cik):
    """Mark each period that only the filing XBRL supplies: the row names the filing and every
    value's source says where it was read."""
    for freq in ("annual", "quarterly"):
        for row in record.get(freq) or []:
            f = supplied.get(row["end"])
            if not f:
                continue
            url = ARCHIVE.format(cik, f["accession"].replace("-", ""), f["doc"])
            row["from_filing"] = {"form": f["form"], "accession": f["accession"], "url": url}
            note = f"read from the {f['form']} XBRL (filing {f['accession']}), which SEC companyfacts does not include yet"
            for cell in row["metrics"].values():
                if isinstance(cell, dict) and cell.get("v") is not None:
                    cell["src"] = (cell.get("src") + "; " if cell.get("src") else "") + note
