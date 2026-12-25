#!/usr/bin/env python3
"""BaseRate phase 18: form+vol filing-event analogues for all 63 tickers.

For each demo ticker, query = its latest filing shown in the demo;
pool = that ticker's prior non-amendment 10-K/10-Q filings only
(no cross-ticker padding: without content matching, peer padding
would fake evidence). Matching is filing form + trailing-vol
percentile via the analogue engine -- NOT filing content/signals
(mock extraction is not used here; phase 17 showed keyword
categories do not discriminate).

Leakage rules (phase-15 strict):
  * Anchor = last close whose 16:00 America/New_York close time is
    STRICTLY BEFORE the filing's EDGAR available_at (DST-correct).
  * An analogue event is usable only if its 20d outcome_end is on/
    before the query anchor date, so every outcome was realised
    before the query filing became public.
  * Vol percentile: trailing-20d vol at anchor vs prior vols only.
  * Width denominator ("typical") is point-in-time at the query
    anchor: median |h-day move| over rolling-5y (1825d) windows
    ending on/before the anchor -- the same window family as the
    phase-16 calibrated demo ranges, but no post-query prices.

Width verdict (primary horizon 20d, also reported 1/5d):
  ratio = weighted median of |analogue outcome| normalised by that
  event's own PIT typical (era-vol correction: a 2017 filing outcome
  is compared with 2017 typical moves, not 2026 typical moves --
  otherwise calm-era pools fake a "narrower" verdict).
  Log-shrinkage toward 1 with k=20 on effective n
  (shrunk = exp(log(ratio) * n_eff/(n_eff+20))) -- thin pools
  cannot produce extreme claims. Verdict wider/narrower only if
  status ok (n_eff >= 15), shrunk ratio passes the engine
  thresholds (>=1.15 / <=0.87) AND the bootstrap CI of the raw
  ratio excludes 1. Otherwise no_clear_change / exploratory /
  insufficient_cases, and widthTested is True only for status ok.
  Headline calibrated ranges are NOT rescaled on a null; the
  analogue-implied scale is recorded in analogueMeta only, and
  applied (in meta) only where a horizon verdict actually passes.

Offline, stdlib. No card/billing/push.
Usage: python3 phase18_analogues63.py run
Outputs: baserate-data/output/phase18/analogues_63.json and both
frontend data.json copies updated identically.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import random
import re
import statistics
import sys
from collections import Counter
from datetime import date, datetime, time as dtime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
FILES = HERE.parent
for _p in (FILES / "baserate-analogues", HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
try:
    from analogues import find_analogues, weighted_percentile  # eval layout
except ImportError:  # repo package layout
    from baserate.analogues import find_analogues, weighted_percentile  # type: ignore

DATA = FILES / "baserate-data" / "output"
HORIZONS = (1, 5, 20)
VOL_WINDOW = 20
MIN_PRIOR_VOL_OBS = 60
ROLLING_DAYS = 1825
SHRINKAGE_K = 20.0
WIDER_RATIO = 1.15
NARROWER_RATIO = 0.87
METHOD = "filing_event_form_vol_phase18"
METHOD_NOTE = ("Matching is by same ticker, filing form and volatility "
               "regime only -- not by filing content/signals. Mock "
               "extracted signals are not used for matching.")
ET = ZoneInfo("America/New_York")
CHIPS = {
    "wider": "Moves were bigger in similar times",
    "narrower": "Moves were smaller in similar times",
    "no_clear_change": "No clear change",
    "exploratory": "Similar cases: exploratory only",
    "insufficient_cases": "Not enough similar cases",
}


# --------------------------------------------------------------------------- #
# Point-in-time primitives
# --------------------------------------------------------------------------- #
def parse_available(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def close_time(d: date) -> datetime:
    """16:00 ET close as aware UTC datetime (DST-correct)."""
    return datetime.combine(d, dtime(16, 0), tzinfo=ET).astimezone(timezone.utc)


def anchor_index(dates, available_at: datetime) -> int:
    """Last index whose close is strictly before available_at; -1 if none."""
    et_date = available_at.astimezone(ET).date()
    idx = bisect.bisect_right(dates, et_date) - 1
    while idx >= 0 and close_time(dates[idx]) >= available_at:
        idx -= 1
    return idx


def trailing_vols(closes):
    returns = [None] + [closes[i] / closes[i - 1] - 1.0
                        for i in range(1, len(closes))]
    vols = []
    for i in range(len(closes)):
        w = returns[i - VOL_WINDOW + 1:i + 1] if i >= VOL_WINDOW else []
        vols.append(statistics.stdev(w)
                    if len(w) == VOL_WINDOW and None not in w else None)
    return vols


def vol_percentile(vols, idx):
    if idx is None or idx < 0 or vols[idx] is None:
        return None
    prior = [v for v in vols[:idx] if v is not None]
    if len(prior) < MIN_PRIOR_VOL_OBS:
        return None
    return round(100.0 * sum(1 for v in prior if v <= vols[idx]) / len(prior), 2)


def rolling_typical(prices, anchor_idx, horizon, rolling_days=ROLLING_DAYS):
    """Median |h-day move|, windows ending <= anchor date within rolling
    window. Uses no price after the anchor. None if no windows."""
    anchor_date = prices[anchor_idx][0]
    vals = []
    for i in range(anchor_idx - horizon + 1):
        end = prices[i + horizon][0]
        if end <= anchor_date and (anchor_date - end).days <= rolling_days:
            vals.append(abs(prices[i + horizon][1] / prices[i][1] - 1.0))
    return statistics.median(vals) if vals else None


def shrink_ratio(ratio, n_eff, k=SHRINKAGE_K):
    if ratio is None or ratio <= 0 or not n_eff:
        return None
    return math.exp(math.log(ratio) * n_eff / (n_eff + k))


def verdict_for(status, shrunk, ci):
    if status != "ok":
        return status  # exploratory | insufficient_cases
    if shrunk is None or not ci:
        return "no_clear_change"
    if shrunk >= WIDER_RATIO and ci[0] > 1.0:
        return "wider"
    if shrunk <= NARROWER_RATIO and ci[1] < 1.0:
        return "narrower"
    return "no_clear_change"


# --------------------------------------------------------------------------- #
# Per-ticker analogues
# --------------------------------------------------------------------------- #
def build_ticker(ticker, filings, prices, sector="", query_accession=None):
    """filings: this ticker's rows; prices: [(date, close)] sorted."""
    rows = [f for f in filings if not f.get("is_amendment")]
    rows.sort(key=lambda r: r["available_at"])
    if query_accession:
        query_f = next((f for f in rows if f["accession"] == query_accession), None)
        if query_f is None:
            raise ValueError(f"{ticker}: query accession {query_accession} not in filings")
    else:
        query_f = rows[-1]
    dates = [d for d, _ in prices]
    closes = [c for _, c in prices]
    vols = trailing_vols(closes)
    q_avail = parse_available(query_f["available_at"])
    q_idx = anchor_index(dates, q_avail)
    if q_idx < 0:
        raise ValueError(f"{ticker}: no close before query available_at")
    q_anchor = dates[q_idx]
    query = {
        "ticker": ticker, "sector": sector, "filing_type": query_f["form"],
        "filed_at": query_f["filing_date"][:10],
        "accession": query_f["accession"],
        "vol_percentile": vol_percentile(vols, q_idx), "signals": [],
    }
    events, excluded = [], Counter()
    for f in rows:
        if f["accession"] == query_f["accession"]:
            continue
        avail = parse_available(f["available_at"])
        if avail >= q_avail:
            excluded["not_before_query"] += 1
            continue
        idx = anchor_index(dates, avail)
        if idx < 0:
            excluded["no_close_before_available_at"] += 1
            continue
        if idx + max(HORIZONS) >= len(closes):
            excluded["outcome_beyond_price_history"] += 1
            continue
        outcome_end = dates[idx + max(HORIZONS)]
        if outcome_end > q_anchor:
            excluded["outcome_not_realised_by_query_anchor"] += 1
            continue
        events.append({
            "ticker": ticker, "sector": sector, "filing_type": f["form"],
            "filed_at": f["filing_date"][:10], "accession": f["accession"],
            "vol_percentile": vol_percentile(vols, idx), "signals": [],
            "outcomes": {str(h): closes[idx + h] / closes[idx] - 1.0
                         for h in HORIZONS},
            "outcome_end": outcome_end.isoformat(),
            "_typical": {str(h): rolling_typical(prices, idx, h)
                         for h in HORIZONS},
        })
    typicals = {h: rolling_typical(prices, q_idx, h) for h in HORIZONS}
    unconditional = {str(h): {"typical_abs_move": typicals[h]}
                     for h in HORIZONS if typicals[h]}
    # as_of = query anchor: engine re-checks filed/outcome guards PIT.
    typical_by_acc = {e["accession"]: e.pop("_typical") for e in events}
    result = find_analogues(query, events, unconditional, as_of=q_anchor)
    status = result["status"]
    horizons = {}
    for h in HORIZONS:
        s = result["horizons"].get(str(h)) or {}
        # Era-normalised ratio + bootstrap (engine ratio vs query typical
        # is era-biased; see docstring).
        norm = [(abs(c["outcomes"][str(h)]) / typical_by_acc[c["accession"]][str(h)],
                 c["weight"]) for c in result["cases"]
                if typical_by_acc.get(c["accession"], {}).get(str(h))]
        if norm:
            ratio = round(weighted_percentile(
                [v for v, _ in norm], [w for _, w in norm], 50), 4)
            ci = None
            if len(norm) >= 5:
                rng = random.Random(42 + h)
                boots = []
                for _ in range(500):
                    idxs = [rng.randrange(len(norm)) for _ in norm]
                    boots.append(weighted_percentile(
                        [norm[i][0] for i in idxs],
                        [norm[i][1] for i in idxs], 50))
                boots.sort()
                ci = [round(boots[int(0.025 * len(boots))], 4),
                      round(boots[min(len(boots) - 1,
                                      int(0.975 * len(boots)))], 4)]
        else:
            ratio, ci = None, None
        shrunk = shrink_ratio(ratio, s.get("n_eff") or result["n_eff"])
        v = verdict_for(status, shrunk, ci)
        horizons[str(h)] = {
            "n": s.get("n"), "nEff": s.get("n_eff"),
            "medianAbsMovePct": (round(s["median_abs_move"] * 100, 2)
                                 if s.get("median_abs_move") is not None else None),
            "typicalPct": (round(typicals[h] * 100, 2) if typicals[h] else None),
            "widthRatio": ratio, "widthRatioCi": ci,
            "shrunkRatio": round(shrunk, 4) if shrunk else None,
            "verdict": v,
            # Scale recorded for transparency; 1.0 unless verdict passes,
            # so a null never rescales the calibrated headline range.
            "appliedScale": (round(shrunk, 4)
                             if v in ("wider", "narrower") and shrunk else 1.0),
        }
    primary = horizons["20"]
    verdict = primary["verdict"]
    cases = result["cases"]
    form_counts = Counter("same_form" if c["filing_type"] == query_f["form"]
                          else "other_form" for c in cases)
    cards = [{
        "accession": c["accession"], "ticker": ticker,
        "date": datetime.strptime(c["filed_at"], "%Y-%m-%d").strftime("%b %Y"),
        "filed": c["filed_at"], "form": c["filing_type"],
        "label": f"{c['filing_type']} · " + "; ".join(c["reasons"]),
        "reasons": c["reasons"], "tier": c["tier"],
        "distance": c["distance"], "signals": [],
        "outcome20": round(c["outcomes"]["20"] * 100, 1),
        "typical": primary["typicalPct"],
    } for c in cases[:6]]
    meta = {
        "status": status, "verdict": verdict, "method": METHOD,
        "methodNote": METHOD_NOTE,
        "n": result["n"], "nEff": result["n_eff"],
        "primaryHorizon": 20,
        "composition": result["composition"],
        "formComposition": dict(form_counts),
        "distinctDates": result["distinct_dates"],
        "distinctTickers": result["distinct_tickers"],
        "medianAbsMove": primary["medianAbsMovePct"],
        "typical": primary["typicalPct"],
        "widthRatio": primary["widthRatio"],
        "widthRatioCi": primary["widthRatioCi"],
        "shrunkRatio": primary["shrunkRatio"],
        "appliedScale": primary["appliedScale"],
        "horizons": horizons,
        "query": {"accession": query_f["accession"], "form": query_f["form"],
                  "filed": query_f["filing_date"][:10],
                  "availableAt": query_f["available_at"],
                  "anchorDate": q_anchor.isoformat(),
                  "volPercentile": query["vol_percentile"]},
        "eventPool": {"sameTickerOnly": True,
                      "priorFilingsConsidered": len(rows) - 1,
                      "eventsUsable": len(events),
                      "eventsExcluded": dict(excluded)},
        "signalMatching": result["signal_matching"]["mode"],
    }
    return {"ticker": ticker, "status": status, "verdict": verdict,
            "widthTested": status == "ok", "cards": cards, "meta": meta}


