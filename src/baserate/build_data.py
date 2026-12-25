#!/usr/bin/env python3
"""BaseRate build step: quant JSON (+ validated filing signals, + analogue
engine output) -> frontend data.json.

Deterministic, template-based verdict text, no LLM. A ticker whose extraction
fails validator.py is quarantined to tier-A (base rates only) unless --strict.

Honesty rules (QA): extraction alone never claims a width effect — without a
width test the chip reads "Signals extracted — width effect untested". A
wider/narrower verdict is emitted only from a width test: either the
analogue_verdict parameter (TESTED_* wording) or, preferably, the analogue
engine result below, which supersedes both the filing-signal wording and
analogue_verdict when present.

Analogues (optional, per ticker): the dict returned by
baserate-analogues/analogues.py:find_analogues(). When present it is the
authority for filingVerdict (width test, not the extraction model's say-so):
  status ok + verdict wider/narrower/no_clear_change -> verdict chip + cards,
      widthTested=True
  status exploratory -> cards shown, no wider/narrower verdict
  status insufficient_cases -> no cards, honest "not enough" state
A plain list is still accepted for backwards compatibility (pre-built cards,
passed through untouched).

Per-ticker honesty: sample labelling is per ticker, not global. A ticker is
sample-signalled if --sample-signals / sample_signals=True covers it, if it is
named in sample_signals={...} / --sample-signals-tickers, or if its extraction
carries "sample_signals": true. Real extractions may carry
"extraction_method" (e.g. "mock_keyword_pilot") and "extraction_note"; both
pass through to filing/signals so a real filing extracted by a mock pilot is
labelled as exactly that — never as sample, never as Nebius. A ticker with no
extraction is tier-A: filing null, no signals, "Filing not extracted yet".
"""
from __future__ import annotations
import argparse, json, re, sys
from datetime import date
from pathlib import Path

try:
    from baserate.validator import validate as _validate
except Exception:  # validator optional at import time; required if signals given
    _validate = None

DISCLAIMER = "Historical ranges, not a forecast. Not financial advice."
# QA fix: extraction alone never claims a width effect. A wider/narrower
# verdict is emitted only when a width test (analogue_verdict or the analogue
# engine result) is passed in.
FILING_SENTENCE = {
    "wider": "Filing signals were extracted (cited below); whether they widen the usual range is untested — not enough similar cases yet.",
    "narrower": "Filing signals were extracted (cited below); whether they narrow the usual range is untested — not enough similar cases yet.",
    "unchanged": "Filing signals were extracted (cited below); whether they change the usual range is untested — not enough similar cases yet.",
    "insufficient_evidence": "There is not enough filing evidence to say whether that changes.",
}
FILING_VERDICT = {
    "wider": "Signals extracted — width effect untested",
    "narrower": "Signals extracted — width effect untested",
    "unchanged": "Signals extracted — width effect untested",
    "insufficient_evidence": "Filing change: insufficient evidence",
}
TESTED_FILING_SENTENCE = {
    "wider": "In similar past cases, moves were wider than usual (analogue width test passed).",
    "narrower": "In similar past cases, moves were narrower than usual (analogue width test passed).",
    "no_clear_change": "In similar past cases, there was no clear change in move width (analogue width test).",
}
TESTED_FILING_VERDICT = {
    "wider": "Similar cases: wider moves",
    "narrower": "Similar cases: narrower moves",
    "no_clear_change": "Similar cases: no clear width change",
}
# Analogue-engine verdict -> frontend chip / verdict sentence. Width only,
# never direction. Wording matches the prototype's sample chips.
ANALOGUE_VERDICT = {
    "wider": "Moves were bigger in similar times",
    "narrower": "Moves were smaller in similar times",
    "no_clear_change": "No clear change",
    "exploratory": "Similar cases: exploratory only",
    "insufficient_cases": "Not enough similar cases",
}
ANALOGUE_SENTENCE = {
    "wider": "In similar past filings, moves were wider than usual.",
    "narrower": "In similar past filings, moves were narrower than usual.",
    "no_clear_change": "Similar past filings show no clear change in how much it moves.",
    "exploratory": "There are some similar past filings, but not enough for a wider/narrower verdict yet.",
    "insufficient_cases": "There are not enough similar past filings to say whether that changes.",
}
MAX_ANALOGUE_CARDS = 6  # closest cases only; summary discloses the full n
# Appended to analogueSummary when the engine result carries a "method"
# (e.g. filing_event_vol_only_no_signal_matching): matching without extracted
# historical signals must never read as content similarity.
METHOD_DISCLOSURE = (" Matching is by ticker, filing form and volatility "
                     "regime only \u2014 not by filing content (historical "
                     "filing signals not yet extracted).")
