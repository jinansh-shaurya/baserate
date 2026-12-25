#!/usr/bin/env python3
"""Post-phase20: scale demo 63 -> 503 tickers, calibrated ranges.

Preserves the 63 rich entries (mock signals, analogues, 8-K tier)
exactly. New tickers get: raw base-rate ranges (phase19, 503/503),
calibrated rolling-5y conformal ranges replicating phase16/17 method
(factors from 63-ticker backtest -- labelled as such, NOT re-fit on
503), latest periodic filing metadata (no signals extracted yet,
honest), and form+vol analogues for a resumable chunk
(--analogue-chunk N, default 120 new tickers per run; rerun to extend).

Inputs are local caches (not committed): phase19 price_cache +
base_rates_progress + filings_progress, phase16 calibration_63,
constituents.csv. No network, no billing, no push.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = HERE.parents[1]
DATA = FILES / "baserate-data" / "output"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FILES / "baserate-eval"))
from build_demo_63 import calibrated_ranges, HORIZONS  # noqa: E402
import phase18_analogues63 as ana  # noqa: E402

AS_OF = "2026-12-24"
NO_EXTRACT_NOTE = ("Latest filing metadata only -- no signals extracted "
                   "yet for this ticker (extraction planned on Nebius "
                   "AI Cloud after Jan-3 proof). Width effect untested.")


def load_prices_503(tickers):
    prices = {}
    for t in tickers:
        raw = json.loads((DATA / "phase19/price_cache" / f"{t}.json")
                         .read_text())
        res = raw["chart"]["result"][0]
        ts = res["timestamp"]
        adj = res["indicators"]["adjclose"][0]["adjclose"]
        rows = [(datetime.fromtimestamp(x, timezone.utc).date(), float(c))
                for x, c in zip(ts, adj) if c is not None]
        rows = sorted({d: c for d, c in rows}.items())
        prices[t] = rows
    return prices


def latest_filings():
    by = defaultdict(list)
    for line in (DATA / "phase19/filings_progress.jsonl").read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            by[r["ticker"]].append(r)
    latest = {}
    for t, rows in by.items():
        cand = [r for r in rows if not r["is_amendment"]
                and r["filing_date"] <= AS_OF]
        if cand:
            latest[t] = max(cand, key=lambda r: (r["filing_date"],
                                                 r["available_at"]))
    return by, latest


def edgar_url(f):
    acc = f["accession"]
    return (f"https://www.sec.gov/Archives/edgar/data/{f['cik']}/"
            f"{acc.replace('-', '')}/{acc}-index.html")


def new_entry(ticker, br, cal, cons, filing, price_source, by_h):
    ranges = []
    for h in HORIZONS:
        w = br["windows"][str(h)]
        c = {k: v for k, v in cal[h].items() if not k.startswith("_")}
        ranges.append({
            "days": h,
            "typical": round(w["typical_abs_move"] * 100, 1),
            "p10": round(w["p10"] * 100, 1), "p25": round(w["p25"] * 100, 1),
            "p50": round(w["p50"] * 100, 1), "p75": round(w["p75"] * 100, 1),
            "p90": round(w["p90"] * 100, 1), "mean": round(w["mean"] * 100, 1),
            "stdev": round(w["stdev"] * 100, 1),
            "min": round(w["min"] * 100, 1), "max": round(w["max"] * 100, 1),
            "middleHalf": [round(w["p25"] * 100, 1), round(w["p75"] * 100, 1)],
            "n": w["n"], "overlapping": True,
            "nNote": "n counts overlapping windows, not independent observations.",
            "calibrated": c,
        })
    name = cons.get("name") or ticker
    cal1, cal20 = cal[1], cal[20]
    entry = {
        "ticker": ticker, "name": name, "sector": cons.get("sector", ""),
        "asOf": AS_OF, "lastClose": br["last_close"],
        "priceRowsUsed": br["price_rows_used"],
        "priceFirstDate": br["first_date"], "priceLastDate": br["last_date"],
        "priceSource": price_source, "ranges": ranges,
        "nDisclosure": "n counts overlapping windows, not independent observations.",
        "extractionMethod": "none_yet", "signals": [], "sampleSignals": False,
        "filingSignal": "insufficient_evidence",
        "filingVerdict": "Not width-tested yet", "widthTested": False,
        "analogues": [],
        "analogueMeta": {
            "status": "not_computed_yet", "method": "not_computed_post_phase20",
            "methodNote": "Analogues not computed yet for this ticker in the "
                          "503-ticker demo; filing width effect untested.",
            "n": 0, "nEff": 0, "primaryHorizon": 20,
            "verdict": "insufficient_evidence",
        },
        "analogueSummary": (f"Analogues not computed yet for {ticker} in this "
                            "503-ticker demo — not by filing content, and no "
                            "width claim is made until the analogue width "
                            "test passes."),
        "verdict": (f"{name} usually moves about {cal1['typical']:.1f}% in a "
                    f"day and {cal20['typical']:.1f}% in a month (typical = "
                    f"median |move|, rolling 5y; calibrated middle half of "
                    f"months {cal20['middleHalf'][0]:+.1f}% to "
                    f"{cal20['middleHalf'][1]:+.1f}% (63-ticker filing-event "
                    f"backtest covered {by_h['20']['coverage_50']:.0%} at "
                    f"nominal 50%), so the range is not symmetric around "
                    f"zero). Latest-filing width effect not tested yet for "
                    f"{ticker}."),
    }
    if filing:
        entry["filing"] = {
            "accession": filing["accession"],
            "badge": f"{filing['form']} · filed {filing['filing_date']}",
            "cik": filing["cik"], "citationNote": NO_EXTRACT_NOTE,
            "edgarUrl": edgar_url(filing), "extractionMethod": "none_yet",
            "extractionNote": NO_EXTRACT_NOTE, "filed": filing["filing_date"],
            "periodEnd": filing.get("report_date"), "type": filing["form"],
        }
    return entry


def apply_analogues(entry, built):
    entry["analogues"] = built["cards"]
    entry["analogueMeta"] = built["meta"]
    entry["analogueSummary"] = ana.summary_text(entry["ticker"], built)
    entry["filingVerdict"] = ana.CHIPS[built["verdict"]]
    entry["widthTested"] = built["widthTested"]
    entry["filingSignal"] = built["verdict"]
    tail = {
        "wider": "Similar past filings moved more than usual.",
        "narrower": "Similar past filings moved less than usual.",
        "no_clear_change": "Similar past filings show no clear change in how much it moves.",
        "exploratory": "Similar cases are exploratory only — no width verdict yet.",
        "insufficient_cases": "Not enough similar cases for a width verdict.",
    }[built["verdict"]]
    v = entry["verdict"]
    marker = "Latest-filing width effect not tested yet for"
    if marker in v:
        v = v[:v.index(marker)].rstrip()
    entry["verdict"] = v + " " + tail


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--analogue-chunk", type=int, default=120)
    args = p.parse_args(argv)

    demo_paths = [FILES / "baserate-repo/frontend/data.json",
                  FILES / "baserate-end-product/frontend/data.json"]
    data = json.loads(demo_paths[0].read_text())
    existing = data["tickers"]
    base = json.loads((DATA / "phase19/base_rates_progress.json").read_text())
    assert base["tickers"] == 503 and len(base["base_rates"]) == 503
    cal_doc = json.loads((DATA / "phase16/calibration_63.json").read_text())
    chosen = cal_doc["chosen_variant"]
    factors = cal_doc["final_calibration_factors"][chosen]
    by_h = cal_doc["variants"][chosen]["by_horizon"]

    cons = {}
    with open(DATA / "constituents.csv", newline="") as fh:
        for row in csv.DictReader(fh):
            cons[row["ticker"]] = row
    assert len(cons) == 503, len(cons)

    filings_by, latest = latest_filings()
    # Resumable: rich 63 are extraction-bearing; the other 440 stay "new"
    # even after a previous 503 run wrote them into data.json.
    rich = {t for t, e in existing.items()
            if e.get("extractionMethod") != "none_yet"}
    new_tickers = sorted(set(base["base_rates"]) - rich)
    prices = load_prices_503(new_tickers)
    calibrated = calibrated_ranges(prices, factors, by_h)

    tickers = {t: existing[t] for t in rich}
    for t in new_tickers:
        tickers[t] = new_entry(t, base["base_rates"][t], calibrated[t],
                               cons.get(t, {}), latest.get(t),
                               data["priceSource"], by_h)
        prev = existing.get(t, {})
        if prev.get("analogueMeta", {}).get("method") == ana.METHOD:
            for k in ("analogues", "analogueMeta", "analogueSummary",
                      "filingVerdict", "widthTested", "filingSignal",
                      "verdict"):
                tickers[t][k] = prev[k]
    assert len(tickers) == 503

    # Analogues chunk: resumable -- skip tickers already phase18-computed.
    todo = [t for t in new_tickers
            if tickers[t]["analogueMeta"].get("method") != ana.METHOD]
    chunk = todo[:args.analogue_chunk]
    built = {}
    for t in chunk:
        if t not in latest:
            continue
        built[t] = ana.build_ticker(t, filings_by[t], prices[t],
                                    sector=tickers[t].get("sector", ""),
                                    query_accession=latest[t]["accession"])
        apply_analogues(tickers[t], built[t])
    print(f"analogues chunk: {len(built)} computed, "
          f"{len(todo) - len(chunk)} new tickers remaining")

    counts = Counter()
    for t in tickers.values():
        m = t["analogueMeta"]
        counts[m["status"]] += 1
        counts[f"verdict:{m['verdict']}"] += 1
    data["tickers"] = {t: tickers[t] for t in sorted(tickers)}
    data["tickerCount"] = 503
    data["coverageNote"] = (
        "All 503 S&P 500 tickers (current-constituent snapshot: survivorship "
        "bias). Calibrated ranges for all 503; filing signals/8-K tier for "
        "the original 63, latest-filing metadata only for the other 440 "
        "until Nebius extraction.")
    data["extractionNote"] = (
        "63 tickers: mock extraction (offline keyword pipeline/pilot, not "
        "Nebius AI Cloud) with verbatim EDGAR quotes. 440 tickers: latest "
        "filing metadata only, no signals extracted yet. Nebius extraction "
        "planned after Jan-3 proof.")
    data["calibrationNote"] = (
        "Calibrated ranges: alldays_rolling5y_conformal (all-days rolling-5y "
        "quantiles + online conformal widening, leakage-purged; factors fit "
        "on the 63-ticker backtest and applied unchanged to all 503 -- not "
        "re-fit at 503 scale). Filing-event backtest on 63 tickers: 80% "
        "range covered 78.4%, middle half covered 47.8% (nominal 80%/50% -- "
        "still slightly under, h1 weakest). Raw p25-p75 are unconditional "
        "historical quantiles, not filing-event predictions. Historical "
        "ranges, not a forecast. Not financial advice.")
    data["analogueCounts"] = dict(counts)
    data["analogueNote"] = (
        "Analogues match prior same-ticker filings by form and volatility "
        "regime only, not by filing content. Computed for the original 63 "
        f"plus {503 - len(rich) - counts['not_computed_yet']} of the other "
        f"440 ({len(built)} this run)"
        + ("; no tickers remain not_computed_yet. " if not counts["not_computed_yet"]
           else "; remaining tickers labelled not_computed_yet with no "
                "width claim. ")
        + "Width "
        "verdicts use shrunk ratios with bootstrap CIs; widthTested is true "
        "only with enough effective cases. Calibrated headline ranges are "
        "not rescaled on a null result.")
    for path in demo_paths:
        path.write_text(json.dumps(data, indent=2) + "\n")
        print("wrote", path.relative_to(FILES), path.stat().st_size, "bytes")
    out = DATA / "phase21"
    out.mkdir(parents=True, exist_ok=True)
    (out / "demo503_summary.json").write_text(json.dumps({
        "phase": "post20-demo503", "tickers": 503, "rich63": len(rich),
        "new440": len(new_tickers), "analogue_chunk_this_run": len(built),
        "analogue_remaining_new": len(todo) - len(chunk),
        "analogue_counts_all": dict(counts),
        "calibration": "phase16 factors (63-fit) applied to 503, not refit",
        "caveats": ["survivorship snapshot", "Yahoo licence pending",
                    "440 tickers no extraction/8-K yet",
                    "short-history tickers have thinner rolling windows"],
    }, indent=2) + "\n")
    print("counts:", dict(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
