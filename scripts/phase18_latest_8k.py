#!/usr/bin/env python3
"""BaseRate phase 18: latest 8-K per demo ticker (63), separate evidence tier.

Fetches EDGAR submissions metadata + primary-document text politely
(<=3 req/s, identifying UA, sec.gov hosts only, resumable caches),
runs mock keyword extraction with verbatim citations validated against
the full filing text, and writes the result into the demo as a DISTINCT
evidence tier (`latest8k` / evidenceTiers[current_8k]).

Honesty rules:
- 8-K evidence never overwrites the 10-K/10-Q filing, signals, verdict
  or analogues, and is never merged into the width verdict: 8-K width
  effect is untested. Periodic (10-K/Q) and current-report (8-K)
  evidence stay labelled separately everywhere.
- Point-in-time: only 8-Ks accepted on/before the demo asOf date are
  eligible, so the demo never shows a filing newer than its prices.
- Amendments (8-K/A) are counted but not selected as "latest".
- Extraction is mock keyword plumbing (mock_keyword_8k), not Nebius.
  Boilerplate (forward-looking disclaimers, exhibit index, signatures,
  cover/check-box text) is filtered before keyword matching; filings
  with no surviving keyword sentence are insufficient_evidence, never
  padded. Furnished exhibits (e.g. Item 2.02 earnings releases) are
  NOT fetched, so signals cite the primary document only -- disclosed.
- Filing texts stay in the local cache; do not commit them.

Stdlib only. Works standalone (sibling baserate-* dirs) and in
baserate-repo (scripts/ + src/baserate package).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "baserate-sec", HERE.parent / "baserate-repo" / "src",
           HERE.parent / "src"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
try:  # repo package layout
    from baserate.validator import validate, norm
    from baserate.sec_ingest import normalize_text
except ImportError:  # standalone sibling layout
    from validator import validate, norm  # type: ignore
    from sec_ingest import normalize_text  # type: ignore

USER_AGENT = "BaseRate research jinu16js@gmail.com"
MIN_INTERVAL_S = 0.34  # <=3 req/s, polite vs SEC 10/s ceiling
ALLOWED_HOSTS = {"www.sec.gov", "data.sec.gov"}
EXTRACTION_METHOD = "mock_keyword_8k"
ACCESSION_RE = re.compile(r"^\d{10}-\d{2}-\d{6}$")

# Same category families as the 10-K/Q mock extractor (comparability),
# plus capital_allocation, which 8-Ks actually report (dividends,
# repurchases) and the validator already allows.
_KEYWORD_CATEGORIES = [
    ("capital_allocation", ("dividend", "repurchase", "share buyback",
                            "stock split", "capital return")),
    ("guidance", ("guidance", "outlook", "expects", "forecast",
                  "reaffirm")),
    ("demand", ("demand", "orders", "backlog", "revenue grew",
                "net sales")),
    ("margins", ("margin", "pricing pressure", "cost increase",
                 "impairment", "restructuring charge")),
    ("liquidity", ("liquidity", "credit agreement", "covenant",
                   "cash flow", "notes due", "indebtedness")),
    ("supply_chain", ("supply constraint", "supply chain", "shortage",
                      "shipment")),
    ("regulation", ("regulation", "regulatory", "compliance",
                    "investigation", "subpoena")),
    ("litigation", ("litigation", "lawsuit", "legal proceeding",
                    "settlement agreement")),
    ("competition", ("competition", "competitive", "acquisition",
                     "merger agreement", "divestiture")),
]
_UNCERTAINTY_WORDS = ("uncertain", "uncertainty", "risk", "volatile",
                      "constraint", "shortage", "pressure", "decline",
                      "adverse", "impairment", "investigation")
_BOILERPLATE = (
    "forward-looking", "forward looking", "safe harbor",
    "exhibit index", "incorporated by reference",
    "pursuant to the requirements", "duly caused this report",
    "check the appropriate box", "emerging growth company",
    "written communications pursuant", "soliciting material",
    "pre-commencement", "transition report", "shell company",
    "interactive data file", "furnished herewith",
    "shall not be deemed", "not be deemed \"filed\"",
    "section 18 of the", "securities exchange act of 1934",
    "commission file number", "registrant's telephone",
    "former name", "address of principal executive offices",
    "item 404", "regulation s-k", "regulation s-t",
    "no direct or indirect material interest",
    "related person transaction", "related party transaction",
    "furnished pursuant", "inline xbrl", "chief compliance officer",
    "current report on form", "section 2 - financial information",
    "factors that could cause actual results to differ",
    "regulation fd", "rule 144a", "section 409a",
    "dividend equivalents", "not eligible to receive dividends",
    "current reports on form", "by: /s/",
)
_ITEM_HEADING = re.compile(
    r"^\s*item\s+(\d+\.\d+)\s*[.:\-]?\s*(.{0,80})$", re.I | re.M)


# --- metadata ---------------------------------------------------------------

def parse_latest_8k(payload: dict, ticker: str, as_of: str) -> dict | None:
    """Latest non-amendment 8-K accepted on/before as_of (YYYY-MM-DD).

    Returns metadata dict (items = EDGAR item numbers, e.g. '2.02,9.01')
    or None. Amendments after the selected filing are counted, not used.
    """
    recent = (payload.get("filings") or {}).get("recent") or {}
    cols = {k: recent.get(k) or [] for k in (
        "accessionNumber", "filingDate", "reportDate", "acceptanceDateTime",
        "form", "primaryDocument", "primaryDocDescription", "items")}
    n = len(cols["accessionNumber"])
    cutoff = as_of + "T23:59:59Z"
    best, amendments = None, 0
    for i in range(n):
        form = (cols["form"][i] or "").strip().upper()
        if form not in ("8-K", "8-K/A"):
            continue
        accepted = (cols["acceptanceDateTime"][i] or "").strip()
        if accepted:
            available = accepted.replace(".000Z", "Z")
            if not available.endswith("Z"):
                available = available[:19] + "Z"
        elif cols["filingDate"][i]:
            available = cols["filingDate"][i] + "T23:59:59Z"
        else:
            continue
        if available > cutoff:
            continue
        if form == "8-K/A":
            amendments += 1
            continue
        acc = (cols["accessionNumber"][i] or "").strip()
        if not ACCESSION_RE.match(acc):
            continue
        if best is None or available > best["available_at"]:
            cik = int(payload.get("cik") or 0)
            doc = (cols["primaryDocument"][i] or "").strip()
            nodash = acc.replace("-", "")
            best = {
                "ticker": ticker, "cik": cik, "accession": acc,
                "form": "8-K", "is_amendment": False,
                "filing_date": cols["filingDate"][i] or None,
                "report_date": cols["reportDate"][i] or None,
                "available_at": available,
                "items": [s.strip() for s in
                          (cols["items"][i] or "").split(",") if s.strip()],
                "primary_document": doc or None,
                "description": cols["primaryDocDescription"][i] or None,
                "url": (f"https://www.sec.gov/Archives/edgar/data/{cik}/"
                        f"{nodash}/{doc}") if doc else None,
                "index_url": (f"https://www.sec.gov/Archives/edgar/data/"
                              f"{cik}/{nodash}/{acc}-index.html"),
                "source": "sec_edgar_submissions",
            }
    if best is not None:
        best["amendments_on_or_before_asof"] = amendments
    return best


# --- polite fetching ----------------------------------------------------------

class PoliteFetcher:
    def __init__(self, min_interval=MIN_INTERVAL_S, opener=None,
                 sleep=time.sleep, clock=time.monotonic):
        if min_interval < 0.2:
            raise ValueError("min_interval below 0.2 exceeds 5 req/s")
        self.min_interval = min_interval
        self.opener = opener or urllib.request.urlopen
        self.sleep, self.clock = sleep, clock
        self._last = None
        self.network_requests = 0

    def get(self, url: str) -> bytes:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
            raise ValueError(f"URL not on sec.gov allowlist: {url!r}")
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
        last = None
        for attempt in range(4):
            try:
                self.network_requests += 1
                with self.opener(req, timeout=120) as resp:
                    return resp.read()
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (403, 429):
                    raise RuntimeError(f"SEC {e.code} for {url} -- stop") from e
                if e.code not in (500, 502, 503, 504) or attempt == 3:
                    raise
                self.sleep(min(30.0, 2.0 ** attempt * 2))
            except (urllib.error.URLError, TimeoutError) as e:
                last = e
                if attempt == 3:
                    raise
                self.sleep(min(30.0, 2.0 ** attempt * 2))
        raise RuntimeError(str(last))


def fetch_cached(fetcher, url, cache_path: Path, offline=False):
    """Return (bytes, from_cache). Atomic write; existing cache wins."""
    if cache_path.exists() and cache_path.stat().st_size > 0:
        return cache_path.read_bytes(), True
    if offline:
        raise FileNotFoundError(f"offline and not cached: {cache_path}")
    data = fetcher.get(url)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(cache_path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(cache_path)
    return data, False


# --- mock 8-K extraction ------------------------------------------------------

def _sentences_with_items(text: str):
    """(sentence, item_label) pairs; item from nearest preceding heading."""
    flat_lines = []
    current = "8-K body"
    for line in text.splitlines():
        m = _ITEM_HEADING.match(line.strip())
        if m and len(line.strip()) < 120:
            current = f"8-K Item {m.group(1)}"
            continue
        flat_lines.append((line, current))
    out = []
    buf, buf_item = "", current
    for line, item in flat_lines:
        if item != buf_item and buf.strip():
            out.append((buf, buf_item)); buf = ""
        buf_item = item
        buf += " " + line
    if buf.strip():
        out.append((buf, buf_item))
    pairs = []
    for chunk, item in out:
        flat = re.sub(r"\s+", " ", chunk).strip()
        for s in re.split(r"(?<=[.!?])\s+", flat):
            s = s.strip()
            if len(s.split()) >= 6:
                pairs.append((s, item))
    return pairs


def extract_8k(row: dict, raw_text: str) -> dict:
    """Mock keyword extraction, validator-gated against the full text."""
    text = normalize_text(raw_text)
    signals, seen = [], set()
    for sentence, item in _sentences_with_items(text):
        if len(signals) >= 5:
            break
        low = sentence.lower()
        if item == "8-K Item 9.01":  # exhibit index / signatures only
            continue
        if any(b in low for b in _BOILERPLATE):
            continue
        category = next((c for c, words in _KEYWORD_CATEGORIES
                         if any(w in low for w in words)), None)
        if category is None or category in seen:
            continue
        quote = " ".join(sentence.split()[:40])
        if norm(quote) not in norm(text):
            continue
        wider = any(w in low for w in _UNCERTAINTY_WORDS)
        signals.append({
            "category": category, "change_vs_prior": "unclear",
            "summary": (f"Current report discusses "
                        f"{category.replace('_', ' ')} matters."),
            "uncertainty_effect": "wider" if wider else "unclear",
            "evidence_quote": quote, "section": item,
        })
        seen.add(category)
    extraction = {
        "ticker": row["ticker"], "accession_number": row["accession"],
        "filing_type": "8-K", "filed_at": row["available_at"],
        "signals": signals,
        "overall_uncertainty": (
            "insufficient_evidence" if not signals else
            "wider" if any(s["uncertainty_effect"] == "wider"
                           for s in signals) else "unchanged"),
        "overall_rationale": (
            "Mock 8-K extraction (offline keyword stub, not Nebius): "
            "verbatim sentences from the primary document only; "
            "furnished exhibits not fetched." if signals else
            "Mock 8-K extraction found no keyword-matched sentence in "
            "the primary document (exhibits not fetched)."),
        "extraction_method": EXTRACTION_METHOD,
    }
    result = validate(extraction, text)
    return {"extraction": extraction, "validator": result,
            "status": "ok" if signals and result["valid"] else
                      "insufficient_evidence" if result["valid"]
                      else "quarantined"}


# --- demo tier ----------------------------------------------------------------

def demo_tier(row: dict, ledger_row: dict) -> dict:
    sigs = []
    for s in (ledger_row["extraction"]["signals"][:4] if ledger_row["status"] == "ok" else []):
        sigs.append({
            "summary": s["summary"], "quote": s["evidence_quote"],
            "category": s["category"], "section": s["section"],
            "form": "8-K", "filed": row["filing_date"],
            "accession": row["accession"], "edgarUrl": row["index_url"],
            "extractionMethod": EXTRACTION_METHOD,
            "citationNote": ("Real EDGAR 8-K primary document; mock "
                             "keyword extraction (not Nebius), exhibits "
                             "not fetched. Width effect untested."),
        })
    items = ", ".join(row["items"]) or "not listed"
    return {
        "tier": "current_8k",
        "label": "Latest 8-K — separate evidence tier",
        "filing": {
            "accession": row["accession"], "type": "8-K",
            "badge": f"8-K · filed {row['filing_date']}",
            "filed": row["filing_date"], "availableAt": row["available_at"],
            "reportDate": row["report_date"], "items": row["items"],
            "cik": row["cik"], "edgarUrl": row["index_url"],
            "documentUrl": row["url"],
            "extractionMethod": EXTRACTION_METHOD,
            "extractionNote": (
                f"Current report (Items {items}), shown separately from "
                "the 10-K/10-Q evidence above: it does not change the "
                "filing verdict or analogues, and its width effect is "
                "untested. Mock keyword extraction over the primary "
                "document only (not Nebius; furnished exhibits such as "
                "earnings releases are not fetched)."),
        },
        "signals": sigs,
        "status": ledger_row["status"],
        "widthTested": False,
    }


def update_demo(data: dict, tiers: dict) -> dict:
    """Add 8-K tier per ticker; never touch filing/signals/verdict."""
    for sym, t in data["tickers"].items():
        tier = tiers.get(sym)
        periodic = {
            "tier": "periodic_10k_q",
            "label": f"Latest {t['filing']['type']} — periodic evidence",
            "accession": t["filing"]["accession"],
            "filed": t["filing"]["filed"],
            "signalCount": len(t["signals"]),
            "extractionMethod": t.get("extractionMethod"),
            "widthTested": bool(t.get("widthTested")),
        }
        t["evidenceTiers"] = [periodic] + ([tier] if tier else [])
        t["latest8k"] = tier
    data["evidenceTierNote"] = (
        "Two distinct filing evidence tiers: periodic 10-K/10-Q (drives "
        "the filing verdict/analogues where width-tested) and the "
        "latest 8-K current report (shown separately, mock extraction, "
        "width effect untested, never merged into the verdict).")
    return data


# --- main ---------------------------------------------------------------------

def run(tickers_path, out_dir, cache_dir, demo_paths, as_of=None,
        offline=False, fetcher=None) -> dict:
    rows_in = [json.loads(l) for l in Path(tickers_path).read_text()
               .splitlines() if l.strip()]
    out_dir, cache_dir = Path(out_dir), Path(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    demo = json.loads(Path(demo_paths[0]).read_text())
    as_of = as_of or demo["asOf"]
    fetcher = fetcher or PoliteFetcher()
    meta_rows, ledger, tiers, failures = [], [], {}, []
    stats = Counter()
    for r in rows_in:
        ticker, cik = r["ticker"], int(r["cik"])
        try:
            raw, cached = fetch_cached(
                fetcher,
                f"https://data.sec.gov/submissions/CIK{cik:010d}.json",
                cache_dir / "submissions" / f"{ticker}.json", offline)
            stats["submissions_cached" if cached else
                  "submissions_fetched"] += 1
            row = parse_latest_8k(json.loads(raw), ticker, as_of)
            if row is None:
                failures.append({"ticker": ticker,
                                 "error": "no 8-K on/before as_of"})
                continue
            row.update({"name": r.get("name"), "sector": r.get("sector")})
            if not row["url"]:
                failures.append({"ticker": ticker,
                                 "error": "no primary document"})
                continue
            text_raw, cached = fetch_cached(
                fetcher, row["url"],
                cache_dir / "texts_8k" /
                f"{ticker.lower()}_{row['accession']}.htm", offline)
            stats["texts_cached" if cached else "texts_fetched"] += 1
            row["text_bytes"] = len(text_raw)
            row["text_sha256"] = hashlib.sha256(text_raw).hexdigest()
            result = extract_8k(row, text_raw.decode("utf-8", "replace"))
            ledger_row = {"ticker": ticker, "accession": row["accession"],
                          "items": row["items"], "status": result["status"],
                          "extraction": result["extraction"],
                          "validator": result["validator"]}
            meta_rows.append(row); ledger.append(ledger_row)
            tiers[ticker] = demo_tier(row, ledger_row)
        except Exception as e:  # recorded per ticker, never silent
            failures.append({"ticker": ticker, "error": str(e)[:200]})
    meta_rows.sort(key=lambda x: x["ticker"])
    ledger.sort(key=lambda x: x["ticker"])
    (out_dir / "latest8k63.jsonl").write_text(
        "".join(json.dumps(x, sort_keys=True) + "\n" for x in meta_rows))
    (out_dir / "ledger.jsonl").write_text(
        "".join(json.dumps(x, sort_keys=True) + "\n" for x in ledger))
    citations = sum(len(x["extraction"]["signals"]) for x in ledger)
    report = {
        "phase": 18, "as_of": as_of,
        "extraction_method": EXTRACTION_METHOD,
        "mock_only_no_nebius_spend": True,
        "tickers_target": len(rows_in), "tickers_with_latest_8k": len(meta_rows),
        "failures": failures,
        "status_counts": dict(Counter(x["status"] for x in ledger)),
        "validator_pass": sum(1 for x in ledger if x["validator"]["valid"]),
        "citations_verbatim": citations, "citations_total": citations,
        "demo_signals_shown": sum(len(t["signals"]) for t in tiers.values()),
        "category_distribution": dict(Counter(
            s["category"] for x in ledger
            for s in x["extraction"]["signals"])),
        "item_distribution": dict(Counter(
            i for x in meta_rows for i in x["items"]).most_common()),
        "filed_range": [min(x["filing_date"] for x in meta_rows),
                        max(x["filing_date"] for x in meta_rows)]
                       if meta_rows else None,
        "fetch": dict(stats),
        "network_requests": fetcher.network_requests,
        "evidence_tier": "current_8k distinct from periodic_10k_q; "
                         "width untested; exhibits not fetched",
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    for p in demo_paths:
        d = update_demo(json.loads(Path(p).read_text()), tiers)
        Path(p).write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
    return report


def main(argv=None) -> int:
    base = HERE.parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tickers", default=str(
        base / "baserate-extraction/output_phase17/latest63.jsonl"))
    ap.add_argument("--out-dir", default=str(
        base / "baserate-extraction/output_phase18"))
    ap.add_argument("--cache-dir", default=str(
        base / "baserate-data/output/phase18"))
    ap.add_argument("--demo", action="append", default=None)
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args(argv)
    demos = args.demo or [str(base / "baserate-repo/frontend/data.json"),
                          str(base / "baserate-end-product/frontend/data.json")]
    report = run(args.tickers, args.out_dir, args.cache_dir, demos,
                 as_of=args.as_of, offline=args.offline)
    print(json.dumps(report, indent=2))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