N_DISCLOSURE = "n counts overlapping windows, not independent observations."


def _pct(x):
    return None if x is None else round(x * 100, 1)

def to_frontend_ranges(quant):
    out = []
    for d, w in sorted(quant["windows"].items(), key=lambda kv: int(kv[0])):
        r = {"days": int(d), "typical": _pct(w["typical_abs_move"]),
             "p25": _pct(w["p25"]), "p75": _pct(w["p75"]), "n": w["n"],
             "middleHalf": [_pct(w["p25"]), _pct(w["p75"])],
             "overlapping": True, "nNote": N_DISCLOSURE}
        for k in ("p10", "p50", "p90", "mean", "stdev", "min", "max"):
            if k in w:
                r[k] = _pct(w[k])
        out.append(r)
    return out

def _badge(filing_type, filed_at):
    d = date.fromisoformat(str(filed_at)[:10])
    return f"{filing_type} · filed {d.day} {d:%b %Y}"

def _edgar_url(accession, cik, sample=False):
    """Real EDGAR index URL only for real filings with a CIK; never fake one
    for sample/fictional accessions."""
    if sample or not accession or not cik:
        return None
    digits = str(cik).lstrip("0")
    if not digits.isdigit() or not re.fullmatch(r"\d{4,10}-\d{2}-\d{6}", str(accession)):
        return None
    return (f"https://www.sec.gov/Archives/edgar/data/{digits}/"
            f"{str(accession).replace('-', '')}/{accession}-index.html")

def _analogue_label(case, ticker):
    """Card label from engine case: who/when-type + why it matched."""
    head = case.get("filing_type") or "Filing"
    if case.get("ticker") and case["ticker"].upper() != ticker:
        head = f"{case['ticker'].upper()} {head}"
    reasons = [r for r in (case.get("reasons") or []) if r != "same ticker"]
    if case.get("ticker", "").upper() == ticker and not reasons:
        reasons = ["same ticker"]
    return f"{head} · {'; '.join(reasons)}" if reasons else head