def summary_text(ticker, built):
    m, p = built["meta"], built["meta"]["horizons"]["20"]
    base = (f"Matched {m['n']} prior {ticker} filings by filing form and "
            f"volatility regime only — not by filing content. ")
    if p["widthRatio"] is None:
        return base + ("Too few usable cases for a width ratio; no width "
                       "claim is made.")
    ci = p["widthRatioCi"]
    ci_txt = f" (95% CI {ci[0]:.2f}–{ci[1]:.2f})" if ci else ""
    txt = (base + f"Median |20-day move| after those filings was "
           f"{p['medianAbsMovePct']:.1f}% vs a typical {p['typicalPct']:.1f}% "
           f"(era-normalised ratio {p['widthRatio']:.2f}{ci_txt}, "
           f"shrunk {p['shrunkRatio']:.2f}, "
           f"effective n={m['nEff']:.0f}). ")
    if built["verdict"] == "wider":
        txt += "Similar times moved more than usual."
    elif built["verdict"] == "narrower":
        txt += "Similar times moved less than usual."
    elif built["status"] == "ok":
        txt += "No clear change in how much it moves."
    elif built["status"] == "exploratory":
        txt += "Exploratory only — too few effective cases for a verdict."
    else:
        txt += "Not enough similar cases for a verdict."
    return txt


