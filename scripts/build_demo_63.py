#!/usr/bin/env python3
"""Phase 17: build 63-ticker demo data.json (both frontend copies).

Inputs (local, not committed): phase15 base_rates_63 + prices_63,
phase16 calibration_63 (chosen variant + final conformal factors),
phase17 latest-filing extraction ledger (mock_keyword_pipeline),
constituents.csv, and the existing 3-ticker data.json (curated
NVDA/AAPL/JPM signals + analogues are preserved).

Calibrated ranges replicate phase16 demo_ranges for every ticker:
all-days rolling-5y (1825d) window quantiles as of 2026-12-24,
widened by the final online-conformal factors, median unchanged.
Verified against phase16 demo_calibrated_ranges for NVDA/AAPL/JPM.

Honesty: latest-filing signals for the 60 new tickers are
mock_keyword_pipeline (offline keyword stub, NOT Nebius), labelled
in every record; width effect untested, analogues not computed.
No network, no billing.
"""
from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from datetime import date
from pathlib import Path

FILES = Path(__file__).resolve().parents[2]
DATA = FILES / "baserate-data" / "output"
AS_OF = date(2026, 12, 24)
ROLLING_DAYS = 1825
HORIZONS = (1, 5, 20)
TAUS = (0.10, 0.25, 0.50, 0.75, 0.90)
MAX_SIGNALS = 4
MOCK_NOTE = ("Real EDGAR filing; signals from offline mock keyword "
             "pipeline (not Nebius AI Cloud), verbatim quotes, "
             "validator-gated. Width effect untested.")