def to_frontend_analogues(result, ticker, typical20, max_cards=MAX_ANALOGUE_CARDS):
    """Map find_analogues() output -> (cards, summary, filing_verdict, meta).

    Cards are the closest cases (by engine distance, never cherry-picked by
    outcome) in the prototype's shape {date, label, outcome20, typical}
    plus provenance fields the frontend may ignore. Insufficient cases emit
    no cards: showing them would imply evidence the engine refused to claim.
    """
    if not isinstance(result, dict):
        raise ValueError(f"{ticker}: analogues must be an engine-result dict or a card list")
    rt = str(result.get("ticker", ticker)).upper()
    if rt != ticker:
        raise ValueError(f"{ticker}: analogue result is for {rt}, refusing to attach it")
    status = result.get("status")
    verdict = result.get("verdict")
    if status not in ("ok", "exploratory", "insufficient_cases"):
        raise ValueError(f"{ticker}: unknown analogue status {status!r}")
    if verdict not in ANALOGUE_VERDICT:
        raise ValueError(f"{ticker}: unknown analogue verdict {verdict!r}")
    if status != "ok" and verdict != status:
        raise ValueError(f"{ticker}: analogue status {status!r} but verdict {verdict!r}")
    n, n_eff = result.get("n", 0), result.get("n_eff", 0)
    horizon = str(result.get("primary_horizon", 20))
    stats = (result.get("horizons") or {}).get(horizon) or {}
    meta = {"status": status, "verdict": verdict, "n": n, "nEff": n_eff,
            "primaryHorizon": int(horizon),
            "composition": result.get("composition") or {},
            "distinctTickers": result.get("distinct_tickers"),
            "distinctDates": result.get("distinct_dates"),
            "widthRatio": stats.get("width_ratio"),
            "widthRatioCi": stats.get("width_ratio_ci"),
            "medianAbsMove": _pct(stats.get("median_abs_move")),
            "typical": typical20}
    if result.get("method"):
        meta["method"] = result["method"]
        meta["methodNote"] = result.get("method_note")
    comp = meta["composition"]
    comp_text = ""
    if comp:
        parts = [f"{comp[k]} {k.replace('_', ' ')}" for k in
                 ("same_ticker", "sector_peers", "broader") if comp.get(k)]
        if parts:
            comp_text = f" ({', '.join(parts)})"
    if status == "insufficient_cases":
        summary = (f"Not enough similar cases to say "
                   f"(found {n}, effective sample {n_eff}){comp_text}.")
        if result.get("method"):
            summary += METHOD_DISCLOSURE
        return [], summary, ANALOGUE_VERDICT[verdict], meta
    cases = sorted(result.get("cases") or [],
                   key=lambda c: (c.get("distance", 1.0), c.get("filed_at", "")))
    cards = []
    for c in cases:
        outcome20 = (c.get("outcomes") or {}).get("20")
        if outcome20 is None:
            continue  # card is a 20-day card; never fabricate the outcome
        filed = str(c.get("filed_at", ""))[:10]
        try:
            d = date.fromisoformat(filed)
            label_date = f"{d:%b %Y}"
        except ValueError:
            label_date = filed
        cards.append({"date": label_date, "label": _analogue_label(c, ticker),
                      "outcome20": _pct(outcome20), "typical": typical20,
                      "ticker": c.get("ticker"), "filed": filed,
                      "accession": c.get("accession") or None,
                      "distance": c.get("distance"), "tier": c.get("tier"),
                      "reasons": c.get("reasons") or [],
                      "signals": c.get("signals") or []})
        if len(cards) >= max_cards:
            break
    median_abs, ratio, ci = meta["medianAbsMove"], meta["widthRatio"], meta["widthRatioCi"]
    detail = ""
    if median_abs is not None and typical20 is not None:
        detail = (f": median {horizon}-day move ±{median_abs}% "
                  f"vs typical ±{typical20}%")
        if ratio is not None:
            detail += f" (width ratio {ratio}"
            if ci:
                detail += f", 95% CI {ci[0]}–{ci[1]}"
            detail += ")"
    if status == "exploratory":
        summary = (f"In {n} similar cases (effective sample {n_eff}){comp_text}"
                   f"{detail}. Exploratory only — not enough evidence for a "
                   f"wider/narrower verdict.")
    else:
        summary = (f"In {n} similar cases (effective sample {n_eff}){comp_text}"
                   f"{detail}.")
    if result.get("method"):
        summary += METHOD_DISCLOSURE
    return cards, summary, ANALOGUE_VERDICT[verdict], meta