# --------------------------------------------------------------------------- #
# Demo update
# --------------------------------------------------------------------------- #
def load_prices(path):
    prices = {}
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            prices.setdefault(row["ticker"], []).append(
                (date.fromisoformat(row["date"]), float(row["adj_close"])))
    for rows in prices.values():
        rows.sort()
    return prices


def _replace_width_note(text, built):
    if not text:
        return text
    if built["widthTested"]:
        note = ("Width tested with form+volatility analogues "
                "(not filing content).")
    else:
        note = ("Width test inconclusive: not enough analogue cases "
                "for a verdict.")
    return re.sub(r"Width effect untested\.|Width tested[^.]*\.|"
                  r"Width test inconclusive[^.]*\.", note, text)


def update_demo(data, built_by_ticker):
    counts = Counter()
    for sym, t in data["tickers"].items():
        b = built_by_ticker[sym]
        counts[b["status"]] += 1
        counts[f"verdict:{b['verdict']}"] += 1
        t["analogues"] = b["cards"]
        t["analogueMeta"] = b["meta"]
        t["analogueSummary"] = summary_text(sym, b)
        t["filingVerdict"] = CHIPS[b["verdict"]]
        t["widthTested"] = b["widthTested"]
        t["filingSignal"] = b["verdict"]
        for key in ("citationNote", "extractionNote"):
            if t.get("filing", {}).get(key):
                t["filing"][key] = _replace_width_note(t["filing"][key], b)
        for s in t.get("signals", []):
            if s.get("citationNote"):
                s["citationNote"] = _replace_width_note(s["citationNote"], b)
        # Replace the trailing width sentence in the headline verdict.
        v = re.sub(r"\s*(Latest-filing width effect not tested yet for \S+\.|"
                   r"Similar past filings show[^.]*\.|"
                   r"Similar times[^.]*\.|No clear change[^.]*\.|"
                   r"Not enough similar cases[^.]*\.|"
                   r"Exploratory only[^.]*\.)\s*$", "", t["verdict"])
        tail = {
            "wider": "Similar past filings moved more than usual.",
            "narrower": "Similar past filings moved less than usual.",
            "no_clear_change": "Similar past filings show no clear change "
                               "in how much it moves.",
            "exploratory": "Similar cases are exploratory only — no width verdict yet.",
            "insufficient_cases": "Not enough similar cases for a width verdict.",
        }[b["verdict"]]
        t["verdict"] = v.rstrip() + " " + tail
    data["analogueMethod"] = METHOD
    data["analogueNote"] = (
        "Analogues match prior same-ticker filings by form and volatility "
        "regime only, not by filing content. Width verdicts use shrunk "
        "ratios with bootstrap CIs; widthTested is true only with enough "
        "effective cases. Calibrated headline ranges are not rescaled on "
        "a null result.")
    data["analogueCounts"] = dict(counts)
    return counts


