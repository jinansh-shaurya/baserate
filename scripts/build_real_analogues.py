#!/usr/bin/env python3
"""Build real filing-event analogues for the BaseRate demo (offline, stdlib).

For each ticker, the query is its latest SEC filing in
``../baserate-data/output/filings.jsonl`` on/before ``as_of``; the historical
event pool is that ticker's *prior* filings only. Outcomes come from
``prices_yahoo.csv`` adjusted closes: the anchor is the last trading day
on/before the filing date and the horizon-h outcome is
``adj_close[anchor+h] / adj_close[anchor] - 1`` for h in 1/5/20 (the quant
module's definition). ``outcome_end`` is explicit (the anchor+20 trading
day) and must be <= as_of, so no outcome uses information after as_of; the
analogue engine re-checks this guard.

Conservative intraday caveat: filings released before the close may already
be partly reflected in the anchor close, so measured post-filing moves can
understate the full filing reaction. That biases width ratios down, not up.

HONESTY: historical filing signals/content are NOT extracted yet, so matching
is same ticker + filing form + volatility regime only -- NOT signal/content
similarity. Query and event signals are empty. The event pool is restricted
to the same ticker for every ticker: without signal matching, cross-ticker
"analogues" (which the engine's tier expansion would otherwise pull in, e.g.
padding a thin filing history with AAPL/NVDA events) would not be meaningful
and could fake a verdict. A ticker with too little filing history therefore
honestly reports ``insufficient_cases``. (Filing history is paginated EDGAR:
44 filings/ticker back to 2016, so NVDA/AAPL/JPM all clear the bar.)

vol_percentile is point-in-time: trailing-20-trading-day sample stdev of
daily returns ending at the anchor, ranked against that ticker's own
trailing-20 vol observations strictly before the anchor (needs >= 60 prior
vol observations, else None). No price after the anchor enters it.

Output: ``build/analogues_real.json`` = {TICKER: find_analogues() result
plus method/method_note/query/event_pool provenance}. No network calls.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import statistics
import sys
from collections import Counter
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # repo root (script in scripts/)
sys.path.insert(0, str(HERE / "src"))
from baserate.analogues import find_analogues  # noqa: E402

HORIZONS = (1, 5, 20)
VOL_WINDOW = 20          # trailing trading days of daily returns
MIN_PRIOR_VOL_OBS = 60   # prior vol observations needed for a percentile
METHOD = "filing_event_vol_only_no_signal_matching"
METHOD_NOTE = ("Matching is by same ticker, filing form and volatility "
               "regime only -- historical filing content/signals were not "
               "extracted, so this is not signal/content similarity.")
DEFAULT_AS_OF = "2026-12-24"  # quant as_of for the demo base rates
DEFAULT_TICKERS = ("NVDA", "AAPL", "JPM")


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def load_prices(path):
    """prices_yahoo.csv -> {ticker: [(date, adj_close), ...] sorted}."""
    out = {}
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            out.setdefault(row["ticker"].upper(), []).append(
                (date.fromisoformat(row["date"][:10]), float(row["adj_close"])))
    for rows in out.values():
        rows.sort()
    return out


def load_filings(path):
    """filings.jsonl -> {ticker: [filing dict, ...] sorted by filing_date}."""
    out = {}
    for line in Path(path).read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            out.setdefault(row["ticker"].upper(), []).append(row)
    for rows in out.values():
        rows.sort(key=lambda r: (r["filing_date"], r["accession"]))
    return out


def load_unconditional(data_dir, ticker):
    """base_rates_<T>.json windows -> {horizon: {typical_abs_move}}."""
    quant = json.loads((Path(data_dir) / f"base_rates_{ticker}.json").read_text())
    return {str(h): {"typical_abs_move": quant["windows"][str(h)]["typical_abs_move"]}
            for h in HORIZONS}


# --------------------------------------------------------------------------- #
# Price-derived features (all point-in-time at the anchor)
# --------------------------------------------------------------------------- #
def anchor_index(dates, filing_date):
    """Index of the last trading day on/before filing_date, or None."""
    idx = bisect.bisect_right(dates, filing_date) - 1
    return idx if idx >= 0 else None


def trailing_vols(closes):
    """vols[i] = sample stdev of the VOL_WINDOW daily returns ending at i
    (returns closes[j]/closes[j-1]-1 for j in i-19..i); None until defined.
    Uses only closes up to i."""
    returns = [None] + [closes[i] / closes[i - 1] - 1.0
                        for i in range(1, len(closes))]
    vols = []
    for i in range(len(closes)):
        window = returns[i - VOL_WINDOW + 1:i + 1] if i >= VOL_WINDOW else []
        vols.append(statistics.stdev(window)
                    if len(window) == VOL_WINDOW and None not in window else None)
    return vols


def vol_percentile(vols, idx):
    """Percentile (0..100) of vols[idx] vs vol observations strictly before
    idx; None if vols[idx] is undefined or < MIN_PRIOR_VOL_OBS prior obs."""
    if idx is None or vols[idx] is None:
        return None
    prior = [v for v in vols[:idx] if v is not None]
    if len(prior) < MIN_PRIOR_VOL_OBS:
        return None
    return round(100.0 * sum(1 for v in prior if v <= vols[idx]) / len(prior), 2)


def outcomes_at(closes, idx):
    """{h: adj_close[idx+h]/adj_close[idx]-1}; caller ensures idx+20 exists."""
    return {str(h): closes[idx + h] / closes[idx] - 1.0 for h in HORIZONS}


# --------------------------------------------------------------------------- #
# Event construction
# --------------------------------------------------------------------------- #
def build_event(filing, prices, vols, sector, as_of, with_outcomes=True):
    """One engine event dict, or (None, reason) if unusable as history.

    Query events pass with_outcomes=False: the query's own realised outcome
    is never fed to the engine.
    """
    dates = [d for d, _ in prices]
    closes = [c for _, c in prices]
    filed = date.fromisoformat(filing["filing_date"][:10])
    idx = anchor_index(dates, filed)
    if idx is None:
        return None, "no_price_on_or_before_filing_date"
    event = {
        "ticker": filing["ticker"].upper(),
        "sector": sector,
        "filing_type": filing["form"],
        "filed_at": filed.isoformat(),
        "accession": filing["accession"],
        "vol_percentile": vol_percentile(vols, idx),
        "signals": [],  # not extracted for historical filings -- see docstring
        "_anchor_date": dates[idx].isoformat(),
    }
    if with_outcomes:
        if idx + max(HORIZONS) >= len(closes):
            return None, "outcome_window_beyond_price_history"
        outcome_end = dates[idx + max(HORIZONS)]
        if outcome_end > as_of:
            return None, "outcome_not_realised_by_as_of"
        event["outcomes"] = outcomes_at(closes, idx)
        event["outcome_end"] = outcome_end.isoformat()
    return event, None


def build_ticker_analogues(ticker, filings, prices, sector, unconditional, as_of):
    """Latest filing as query vs same-ticker prior filings only."""
    eligible = [f for f in filings
                if date.fromisoformat(f["filing_date"][:10]) <= as_of]
    if not eligible:
        raise ValueError(f"{ticker}: no filing on/before {as_of}")
    query_filing = eligible[-1]
    query_date = date.fromisoformat(query_filing["filing_date"][:10])
    vols = trailing_vols([c for _, c in prices])
    query, reason = build_event(query_filing, prices, vols, sector, as_of,
                                with_outcomes=False)
    if query is None:
        raise ValueError(f"{ticker}: query filing unusable ({reason})")

    # Prior filings only, same ticker only (see docstring: cross-ticker
    # padding without signal matching would not be meaningful).
    prior = [f for f in eligible
             if date.fromisoformat(f["filing_date"][:10]) < query_date
             and f["accession"] != query_filing["accession"]]
    events, excluded = [], Counter()
    for filing in prior:
        event, reason = build_event(filing, prices, vols, sector, as_of)
        if event is None:
            excluded[reason] += 1
        else:
            events.append(event)

    result = find_analogues(
        {k: v for k, v in query.items() if not k.startswith("_")},
        [{k: v for k, v in e.items() if not k.startswith("_")} for e in events],
        unconditional, as_of=as_of)
    result["method"] = METHOD
    result["method_note"] = METHOD_NOTE
    result["query"] = {
        "accession": query_filing["accession"], "form": query_filing["form"],
        "filed_at": query["filed_at"], "anchor_date": query["_anchor_date"],
        "vol_percentile": query["vol_percentile"], "signals": [],
    }
    result["event_pool"] = {
        "same_ticker_only": True,
        "prior_filings_considered": len(prior),
        "events_usable": len(events),
        "events_excluded": dict(excluded),
    }
    return result


def build_all(data_dir, master, as_of, tickers=DEFAULT_TICKERS):
    data_dir = Path(data_dir)
    prices = load_prices(data_dir / "prices_yahoo.csv")
    filings = load_filings(data_dir / "filings.jsonl")
    return {t: build_ticker_analogues(
                t, filings[t], prices[t], (master.get(t) or {}).get("sector", ""),
                load_unconditional(data_dir, t), as_of)
            for t in tickers}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", default=str(HERE.parent / "baserate-data" / "output"))
    p.add_argument("--master", default=str(HERE / "data" / "master_real.json"))
    p.add_argument("--out", default=str(HERE / "build" / "analogues_real.json"))
    p.add_argument("--as-of", default=DEFAULT_AS_OF)
    p.add_argument("--tickers", nargs="+", default=list(DEFAULT_TICKERS))
    a = p.parse_args(argv)
    master = json.loads(Path(a.master).read_text())
    results = build_all(a.data_dir, master, date.fromisoformat(a.as_of),
                        [t.upper() for t in a.tickers])
    Path(a.out).write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
    for t, r in sorted(results.items()):
        stats = (r["horizons"].get("20") or {})
        print(f"{t}: status={r['status']} verdict={r['verdict']} n={r['n']} "
              f"n_eff={r['n_eff']} width_ratio={stats.get('width_ratio')} "
              f"CI={stats.get('width_ratio_ci')} "
              f"(pool: {r['event_pool']['events_usable']} usable of "
              f"{r['event_pool']['prior_filings_considered']} prior filings)")
    print(f"wrote {a.out} (method: {METHOD})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