def build_ticker(quant, master=None, extraction=None, source_text=None,
                 analogues=None, analogue_summary=None, strict=False,
                 sample=False, analogue_verdict=None, sample_signals=False,
                 price_source=None):
    ticker = quant["ticker"].upper()
    master = master or {}
    # Per-ticker sample labelling: the global/collection flag resolved by
    # build_data, or the extraction's own "sample_signals": true.
    eff_sample_signals = bool(sample_signals) or bool(
        extraction and extraction.get("sample_signals"))
    name = master.get("name", ticker)
    ranges = to_frontend_ranges(quant)
    by_days = {r["days"]: r for r in ranges}
    m20 = by_days[20]
    verdict = (f"{name} usually moves about {by_days[1]['typical']}% in a day "
               f"and {m20['typical']}% in a month (typical = median absolute move; "
               f"middle half of months {m20['p25']:+.1f}% to {m20['p75']:+.1f}%, "
               f"so the range is not symmetric around zero).")
    entry = {"ticker": ticker, "name": name, "sector": master.get("sector", ""),
             "lastClose": round(quant["last_close"], 2) if quant.get("last_close") is not None else None,
             "verdict": verdict, "ranges": ranges,
             "asOf": quant.get("as_of"), "nDisclosure": N_DISCLOSURE,
             "widthTested": analogue_verdict in TESTED_FILING_VERDICT,
             "filing": None, "filingVerdict": "Filing not extracted yet",
             "signals": [], "analogueSummary": analogue_summary or "Not enough similar cases to say",
             "analogues": analogues if isinstance(analogues, list) else [],
             "priceSource": price_source,
             "priceRowsUsed": quant.get("price_rows_used"),
             "priceFirstDate": quant.get("first_date"),
             "priceLastDate": quant.get("last_date"),
             "sampleSignals": eff_sample_signals}
    if sample and not eff_sample_signals and price_source is None:
        for k in ("priceSource", "priceRowsUsed", "priceFirstDate", "priceLastDate", "sampleSignals"):
            entry.pop(k, None)
    filing_sentence = ("Its latest filing has not been extracted yet, so "
                       "this shows base rates only.") if extraction is None else None
    if extraction is not None:
        if _validate is None:
            raise RuntimeError("validator.py not importable; cannot emit signals")
        result = _validate(extraction, source_text or "")
        errors = list(result["errors"])
        filed = str(extraction.get("filed_at") or "")[:10]
        as_of = str(quant.get("as_of") or "")[:10]
        if filed and as_of and filed > as_of:
            errors.append(f"filing filed_at {filed} is after quant as_of {as_of} (point-in-time)")
        period_end = str(extraction.get("period_end") or "")[:10]
        if period_end and filed and period_end > filed:
            errors.append(f"filing period_end {period_end} is after filed_at {filed}")
        result = {**result, "valid": not errors, "errors": errors}
        if not result["valid"]:
            if strict:
                raise ValueError(f"{ticker}: extraction failed validation: {result['errors']}")
            entry["quarantined"] = result["errors"]  # tier-A fallback, no signals emitted
            entry["filingVerdict"] = "Filing evidence not validated"
            filing_sentence = FILING_SENTENCE["insufficient_evidence"]
        else:
            overall = extraction["overall_uncertainty"]
            accession = extraction.get("accession_number")
            cik = extraction.get("cik") or master.get("cik")
            sig_sample = sample or eff_sample_signals
            edgar_url = _edgar_url(accession, cik, sample=sig_sample)
            extraction_method = extraction.get("extraction_method")
            extraction_note = extraction.get("extraction_note")
            citation_note = (("Sample citation — fictional accession, no EDGAR filing." if sample else
                              "Sample filing signal — illustrative only, not from this company's filing; fictional accession, no EDGAR filing.")
                             if sig_sample else
                             extraction_note or
                             (None if edgar_url else "Accession shown; EDGAR link unavailable (no CIK)."))
            if extraction_method:
                entry["extractionMethod"] = extraction_method
            entry["filingSignal"] = overall
            entry["filing"] = {"type": extraction["filing_type"],
                               "filed": filed, "periodEnd": period_end or None,
                               "accession": accession, "cik": cik,
                               "edgarUrl": edgar_url, "citationNote": citation_note,
                               **({"extractionMethod": extraction_method} if extraction_method else {}),
                               **({"extractionNote": extraction_note} if extraction_note and not sig_sample else {}),
                               **({"sample": True} if eff_sample_signals else {}),
                               "badge": ("Sample filing · " if eff_sample_signals else "") + _badge(extraction["filing_type"], extraction["filed_at"])}
            if analogue_verdict in TESTED_FILING_VERDICT:
                entry["filingVerdict"] = TESTED_FILING_VERDICT[analogue_verdict]
                filing_sentence = TESTED_FILING_SENTENCE[analogue_verdict]
            else:
                entry["filingVerdict"] = FILING_VERDICT[overall]
                filing_sentence = FILING_SENTENCE[overall]
            entry["signals"] = [{"summary": s["summary"], "quote": s["evidence_quote"],
                                 "section": s["section"], "accession": accession,
                                 "edgarUrl": edgar_url, "filed": filed,
                                 "form": extraction["filing_type"],
                                 "citationNote": citation_note,
                                 **({"extractionMethod": extraction_method} if extraction_method else {}),
                                 **({"sample": True} if eff_sample_signals else {})}
                                for s in extraction["signals"]]
    if isinstance(analogues, dict):
        # Engine output supersedes the filing-signal chip/sentence (and any
        # analogue_verdict): the width test, not the extraction model,
        # decides wider/narrower. widthTested follows the engine status.
        cards, summary, chip, meta = to_frontend_analogues(
            analogues, ticker, by_days[20]["typical"])
        entry["analogues"] = cards
        if not analogue_summary:
            entry["analogueSummary"] = summary
        entry["filingVerdict"] = chip
        entry["analogueMeta"] = meta
        entry["widthTested"] = meta["status"] == "ok"
        filing_sentence = ANALOGUE_SENTENCE[meta["verdict"]]
    if filing_sentence:
        entry["verdict"] += " " + filing_sentence
    return entry

