"""Share counts for companies whose diluted share count is missing from SEC companyfacts.

companyfacts leaves out every fact with a dimension. Some companies tag the weighted-average
diluted share count only with one (by share class, continuing operations, the parent entity or
the EPS method), tag a company-specific name, or tag no diluted count at all. For those this reads
the latest 10-Q or 10-K XBRL instance and picks, in order:

1. a diluted count without a dimension under another name (us-gaap basic-and-diluted, or the
   common-and-common-equivalent count some companies use);
2. a diluted count whose only dimension still describes the whole company (continuing
   operations, the parent company, the treasury stock method);
3. for a company listed in share_classes.json, the count that rule names: the listed class's
   diluted count where the company computes it on an as-converted basis, or cover-page classes
   that share economics equally;
4. the shares outstanding on the filing's cover (dei:EntityCommonStockSharesOutstanding) when
   it has no class dimension.

A company with several classes that share_classes.json does not cover gets no count, and the
page keeps its multi-class warning. Parsed filings are cached by accession number.
"""
import json
import re
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

from classeps import ARCHIVE, local, permanent

XBRLI = "{http://www.xbrl.org/2003/instance}"
XBRLDI = "{http://xbrl.org/2006/xbrldi}"
RULES = json.loads((Path(__file__).parent / "share_classes.json").read_text())
DILUTED = ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
           "WeightedAverageNumberOfCommonAndCommonEquivalentSharesOutstanding")
BASIC = ("WeightedAverageNumberOfSharesOutstandingBasic",)
COVER = "EntityCommonStockSharesOutstanding"
# A single dimension member that still describes the whole company's share count.
WHOLE_COMPANY = {"SegmentContinuingOperationsMember": "continuing operations",
                 "ParentCompanyMember": "the parent company",
                 "TreasuryStockMethodMember": "the treasury stock method"}


def parse_instance(xml_bytes):
    root = ET.fromstring(xml_bytes)
    contexts = {}
    for c in root.iter(XBRLI + "context"):
        members = [local(m.text.strip()) for m in c.iter(XBRLDI + "explicitMember")]
        p = c.find(XBRLI + "period")
        start, end, instant = (p.find(XBRLI + x) for x in ("startDate", "endDate", "instant"))
        contexts[c.get("id")] = (members, start.text.strip() if start is not None else None,
                                 (end if end is not None else instant).text.strip())
    facts = []
    for el in root:
        name = local(el.tag)
        if name not in DILUTED + BASIC + (COVER,) or el.text is None:
            continue
        ctx = contexts.get(el.get("contextRef"))
        try:
            value = float(el.text.strip())
        except ValueError:
            continue
        if ctx and value > 0:
            facts.append([name, ctx[0], ctx[1], ctx[2], value])
    return facts


def latest_filing(submissions):
    recent = submissions.get("filings", {}).get("recent", {})
    rows = zip(*(recent.get(c, []) for c in ("form", "accessionNumber", "primaryDocument", "filingDate", "reportDate")))
    for form, acc, doc, filed, period in rows:
        if form in ("10-Q", "10-K") and doc:
            return {"form": form, "accession": acc, "doc": doc, "filed": filed, "period": period}
    return None


def collect(cik, submissions, fetch, cache):
    f = latest_filing(submissions)
    if not f:
        return None, []
    key = f["accession"]
    if key not in cache:
        url = ARCHIVE.format(cik, key.replace("-", ""), re.sub(r"\.htm$", "_htm.xml", f["doc"]))
        try:
            cache[key] = parse_instance(fetch(url))
        except Exception as e:
            if not permanent(e):
                return f, []
            cache[key] = []
    return f, cache[key]


def days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def resolve(ticker, filing, facts):
    """The share count to use, or None with the reason, as a dict for the company record."""
    if not filing:
        return {"v": None, "why": "no 10-Q or 10-K found"}
    # The filing's own period: the latest duration that ends at its report date.
    ends = sorted({f[3] for f in facts if f[2]}, reverse=True)
    end = filing.get("period") if filing.get("period") in ends else (ends[0] if ends else None)
    durations = [f for f in facts if f[2] and f[3] == end]
    # The shortest period ending there (the quarter in a 10-Q, the year in a 10-K).
    span = min((days(f[2], f[3]) for f in durations), default=None)
    period = [f for f in durations if days(f[2], f[3]) == span]
    src = lambda tag, note: {"filing": filing["accession"], "form": filing["form"], "tag": tag, "note": note}
    for tag in DILUTED:
        hit = next((f for f in period if f[0] == tag and not f[1]), None)
        if hit:
            return {"v": hit[4], "end": end, "start": hit[2], "kind": "weighted diluted", **src(tag, "")}
    for tag in DILUTED:
        hit = next((f for f in period if f[0] == tag and len(f[1]) == 1 and f[1][0] in WHOLE_COMPANY), None)
        if hit:
            return {"v": hit[4], "end": end, "start": hit[2], "kind": "weighted diluted",
                    **src(tag, f"tagged only for {WHOLE_COMPANY[hit[1][0]]}")}
    rule = RULES.get(ticker)
    if rule and rule.get("class"):
        tags = BASIC if rule.get("basic") else DILUTED
        hit = next((f for f in period if f[0] in tags and f[1] == [rule["class"]]), None)
        if hit:
            return {"v": hit[4], "end": end, "start": hit[2], "kind": "weighted basic" if rule.get("basic") else "weighted diluted",
                    **src(hit[0], rule["note"])}
    covers = [f for f in facts if f[0] == COVER]
    if rule and rule.get("cover"):
        picked = [f for f in covers if len(f[1]) == 1 and f[1][0] in rule["cover"]]
        if picked and {f[1][0] for f in picked} == set(rule["cover"]):
            return {"v": sum(f[4] for f in picked), "date": picked[0][3], "kind": "cover", **src(COVER, rule["note"])}
    plain = [f for f in covers if not f[1]]
    if plain:
        f = max(plain, key=lambda f: f[3])
        return {"v": f[4], "date": f[3], "kind": "cover", **src(COVER, "")}
    classes = sorted({f[1][0] for f in covers if len(f[1]) == 1})
    if len(classes) > 1:
        return {"v": None, "why": f"several share classes ({', '.join(classes)}) without an equal-economics rule"}
    return {"v": None, "why": "no share count found in the latest filing"}


def load_cache(path):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else {}


def save_cache(cache, path):
    Path(path).write_text(json.dumps(cache, separators=(",", ":"), sort_keys=True), encoding="utf-8")
