"""Company-specific debt tags, from debt_overrides.json.

Some companies file their debt only with dimensions (by segment, legal entity or debt type)
or under their own tags, so SEC companyfacts, which keeps only plain us-gaap facts, has no
debt line for them. For each company listed in debt_overrides.json this reads the XBRL
instance of its recent 10-K and 10-Q filings and adds up the listed components. Each
component names its tag and dimensions, and the page shows every component with its tag.

Components marked "finance_arm": true are the debt of a captive finance business (Ford
Credit, PACCAR Financial Services), which funds loans and leases to customers. They count in
total debt, but net debt, net debt / EBITDA and ROIC leave them out.

A component can list "alternatives": other tag and dimension sets tried in order when the
main one has no value for a period end (companies rename segments or add an axis over the
years). "optional": true marks a component that some periods do not report (a line that
was later repaid), counted only where present. "forms": ["10-K"] limits a source to values read from that form, for filers that tag
a line differently in their 10-Qs. For a year-end reported in both, the 10-K value wins.

Parsed values are cached in data/override_facts.json by accession number, ticker and the
set of tags read.
"""
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OVERRIDES = ROOT / "debt_overrides.json"
XBRLI = "{http://www.xbrl.org/2003/instance}"
XBRLDI = "{http://xbrl.org/2006/xbrldi}"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{}/{}/{}"
TEN_K_PICKS = (0, 1, 2, 3, 4)  # five year-ends, each also in the later 10-K
TEN_Q_PICKS = (0, 1, 2, 3, 4, 5)


def permanent(error):
    """A missing file (HTTP 404) or unreadable XML stays missing; network errors are retried."""
    return getattr(error, "code", None) == 404 or type(error).__name__ == "ParseError"


def load(path=OVERRIDES):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def local(name):
    return name.split("}")[-1].split(":")[-1]


def dims_key(dims):
    return "|".join(f"{a}={m}" for a, m in sorted(dims.items()))


def parse(xml_bytes, wanted_tags):
    """Instant values of `wanted_tags` as {"tag|dims": {end: value}}."""
    root = ET.fromstring(xml_bytes)
    contexts = {}
    for c in root.iter(XBRLI + "context"):
        instant = c.find(XBRLI + "period/" + XBRLI + "instant")
        if instant is None:
            continue
        dims = {local(m.get("dimension", "")): local((m.text or "").strip())
                for m in c.iter(XBRLDI + "explicitMember")}
        contexts[c.get("id")] = (instant.text.strip(), dims_key(dims))
    out = {}
    for el in root:
        name = local(el.tag)
        ctx = contexts.get(el.get("contextRef"))
        if name not in wanted_tags or ctx is None or el.text is None:
            continue
        try:
            value = float(el.text.strip())
        except ValueError:
            continue
        out.setdefault(f"{name}|{ctx[1]}", {})[ctx[0]] = value
    return out


def pick_filings(submissions):
    recent = submissions.get("filings", {}).get("recent", {})
    rows = list(zip(*(recent.get(c, []) for c in ("form", "accessionNumber", "primaryDocument"))))
    ks = [r for r in rows if r[0] == "10-K"]
    qs = [r for r in rows if r[0] == "10-Q"]
    picked = [ks[i] for i in TEN_K_PICKS if i < len(ks)] + [qs[i] for i in TEN_Q_PICKS if i < len(qs)]
    return [(f, a, d) for f, a, d in picked if d]


def collect(ticker, cik, submissions, spec, fetch, cache):
    """Values for every component, {"tag|dims": {end: value}}, from recent filings."""
    wanted = {local(src["tag"]) for c in spec["components"] for src in sources(c)}
    # The key names the tags read, so adding a component re-reads the filings.
    tags_id = hashlib.sha1(",".join(sorted(wanted)).encode()).hexdigest()[:8]
    for k in [k for k in cache if k.split("|")[1:2] == [ticker] and not k.endswith("|" + tags_id)]:
        del cache[k]
    merged = {}
    for form, accession, doc in reversed(pick_filings(submissions)):  # 10-Ks last, newest last: they win
        key = f"{accession}|{ticker}|{tags_id}"
        if key not in cache:
            url = ARCHIVE.format(cik, accession.replace("-", ""), re.sub(r"\.htm$", "_htm.xml", doc))
            try:
                cache[key] = parse(fetch(url), wanted)
            except Exception as e:  # no extracted instance, or a network error
                if not permanent(e):
                    continue  # try again next run instead of caching the failure
                cache[key] = {"_error": str(e)[:120]}
        for k, values in cache[key].items():
            if not k.startswith("_"):
                merged.setdefault(k, {}).update(values)
                merged.setdefault(f"{form}::{k}", {}).update(values)
    return merged


def sources(comp):
    """The component's own tag and dimensions, then its alternatives (which inherit the tag)."""
    main = {"tag": comp["tag"], "dims": comp.get("dims", {}), "forms": comp.get("forms")}
    return [main] + [{"tag": a.get("tag", comp["tag"]), "dims": a.get("dims", {}), "forms": a.get("forms")}
                     for a in comp.get("alternatives", [])]


def lookup(comp, values, end):
    """(value, source) from the first source of the component that reports `end`."""
    for src in sources(comp):
        key = f"{local(src['tag'])}|{dims_key(src['dims'])}"
        for k in ([f"{f}::{key}" for f in src["forms"]] if src["forms"] else [key]):
            if end in values.get(k, {}):
                return values[k][end], src
    return None, None


def debt_by_end(spec, values):
    """{end: {"total", "finance", "src", "parts"}} for every period end where all components report."""
    ends = sorted({e for v in values.values() for e in v})
    out = {}
    for end in ends:
        found = [lookup(c, values, end) for c in spec["components"]]
        if not spec["components"] or any(v is None and not c.get("optional")
                                         for c, (v, _) in zip(spec["components"], found)):
            continue
        parts = []
        for comp, (v, src) in zip(spec["components"], found):
            if v is None:  # an optional component not reported at this date
                continue
            dims = ", ".join(f"{a}={m}" for a, m in sorted(src["dims"].items()))
            parts.append({"label": comp["label"], "v": v * comp.get("sign", 1),
                          "tag": src["tag"] + (f" [{dims}]" if dims else ""),
                          "finance_arm": bool(comp.get("finance_arm"))})
        out[end] = {
            "total": sum(p["v"] for p in parts),
            "finance": sum(p["v"] for p in parts if p["finance_arm"]),
            "src": "debt_overrides.json: " + " + ".join(p["tag"] for p in parts),
            "parts": parts,
        }
    return out


def load_cache(path):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else {}


def save_cache(cache, path):
    Path(path).write_text(json.dumps(cache, separators=(",", ":"), sort_keys=True), encoding="utf-8")