def build_data(quants, master=None, extractions=None, sources=None, sample=False, strict=False, analogue_verdicts=None, sample_signals=False, price_source=None, analogues=None):
    """sample_signals: False, True (every ticker), or a collection of ticker
    symbols whose filing signals are sample/illustrative. An extraction may
    also self-label with "sample_signals": true. Per-ticker entry fields are
    the authority; top-level sampleSignals means at least one ticker is
    sample-signalled, with sampleSignalTickers naming them when it is a
    proper subset."""
    master, extractions, sources = master or {}, extractions or {}, sources or {}
    analogues = analogues or {}
    sample_set = None if isinstance(sample_signals, bool) else {str(t).upper() for t in sample_signals}
    tickers = {}
    for q in quants:
        t = q["ticker"].upper()
        per_ticker_sample = bool(sample_signals) if sample_set is None else t in sample_set
        tickers[t] = build_ticker(q, master.get(t), extractions.get(t), sources.get(t), analogues=analogues.get(t), strict=strict, sample=sample, analogue_verdict=(analogue_verdicts or {}).get(t), sample_signals=per_ticker_sample, price_source=price_source)
    as_of = max((q["as_of"] for q in quants), default=date.today().isoformat())
    data = {"asOf": as_of, "disclaimer": DISCLAIMER, "tickers": dict(sorted(tickers.items()))}
    if sample:
        data["sample"] = True
    sample_tickers = sorted(t for t, e in tickers.items() if e.get("sampleSignals"))
    if sample_tickers:
        data["sampleSignals"] = True
        if not sample:
            data["sample"] = False
        if len(sample_tickers) < len(tickers):
            data["sampleSignalTickers"] = sample_tickers
    if price_source:
        data["priceSource"] = price_source
    return data

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--quant", nargs="+", required=True, help="quant JSON file(s) from base_rates.py")
    p.add_argument("--master", help="JSON {TICKER:{name,sector}}")
    p.add_argument("--signals", help="JSON {TICKER: extraction} (validated; needs --sources)")
    p.add_argument("--sources", help="JSON {TICKER: source filing text}")
    p.add_argument("--analogues", help="JSON {TICKER: find_analogues() result} from baserate-analogues")
    p.add_argument("--out", default="data.json")
    p.add_argument("--sample", action="store_true", help="everything is sample data")
    p.add_argument("--sample-signals", action="store_true", help="base rates real; filing signals are sample/illustrative (all tickers)")
    p.add_argument("--sample-signals-tickers", help="comma-separated tickers whose filing signals are sample/illustrative; other tickers keep their real/sample labelling")
    p.add_argument("--price-source", help="provenance label for price/base-rate data")
    p.add_argument("--strict", action="store_true", help="fail instead of quarantining invalid signals")
    a = p.parse_args(argv)
    load = lambda path: json.loads(Path(path).read_text()) if path else None
    sample_signals = True if a.sample_signals else (
        {t.strip().upper() for t in a.sample_signals_tickers.split(",") if t.strip()}
        if a.sample_signals_tickers else False)
    data = build_data([load(q) for q in a.quant], load(a.master), load(a.signals),
                      load(a.sources), sample=a.sample, strict=a.strict,
                      sample_signals=sample_signals, price_source=a.price_source,
                      analogues=load(a.analogues))
    Path(a.out).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    print(f"wrote {a.out}: {len(data['tickers'])} ticker(s), asOf {data['asOf']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