def cmd_run():
    filings = [json.loads(l) for l in
               (DATA / "phase14/filings_expanded.jsonl").read_text().splitlines()
               if l.strip()]
    by_ticker = {}
    for f in filings:
        by_ticker.setdefault(f["ticker"], []).append(f)
    prices = load_prices(DATA / "phase15/prices_63.csv")
    demo_paths = [FILES / "baserate-repo/frontend/data.json",
                  FILES / "baserate-end-product/frontend/data.json"]
    data = json.loads(demo_paths[0].read_text())
    assert len(data["tickers"]) == 63 and len(prices) == 63
    built = {}
    for sym in sorted(data["tickers"]):
        t = data["tickers"][sym]
        built[sym] = build_ticker(sym, by_ticker[sym], prices[sym],
                                  sector=t.get("sector", ""),
                                  query_accession=t["filing"]["accession"])
        m = built[sym]["meta"]
        print(f"{sym}: {built[sym]['status']} {built[sym]['verdict']} "
              f"n={m['n']} nEff={m['nEff']} ratio={m['widthRatio']} "
              f"shrunk={m['shrunkRatio']} CI={m['widthRatioCi']}")
    counts = update_demo(data, built)
    out = DATA / "phase18"
    out.mkdir(parents=True, exist_ok=True)
    (out / "analogues_63.json").write_text(json.dumps({
        "phase": 18, "method": METHOD, "method_note": METHOD_NOTE,
        "counts": dict(counts),
        "caveats": [
            "form+vol matching only; mock content signals not used",
            "same-ticker pool only; thin histories stay insufficient",
            "Yahoo prices unofficial, licence pending; survivorship snapshot",
            "bootstrap CI is over analogue cases, overlapping 20d windows",
        ],
        "tickers": {s: {"status": b["status"], "verdict": b["verdict"],
                        "widthTested": b["widthTested"], "meta": b["meta"]}
                    for s, b in sorted(built.items())},
    }, indent=2) + "\n")
    for path in demo_paths:
        path.write_text(json.dumps(data, indent=2) + "\n")
        print("wrote", path.relative_to(FILES), path.stat().st_size, "bytes")
    print("counts:", dict(counts))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("cmd", choices=["run"])
    p.parse_args(argv)
    return cmd_run()


if __name__ == "__main__":
    raise SystemExit(main())