def quantile(sorted_vals, q):
    if not sorted_vals:
        raise ValueError("empty quantile")
    pos = q * (len(sorted_vals) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return sorted_vals[int(pos)]
    return sorted_vals[lo] * (hi - pos) + sorted_vals[hi] * (pos - lo)


def widen(qs, adj50, adj80):
    """Phase16 apply_conformal: symmetric widen, median unchanged."""
    out = dict(qs)
    half80 = (qs[0.90] - qs[0.10]) / 2.0
    out[0.10] = qs[0.10] - adj80 * half80
    out[0.90] = qs[0.90] + adj80 * half80
    half50 = (qs[0.75] - qs[0.25]) / 2.0
    out[0.25] = qs[0.25] - adj50 * half50
    out[0.75] = qs[0.75] + adj50 * half50
    out[0.25] = min(out[0.25], out[0.50])
    out[0.75] = max(out[0.75], out[0.50])
    out[0.10] = min(out[0.10], out[0.25])
    out[0.90] = max(out[0.90], out[0.75])
    return out


def calibrated_ranges(prices, factors, by_horizon):
    """prices: {ticker: [(date, close)]} -> {ticker: {h: range dict}}"""
    out = {}
    for ticker, rows in prices.items():
        out[ticker] = {}
        for h in HORIZONS:
            outcomes = []
            for i in range(len(rows) - h):
                end = rows[i + h][0]
                if end <= AS_OF and (AS_OF - end).days <= ROLLING_DAYS:
                    outcomes.append(rows[i + h][1] / rows[i][1] - 1.0)
            outcomes.sort()
            qs = {t: quantile(outcomes, t) for t in TAUS}
            cal = widen(qs, factors[str(h)]["adj50"],
                        factors[str(h)]["adj80"])
            typical = quantile(sorted(abs(y) for y in outcomes), 0.50)
            out[ticker][h] = {
                "method": "alldays_rolling5y_conformal",
                "typical": round(typical * 100, 1),
                "middleHalf": [round(cal[0.25] * 100, 1),
                               round(cal[0.75] * 100, 1)],
                "range80": [round(cal[0.10] * 100, 1),
                            round(cal[0.90] * 100, 1)],
                "nWindows": len(outcomes),
                "backtestCoverage50":
                    by_horizon[str(h)]["coverage_50"],
                "backtestCoverage80":
                    by_horizon[str(h)]["coverage_80"],
                "_exact_pct": {str(t): round(cal[t] * 100, 2)
                               for t in TAUS},
                "_typical_exact_pct": round(typical * 100, 2),
            }
    return out


def load_prices():
    prices = defaultdict(list)
    with open(DATA / "phase15" / "prices_63.csv", newline="") as fh:
        for row in csv.DictReader(fh):
            prices[row["ticker"]].append(
                (date.fromisoformat(row["date"]),
                 float(row["adj_close"])))
    for t in prices:
        prices[t].sort()
    return dict(prices)


def latest_filings():
    rows = [json.loads(l) for l in
            (FILES / "baserate-extraction/output_phase17/latest63.jsonl")
            .read_text().splitlines() if l.strip()]
    return {r["ticker"]: r for r in rows}


def mock_signals(filing):
    """Up to MAX_SIGNALS validator-passed mock signals, category-deduped,
    MD&A before Risk Factors."""
    ledger = [json.loads(l) for l in
              (FILES / "baserate-extraction/output_phase17/ledger.jsonl")
              .read_text().splitlines() if l.strip()]
    by_ticker = defaultdict(list)
    for r in ledger:
        if r["status"] == "ok" and r.get("validator_valid"):
            by_ticker[r["ticker"]].append(r)
    out = {}
    for ticker, rows in by_ticker.items():
        rows.sort(key=lambda r: 0 if r["section"] == "MD&A" else 1)
        seen, signals = set(), []
        f = filing[ticker]
        for r in rows:
            for s in r["extraction"]["signals"]:
                if s["category"] in seen or len(signals) >= MAX_SIGNALS:
                    continue
                seen.add(s["category"])
                signals.append({
                    "accession": f["accession"],
                    "category": s["category"],
                    "citationNote": MOCK_NOTE,
                    "edgarUrl": edgar_index_url(f),
                    "extractionMethod": "mock_keyword_pipeline",
                    "filed": f["filing_date"],
                    "form": f["form"],
                    "quote": s["evidence_quote"],
                    "section": s["section"],
                    "summary": (f"Mock keyword signal ({s['category']}): "
                                f"filing excerpt discusses "
                                f"{s['category']} matters."),
                })
        out[ticker] = signals
    return out


def edgar_index_url(f):
    acc = f["accession"]
    return (f"https://www.sec.gov/Archives/edgar/data/{f['cik']}/"
            f"{acc.replace('-', '')}/{acc}-index.html")


def main():
    base = json.loads((DATA / "phase15/base_rates_63.json").read_text())
    cal = json.loads((DATA / "phase16/calibration_63.json").read_text())
    chosen = cal["chosen_variant"]
    assert chosen == "alldays_rolling5y_conformal", chosen
    factors = cal["final_calibration_factors"][chosen]
    by_h = cal["variants"][chosen]["by_horizon"]
    prices = load_prices()
    assert len(prices) == 63 and len(base["base_rates"]) == 63
    calibrated = calibrated_ranges(prices, factors, by_h)

    # Replication check vs phase16 published demo ranges (3 tickers).
    for ticker, horizons in cal["demo_calibrated_ranges"].items():
        for h, d in horizons.items():
            mine = calibrated[ticker][int(h)]
            assert mine["nWindows"] == d["n_windows"], (ticker, h)
            assert mine["_typical_exact_pct"] == \
                d["typical_abs_move_pct"], (ticker, h)
            assert mine["_exact_pct"] == d["calibrated_pct"], (ticker, h)
    print("calibrated replication vs phase16 NVDA/AAPL/JPM: exact")

    constituents = {}
    with open(DATA / "constituents.csv", newline="") as fh:
        for row in csv.DictReader(fh):
            constituents[row["ticker"]] = row
    filings = latest_filings()
    signals = mock_signals(filings)
    assert len(filings) == 63
    assert all(signals.get(t) for t in filings), \
        [t for t in filings if not signals.get(t)]

    existing = json.loads(
        (FILES / "baserate-repo/frontend/data.json").read_text())
    curated = {t: existing["tickers"][t]
               for t in ("NVDA", "AAPL", "JPM")}

    tickers = {}
    for ticker in sorted(base["base_rates"]):
        br = base["base_rates"][ticker]
        f = filings[ticker]
        ranges = []
        for h in HORIZONS:
            w = br["windows"][str(h)]
            c = {k: v for k, v in calibrated[ticker][h].items()
                 if not k.startswith("_")}
            ranges.append({
                "days": h,
                "typical": round(w["typical_abs_move"] * 100, 1),
                "p10": round(w["p10"] * 100, 1),
                "p25": round(w["p25"] * 100, 1),
                "p50": round(w["p50"] * 100, 1),
                "p75": round(w["p75"] * 100, 1),
                "p90": round(w["p90"] * 100, 1),
                "mean": round(w["mean"] * 100, 1),
                "stdev": round(w["stdev"] * 100, 1),
                "min": round(w["min"] * 100, 1),
                "max": round(w["max"] * 100, 1),
                "middleHalf": [round(w["p25"] * 100, 1),
                               round(w["p75"] * 100, 1)],
                "n": w["n"],
                "overlapping": True,
                "nNote": "n counts overlapping windows, not "
                         "independent observations.",
                "calibrated": c,
            })
        cal20 = calibrated[ticker][20]
        name = constituents.get(ticker, {}).get("name") or f.get("name")
        sector = constituents.get(ticker, {}).get("sector") \
            or f.get("sector")
        entry = {
            "ticker": ticker,
            "name": name,
            "sector": sector,
            "asOf": base["as_of"],
            "lastClose": br["last_close"],
            "priceRowsUsed": br["price_rows_used"],
            "priceFirstDate": br["first_date"],
            "priceLastDate": br["last_date"],
            "priceSource": existing["priceSource"],
            "ranges": ranges,
            "nDisclosure": "n counts overlapping windows, not "
                           "independent observations.",
            "filing": {
                "accession": f["accession"],
                "badge": f"{f['form']} · filed {f['filing_date']}",
                "cik": f["cik"],
                "citationNote": MOCK_NOTE,
                "edgarUrl": edgar_index_url(f),
                "extractionMethod": "mock_keyword_pipeline",
                "extractionNote": MOCK_NOTE,
                "filed": f["filing_date"],
                "periodEnd": f.get("report_date"),
                "type": f["form"],
            },
            "extractionMethod": "mock_keyword_pipeline",
            "signals": signals[ticker],
            "sampleSignals": False,
            "filingSignal": "insufficient_evidence",
            "filingVerdict": "Not width-tested yet",
            "widthTested": False,
            "analogues": [],
            "analogueMeta": {
                "status": "insufficient_evidence",
                "method": "not_computed_phase17",
                "methodNote": "Analogues not computed yet for this "
                              "ticker in the 63-ticker demo; filing "
                              "width effect untested.",
                "n": 0, "nEff": 0, "primaryHorizon": 20,
                "verdict": "insufficient_evidence",
            },
            "analogueSummary":
                f"Analogues not computed yet for {ticker} in this "
                f"63-ticker demo — not by filing content, and no "
                f"width claim is made until the analogue width "
                f"test passes.",
            "verdict":
                f"{name} usually moves about "
                f"{calibrated[ticker][1]['typical']:.1f}% in a day and "
                f"{cal20['typical']:.1f}% in a month (typical = median "
                f"|move|, rolling 5y; calibrated middle half of months "
                f"{cal20['middleHalf'][0]:+.1f}% to "
                f"{cal20['middleHalf'][1]:+.1f}% (filing-event backtest "
                f"covered {by_h['20']['coverage_50']:.0%} at nominal "
                f"50%), so the range is not symmetric around zero). "
                f"Latest-filing width effect not tested yet for "
                f"{ticker}.",
        }
        if ticker in curated:
            old = curated[ticker]
            # Preserve curated signals/analogues/verdict wording core;
            # ranges + filing stay phase17-fresh (same accession).
            assert old["filing"]["accession"] == f["accession"], ticker
            entry.update({
                "name": old["name"],
                "filing": old["filing"],
                "extractionMethod": old["extractionMethod"],
                "signals": old["signals"],
                "filingSignal": old["filingSignal"],
                "filingVerdict": old["filingVerdict"],
                "widthTested": old["widthTested"],
                "analogues": old["analogues"],
                "analogueMeta": old["analogueMeta"],
                "analogueSummary": old["analogueSummary"],
            })
            entry["verdict"] = entry["verdict"].replace(
                f"Latest-filing width effect not tested yet for "
                f"{ticker}.",
                "Similar past filings show no clear change in how "
                "much it moves.")
        tickers[ticker] = entry

    overall = cal["variants"][chosen]["overall"]
    data = {
        "asOf": base["as_of"],
        "disclaimer": "Historical ranges, not a forecast. "
                      "Not financial advice.",
        "priceSource": existing["priceSource"],
        "tickerCount": len(tickers),
        "coverageNote": "63-ticker demo subset of the S&P 500 "
                        "(current-constituent snapshot: survivorship "
                        "bias). Full version targets all S&P 500.",
        "extractionNote": "Latest-filing signals are mock extraction "
                          "(offline keyword pipeline/pilot, not Nebius "
                          "AI Cloud) with verbatim EDGAR quotes. "
                          "Nebius extraction planned after Jan-3 proof.",
        "calibrationNote": existing["calibrationNote"],
        "calibrationMethod": chosen,
        "calibrationBacktest": {
            "nTickers": cal["n_tickers"],
            "nEvaluated": cal["n_evaluated"],
            "coverage50": overall["coverage_50"],
            "coverage80": overall["coverage_80"],
        },
        "tickers": tickers,
    }
    for rel in ("baserate-repo/frontend/data.json",
                "baserate-end-product/frontend/data.json"):
        path = FILES / rel
        path.write_text(json.dumps(data, indent=2) + "\n")
        print("wrote", rel, len(tickers), "tickers,",
              path.stat().st_size, "bytes")
    n_sig = sum(len(t["signals"]) for t in tickers.values())
    print(f"signals shown: {n_sig} "
          f"(curated pilot 12 + mock pipeline {n_sig - 12})")


if __name__ == "__main__":
    main()
