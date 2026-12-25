#!/usr/bin/env python3
"""BaseRate phase 19: furnished 8-K exhibits (Items 2.02/7.01), 63 tickers.

Phase 18 fetched the latest 8-K primary document per demo ticker and
disclosed that furnished exhibits were not fetched -- for Item 2.02
(earnings) and 7.01 (Regulation FD) filings the substance sits in
Exhibit 99.x. This phase closes that gap for the same 63 latest 8-Ks:

- Select tickers whose latest 8-K (phase-18 ledger, asOf 2026-12-24)
  carries Item 2.02 and/or 7.01; other tickers are recorded as
  not_applicable, never silently skipped.
- Fetch the EDGAR filing index politely (<=3 req/s, identifying UA,
  sec.gov only, resumable cache), parse EX-99.x document rows, fetch
  those exhibit documents under the same rules. 403/429 stops.
- Mock keyword extraction (mock_keyword_8k_exhibit, not Nebius) over
  each exhibit, validator-gated against that exhibit's full text;
  citations verbatim <=40 words, section-labelled with item + exhibit.
- Demo update: exhibit signals join the SAME current_8k evidence tier
  (labelled by source document), primary-document signals kept; the
  tier still never touches the periodic filing/verdict/analogues and
  8-K width effect remains untested.

Honesty: exhibit-to-item mapping is by filing items, not proven per
exhibit; PDF exhibits are fetched/recorded but not text-extracted
(stdlib only). Exhibit texts stay in the local cache; do not commit.

Stdlib only. Works standalone (sibling baserate-* dirs) and in
baserate-repo (scripts/ + src/baserate package).
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_mod
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "baserate-extraction",
           HERE.parent / "baserate-sec",
           HERE.parent / "baserate-repo" / "src", HERE.parent / "src",
           HERE.parent / "scripts"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import phase18_latest_8k as p18  # noqa: E402
try:  # repo package layout
    from baserate.validator import validate, norm
    from baserate.sec_ingest import normalize_text
except ImportError:  # standalone sibling layout
    from validator import validate, norm  # type: ignore
    from sec_ingest import normalize_text  # type: ignore

EXTRACTION_METHOD = "mock_keyword_8k_exhibit"
FURNISHED_ITEMS = ("2.02", "7.01")
_EX99 = re.compile(r"^EX-99(?:\.\d+)?$", re.I)
# Exhibit-specific boilerplate on top of the phase-18 list: earnings
# releases carry call logistics, non-GAAP reconciliation preambles,
# contact blocks and company blurbs that keyword-match spuriously.
_EXHIBIT_BOILERPLATE = (
    "conference call", "webcast", "dial-in", "dial in",
    "replay will be available", "investor relations contact",
    "media contact", "investor contact", "for more information",
    "non-gaap financial measures", "reconciliation of non-gaap",
    "see the reconciliation", "unaudited condensed",
    "condensed consolidated statements", "condensed consolidated balance",
    "about the company", "is a leading provider",
    "will host", "will hold a", "join the call",
    "supplemental financial information", "additional information",
    "is a non-gaap", "non-gaap financial measure",
    "for illustrative purposes only", "applicable to common stock is",
    "we reclassified", "document news release",
    "businesses in more than", "is from platts",
)


# --- filing index parsing -----------------------------------------------------

def parse_filing_index(index_html: str) -> list[dict]:
    """EX-99.x document rows from an EDGAR filing index page.

    Columns: Seq | Description | Document | Type | Size. The exhibit
    label (e.g. EX-99.1) is usually in Description, Type is EX-99.
    """
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", index_html, re.S | re.I):
        cells = [re.sub(r"\s+", " ",
                        html_mod.unescape(re.sub(r"<[^>]+>", " ", c)))
                 .strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(cells) < 4:
            continue
        _seq, desc, doc_cell, typ = cells[0], cells[1], cells[2], cells[3]
        label = desc if _EX99.match(desc) else (
            typ if _EX99.match(typ) else None)
        if not label:
            continue
        hrefs = [h for h in re.findall(r'href="([^"]+)"', tr, re.I)
                 if h.startswith("/Archives/")]
        filename = doc_cell.split()[0] if doc_cell.split() else None
        if not filename or not hrefs:
            continue
        if not hrefs[0].endswith("/" + filename):
            continue
        size = None
        if len(cells) > 4:
            digits = re.sub(r"[^\d]", "", cells[4])
            size = int(digits) if digits else None
        out.append({"exhibit": label.upper(), "type": typ.upper(),
                    "description": desc, "filename": filename,
                    "path": hrefs[0], "size": size})
    # de-dupe by filename, keep first (index can repeat rows)
    seen, uniq = set(), []
    for r in out:
        if r["filename"] not in seen:
            seen.add(r["filename"]); uniq.append(r)
    return uniq


def select_furnished(row: dict) -> list[str]:
    return [i for i in FURNISHED_ITEMS if i in (row.get("items") or [])]


# --- mock exhibit extraction --------------------------------------------------

def _sentences(text: str):
    flat = re.sub(r"\s+", " ", text)
    for s in re.split(r"(?<=[.!?])\s+", flat):
        s = s.strip()
        if len(s.split()) >= 8:
            yield s


def _quality_ok(sentence: str) -> bool:
    words = sentence.split()
    if not (8 <= len(words) <= 60):
        return False
    alpha = sum(c.isalpha() for c in sentence)
    digit = sum(c.isdigit() for c in sentence)
    if alpha < 40 or digit > 0.35 * max(1, alpha + digit):
        return False
    letters = [c for c in sentence if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) > 0.6 * len(letters):
        return False  # table heading / all-caps banner
    return True


def extract_exhibit(row: dict, exhibit: dict, raw_text: str) -> dict:
    """Mock keyword extraction, validator-gated vs the exhibit text."""
    text = normalize_text(raw_text)
    items = select_furnished(row)
    item_label = "/".join(items) if items else "9.01"
    ex_label = exhibit["exhibit"].replace("EX-99", "Exhibit 99")
    section = f"8-K Item {item_label} {ex_label}"
    signals, seen = [], set()
    for sentence in _sentences(text):
        if len(signals) >= 5:
            break
        if not _quality_ok(sentence):
            continue
        low = sentence.lower()
        if "ex-99" in low or re.match(r"page \d+\b", low):
            continue
        if any(b in low for b in p18._BOILERPLATE):
            continue
        if any(b in low for b in _EXHIBIT_BOILERPLATE):
            continue
        category = next((c for c, words in p18._KEYWORD_CATEGORIES
                         if any(w in low for w in words)), None)
        if category is None or category in seen:
            continue
        quote = " ".join(sentence.split()[:40])
        if norm(quote) not in norm(text):
            continue
        wider = any(w in low for w in p18._UNCERTAINTY_WORDS)
        signals.append({
            "category": category, "change_vs_prior": "unclear",
            "summary": (f"Furnished exhibit discusses "
                        f"{category.replace('_', ' ')} matters."),
            "uncertainty_effect": "wider" if wider else "unclear",
            "evidence_quote": quote, "section": section,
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
            "Mock exhibit extraction (offline keyword stub, not "
            "Nebius): verbatim sentences from the furnished exhibit "
            "document." if signals else
            "Mock exhibit extraction found no keyword-matched "
            "sentence in the furnished exhibit."),
        "extraction_method": EXTRACTION_METHOD,
    }
    result = validate(extraction, text)
    verbatim = sum(1 for s in signals
                   if norm(s["evidence_quote"]) in norm(text))
    return {"extraction": extraction, "validator": result,
            "citations_verbatim": verbatim,
            "status": "ok" if signals and result["valid"] else
                      "insufficient_evidence" if result["valid"]
                      else "quarantined"}


# --- demo tier update ---------------------------------------------------------

def update_demo(data: dict, exhibit_info: dict) -> dict:
    """Merge exhibit evidence into current_8k tier; touch nothing else.

    Idempotent: exhibit signals from a prior run are replaced, not
    duplicated. Periodic filing/signals/verdict/analogues untouched.
    """
    for sym, t in data["tickers"].items():
        info = exhibit_info.get(sym)
        tier = t.get("latest8k")
        if info is None or not tier:
            continue
        primary = [s for s in tier["signals"]
                   if s.get("extractionMethod") == p18.EXTRACTION_METHOD]
        for s in primary:  # phase-18 note said exhibits not fetched
            s["citationNote"] = ("Real EDGAR 8-K primary document; mock "
                                 "keyword extraction (not Nebius). "
                                 "Width effect untested.")
        tier["signals"] = (info["demo_signals"] + primary)[:6]
        tier["status"] = ("ok" if tier["signals"]
                          else "insufficient_evidence")
        tier["exhibits"] = info["exhibits"]
        tier["exhibitStatus"] = info["status"]
        f = tier["filing"]
        items = ", ".join(f["items"]) or "not listed"
        if info["status"] == "not_applicable":
            note = (f"Current report (Items {items}), shown separately "
                    "from the 10-K/10-Q evidence above: it does not "
                    "change the filing verdict or analogues, and its "
                    "width effect is untested. Mock keyword extraction "
                    "over the primary document only (not Nebius; no "
                    "Item 2.02/7.01 furnished exhibit for this filing).")
        elif info["exhibits"]:
            labels = ", ".join(e["exhibit"] for e in info["exhibits"])
            note = (f"Current report (Items {items}), shown separately "
                    "from the 10-K/10-Q evidence above: it does not "
                    "change the filing verdict or analogues, and its "
                    "width effect is untested. Mock keyword extraction "
                    f"(not Nebius) over the primary document plus "
                    f"furnished exhibit(s) {labels}; exhibit signals "
                    "are labelled by source document.")
        else:
            note = (f"Current report (Items {items}), shown separately "
                    "from the 10-K/10-Q evidence above: it does not "
                    "change the filing verdict or analogues, and its "
                    "width effect is untested. Mock keyword extraction "
                    "over the primary document only (not Nebius; no "
                    "EX-99 exhibit found in the filing index).")
        f["extractionNote"] = note
        if len(t.get("evidenceTiers") or []) > 1:
            t["evidenceTiers"][1] = tier  # keep tier copies in sync
    data["evidenceTierNote"] = (
        "Two distinct filing evidence tiers: periodic 10-K/10-Q (drives "
        "the filing verdict/analogues where width-tested) and the "
        "latest 8-K current report (shown separately, mock extraction "
        "over primary document plus furnished Item 2.02/7.01 exhibits "
        "where present, width effect untested, never merged into the "
        "verdict).")
    return data


# --- main ---------------------------------------------------------------------

def run(latest_path, out_dir, cache_dir, demo_paths, offline=False,
        fetcher=None) -> dict:
    rows = [json.loads(l) for l in Path(latest_path).read_text()
            .splitlines() if l.strip()]
    out_dir, cache_dir = Path(out_dir), Path(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    fetcher = fetcher or p18.PoliteFetcher()
    ledger, exhibit_info, failures = [], {}, []
    stats = Counter()
    for row in sorted(rows, key=lambda r: r["ticker"]):
        ticker = row["ticker"]
        furnished = select_furnished(row)
        if not furnished:
            stats["not_applicable"] += 1
            exhibit_info[ticker] = {"status": "not_applicable",
                                    "exhibits": [], "demo_signals": []}
            ledger.append({"ticker": ticker,
                           "accession": row["accession"],
                           "items": row["items"],
                           "status": "not_applicable", "exhibits": []})
            continue
        try:
            raw, cached = p18.fetch_cached(
                fetcher, row["index_url"],
                cache_dir / "index" / f"{ticker}_{row['accession']}.html",
                offline)
            stats["index_cached" if cached else "index_fetched"] += 1
            exhibits = parse_filing_index(raw.decode("utf-8", "replace"))
            if not exhibits:
                stats["no_ex99_found"] += 1
                exhibit_info[ticker] = {"status": "no_ex99_found",
                                        "exhibits": [], "demo_signals": []}
                ledger.append({"ticker": ticker,
                               "accession": row["accession"],
                               "items": row["items"],
                               "status": "no_ex99_found", "exhibits": []})
                continue
            demo_signals, exhibit_meta, exhibit_rows = [], [], []
            for ex in exhibits:
                url = "https://www.sec.gov" + ex["path"]
                data_raw, cached = p18.fetch_cached(
                    fetcher, url,
                    cache_dir / "exhibits" /
                    f"{ticker.lower()}_{row['accession']}_{ex['filename']}",
                    offline)
                stats["exhibits_cached" if cached
                      else "exhibits_fetched"] += 1
                meta = {**ex, "url": url, "bytes": len(data_raw),
                        "sha256": hashlib.sha256(data_raw).hexdigest()}
                if ex["filename"].lower().endswith(".pdf"):
                    meta["extraction_status"] = "unsupported_pdf"
                    exhibit_rows.append({**meta, "status":
                                         "unsupported_pdf",
                                         "extraction": None,
                                         "validator": None,
                                         "citations_verbatim": 0})
                    exhibit_meta.append(meta)
                    continue
                result = extract_exhibit(
                    row, ex, data_raw.decode("utf-8", "replace"))
                meta["extraction_status"] = result["status"]
                meta["signal_count"] = len(
                    result["extraction"]["signals"])
                exhibit_meta.append(meta)
                exhibit_rows.append({**meta, "status": result["status"],
                                     "extraction": result["extraction"],
                                     "validator": result["validator"],
                                     "citations_verbatim":
                                         result["citations_verbatim"]})
                if result["status"] == "ok":
                    for s in result["extraction"]["signals"]:
                        if s["category"] in {d["category"]
                                             for d in demo_signals}:
                            continue
                        demo_signals.append({
                            "summary": s["summary"],
                            "quote": s["evidence_quote"],
                            "category": s["category"],
                            "section": s["section"],
                            "form": "8-K",
                            "filed": row["filing_date"],
                            "accession": row["accession"],
                            "edgarUrl": row["index_url"],
                            "documentUrl": url,
                            "sourceDocument": ex["exhibit"],
                            "extractionMethod": EXTRACTION_METHOD,
                            "citationNote": (
                                "Real EDGAR furnished exhibit; mock "
                                "keyword extraction (not Nebius). "
                                "Width effect untested."),
                        })
            status = ("ok" if demo_signals else
                      "insufficient_evidence")
            stats[status] += 1
            exhibit_info[ticker] = {"status": status,
                                    "exhibits": exhibit_meta,
                                    "demo_signals": demo_signals}
            ledger.append({"ticker": ticker,
                           "accession": row["accession"],
                           "items": row["items"], "status": status,
                           "exhibits": exhibit_rows})
        except Exception as e:  # recorded per ticker, never silent
            failures.append({"ticker": ticker, "error": str(e)[:200]})
            stats["failed"] += 1
    ledger.sort(key=lambda x: x["ticker"])
    (out_dir / "ledger.jsonl").write_text(
        "".join(json.dumps(x, sort_keys=True) + "\n" for x in ledger))
    all_ex = [e for x in ledger for e in x["exhibits"]]
    citations = sum(len((e.get("extraction") or {}).get("signals") or [])
                    for e in all_ex)
    verbatim = sum(e.get("citations_verbatim") or 0 for e in all_ex)
    report = {
        "phase": 19,
        "extraction_method": EXTRACTION_METHOD,
        "mock_only_no_nebius_spend": True,
        "tickers_target": len(rows),
        "tickers_furnished_items": sum(
            1 for r in rows if select_furnished(r)),
        "item_counts": dict(Counter(
            i for r in rows for i in select_furnished(r))),
        "status_counts": dict(Counter(x["status"] for x in ledger)),
        "exhibits_found": len(all_ex),
        "exhibit_labels": dict(Counter(e["exhibit"] for e in all_ex)),
        "exhibit_status_counts": dict(Counter(
            e["status"] for e in all_ex)),
        "validator_pass": sum(1 for e in all_ex
                              if e.get("validator")
                              and e["validator"]["valid"]),
        "validator_total": sum(1 for e in all_ex if e.get("validator")),
        "citations_verbatim": verbatim, "citations_total": citations,
        "demo_exhibit_signals_available": sum(
            len(v["demo_signals"]) for v in exhibit_info.values()),
        "category_distribution": dict(Counter(
            s["category"] for e in all_ex
            for s in ((e.get("extraction") or {}).get("signals") or []))),
        "failures": failures,
        "fetch": dict(stats),
        "network_requests": fetcher.network_requests,
        "evidence_tier": "current_8k distinct from periodic_10k_q; "
                         "exhibit signals labelled by source; width "
                         "untested",
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    for p in demo_paths:
        d = update_demo(json.loads(Path(p).read_text()), exhibit_info)
        Path(p).write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
    return report


def main(argv=None) -> int:
    base = HERE.parent
    if (base / "baserate-extraction").is_dir():
        root = base
    else:  # repo layout: scripts/ under baserate-repo
        root = base.parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--latest", default=str(
        root / "baserate-extraction/output_phase18/latest8k63.jsonl"))
    ap.add_argument("--out-dir", default=str(
        root / "baserate-extraction/output_phase19"))
    ap.add_argument("--cache-dir", default=str(
        root / "baserate-data/output/phase19"))
    ap.add_argument("--demo", action="append", default=None)
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args(argv)
    demos = args.demo or [str(root / "baserate-repo/frontend/data.json"),
                          str(root /
                              "baserate-end-product/frontend/data.json")]
    report = run(args.latest, args.out_dir, args.cache_dir, demos,
                 offline=args.offline)
    print(json.dumps(report, indent=2))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
