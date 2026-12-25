#!/usr/bin/env python3
"""BaseRate phase 15: prices/base-rates for the 63 phase-14 tickers + A/B eval.

Prices: Yahoo Finance chart API adjusted close (same unofficial source as
the existing NVDA/AAPL/JPM prices_yahoo.csv; Stooq is bot-checked from
here). Licence/terms check still pending -- do not present as licensed
data. Fetched politely (<=2 req/s, resumable per-ticker cache, stop on
429/403). No card, no billing, no push.

Events: phase-14 filings_expanded.jsonl (2,667 filings, 63 tickers).
Amendments excluded (re-disclosure must not double-count).

Leakage rules (the point of this phase):
  * Anchor = last trading-day close whose 16:00 America/New_York close
    time is STRICTLY BEFORE the filing's EDGAR available_at timestamp.
    Filed after close -> anchor is filing day, outcome is the following
    h trading days. Filed intraday -> anchor is prior close, outcome
    includes the filing-day move (not yet known at filing time).
    Never anchor on a close that was not yet public at available_at.
  * outcome_h = adj_close[anchor+h]/adj_close[anchor]-1, outcome_end =
    anchor+h trading day (explicit ordinal for the harness purge:
    a training obs is usable only if outcome_end < test anchor date).
  * Regime = trailing-20d vol tercile vs the ticker's own prior vol
    observations strictly before the anchor (>=60 prior else "unknown").
  * Signal (tier B) = filing form 10-K vs 10-Q -- a PROXY. Extracted
    content signals are mock_keyword_pipeline only so far; this eval
    does not test extracted-signal matching. Tier C = form + regime,
    reported secondary; the Jan-17 gate identity is unchanged.

Base rates: per-ticker 1/5/20d distributions as of the last price date
<= 2026-12-24, point-in-time (windows fully realised by as_of), using
baserate-quant/base_rates.py logic.

Usage:
  python3 phase15_prices_ab.py fetch   # network, resumable cache
  python3 phase15_prices_ab.py run     # offline from cache -> outputs
Outputs (baserate-data/output/phase15/):
  prices_63.csv (local cache, do not commit), base_rates_63.json,
  ab_eval_63.json, price_manifest.json
"""
from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime, time as dtime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from .eval_harness import Observation, evaluate
    from .base_rates import PriceRow, base_rates
except ImportError:  # direct script run
    from eval_harness import Observation, evaluate  # noqa: E402
    from base_rates import PriceRow, base_rates  # noqa: E402
import os
DATA = Path(os.environ.get("BASERATE_DATA", "data/output"))
OUT = DATA / "phase15"
CACHE = OUT / "price_cache"
HORIZONS = (1, 5, 20)
VOL_WINDOW = 20
MIN_PRIOR_VOL_OBS = 60
AS_OF = date(2026, 12, 24)
PERIOD1 = int(datetime(2015, 1, 1, tzinfo=timezone.utc).timestamp())
PERIOD2 = int(datetime(2026, 12, 26, tzinfo=timezone.utc).timestamp())
YAHOO = ("https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
         "?period1={p1}&period2={p2}&interval=1d&events=div,splits")
ET = ZoneInfo("America/New_York")


def yahoo_symbol(ticker: str) -> str:
    return ticker.replace(".", "-")  # BF.B -> BF-B


def phase14_tickers() -> list[str]:
    m = json.loads((DATA / "phase14" / "manifest_phase14.json").read_text())
    return list(m["merged_manifest"]["tickers_list"])


def parse_yahoo_chart(payload: dict, ticker: str) -> tuple[list[dict], dict]:
    """Yahoo chart JSON -> price rows. Null adjclose dropped+counted."""
    result = (payload.get("chart") or {}).get("result") or []
    if not result:
        err = (payload.get("chart") or {}).get("error")
        raise ValueError(f"{ticker}: empty chart result ({err})")
    r = result[0]
    stamps = r.get("timestamp") or []
    indicators = r.get("indicators") or {}
    adj = ((indicators.get("adjclose") or [{}])[0].get("adjclose")
           if indicators.get("adjclose") else None)
    if adj is None:
        raise ValueError(f"{ticker}: no adjclose indicator")
    rows, seen, dropped_null, dupes = [], set(), 0, 0
    for ts, px in zip(stamps, adj):
        if px is None:
            dropped_null += 1
            continue
        d = datetime.fromtimestamp(ts, tz=ET).date()
        if d in seen:
            dupes += 1
            continue
        if not (px > 0):
            dropped_null += 1
            continue
        seen.add(d)
        rows.append({"date": d.isoformat(), "ticker": ticker,
                     "adj_close": round(float(px), 4),
                     "available_at": f"{d.isoformat()}T23:59:59Z",
                     "source": "yahoo_chart"})
    rows.sort(key=lambda x: x["date"])
    stats = {"rows": len(rows), "dropped_null_or_bad": dropped_null,
             "duplicate_dates_dropped": dupes,
             "first_date": rows[0]["date"] if rows else None,
             "last_date": rows[-1]["date"] if rows else None}
    return rows, stats


def fetch_ticker(ticker: str, opener=urllib.request.urlopen) -> dict:
    url = YAHOO.format(sym=yahoo_symbol(ticker), p1=PERIOD1, p2=PERIOD2)
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 BaseRate research"})
    with opener(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cmd_fetch(min_interval: float = 0.5) -> int:
    CACHE.mkdir(parents=True, exist_ok=True)
    tickers = phase14_tickers()
    manifest = {}
    last = 0.0
    for t in tickers:
        cache_file = CACHE / f"{t}.json"
        if cache_file.exists():
            payload = json.loads(cache_file.read_text())
            src = "cache"
        else:
            wait = min_interval - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            try:
                payload = fetch_ticker(t)
            except urllib.error.HTTPError as e:
                print(f"STOP {t}: HTTP {e.code} (rate-limit/block rule)")
                return 2
            cache_file.write_text(json.dumps(payload))
            src = "network"
        rows, stats = parse_yahoo_chart(payload, t)
        manifest[t] = {**stats, "from": src,
                       "sha256": hashlib.sha256(
                           cache_file.read_bytes()).hexdigest()}
        print(t, src, stats)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "price_manifest.json").write_text(json.dumps({
        "source": "Yahoo Finance chart API adjusted close (unofficial; "
                  "licence/terms check pending; Stooq bot-checked)",
        "period": ["2015-01-01", "2026-12-25"], "tickers": len(manifest),
        "total_rows": sum(v["rows"] for v in manifest.values()),
        "per_ticker": manifest}, indent=2) + "\n")
    print(f"tickers={len(manifest)} rows="
          f"{sum(v['rows'] for v in manifest.values())}")
    return 0


def load_cached_prices() -> dict[str, list[tuple[date, float]]]:
    out = {}
    for t in phase14_tickers():
        f = CACHE / f"{t}.json"
        if not f.exists():
            raise FileNotFoundError(f"missing price cache {f}; run fetch")
        rows, _ = parse_yahoo_chart(json.loads(f.read_text()), t)
        out[t] = [(date.fromisoformat(r["date"]), r["adj_close"])
                  for r in rows]
    return out


def close_time(d: date) -> datetime:
    """16:00 ET close as aware UTC datetime (DST-correct via zoneinfo)."""
    return datetime.combine(d, dtime(16, 0), tzinfo=ET).astimezone(
        timezone.utc)


def anchor_index(dates: list[date], available_at: datetime) -> int:
    """Last index whose close time is strictly before available_at."""
    # Candidate: last date <= available_at ET date, then step back while
    # that day's close is not yet public.
    et_date = available_at.astimezone(ET).date()
    idx = bisect.bisect_right(dates, et_date) - 1
    while idx >= 0 and close_time(dates[idx]) >= available_at:
        idx -= 1
    return idx


def trailing_vols(closes: list[float]) -> list[float | None]:
    returns = [None] + [closes[i] / closes[i - 1] - 1.0
                        for i in range(1, len(closes))]
    vols: list[float | None] = []
    for i in range(len(closes)):
        w = returns[i - VOL_WINDOW + 1:i + 1] if i >= VOL_WINDOW else []
        vols.append(statistics.stdev(w)  # type: ignore[arg-type]
                    if len(w) == VOL_WINDOW and None not in w else None)
    return vols


def vol_regime(vols: list[float | None], idx: int) -> str:
    if vols[idx] is None:
        return "unknown"
    prior = [v for v in vols[:idx] if v is not None]
    if len(prior) < MIN_PRIOR_VOL_OBS:
        return "unknown"
    pct = 100.0 * sum(1 for v in prior if v <= vols[idx]) / len(prior)  # type: ignore[operator]
    return "low" if pct < 100 / 3 else "high" if pct > 200 / 3 else "normal"


def build_observations(prices, filings):
    obs, excluded, audit = [], Counter(), Counter()
    by_ticker = {}
    for f in filings:
        by_ticker.setdefault(f["ticker"].upper(), []).append(f)
    for ticker, rows in sorted(by_ticker.items()):
        series = prices.get(ticker) or []
        dates = [d for d, _ in series]
        closes = [c for _, c in series]
        vols = trailing_vols(closes)
        for f in sorted(rows, key=lambda r: r["available_at"]):
            if f.get("is_amendment"):
                excluded["amendment_excluded"] += 1
                continue
            avail = datetime.fromisoformat(
                f["available_at"].replace("Z", "+00:00"))
            idx = anchor_index(dates, avail)
            if idx < 0:
                excluded["no_close_before_available_at"] += 1
                continue
            if idx + max(HORIZONS) >= len(closes):
                excluded["outcome_beyond_price_history"] += 1
                continue
            # Leakage audit counters (asserted in tests, reported in run).
            assert close_time(dates[idx]) < avail
            audit["anchor_close_before_available_at"] += 1
            if dates[idx] == avail.astimezone(ET).date():
                audit["anchor_same_day_after_close_filing"] += 1
            else:
                audit["anchor_prior_day_intraday_or_weekend_filing"] += 1
            regime = vol_regime(vols, idx)
            for h in HORIZONS:
                obs.append(Observation(
                    date=dates[idx].toordinal(), ticker=ticker,
                    horizon_days=h,
                    outcome=closes[idx + h] / closes[idx] - 1.0,
                    signal=f["form"], regime=regime,
                    outcome_end=dates[idx + h].toordinal(),
                    event_id=f["accession"]))
    return obs, dict(excluded), dict(audit)


def cmd_run() -> int:
    prices = load_cached_prices()
    OUT.mkdir(parents=True, exist_ok=True)
    # prices_63.csv (local cache; large, do not commit)
    with open(OUT / "prices_63.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "ticker", "adj_close", "available_at", "source"])
        for t in sorted(prices):
            for d, c in prices[t]:
                w.writerow([d.isoformat(), t, c,
                            f"{d.isoformat()}T23:59:59Z", "yahoo_chart"])
    # Base rates, point-in-time as of AS_OF.
    all_rows = [PriceRow(d, t, c) for t, s in prices.items() for d, c in s]
    base = {t: base_rates(all_rows, t, AS_OF) for t in sorted(prices)}
    (OUT / "base_rates_63.json").write_text(json.dumps({
        "as_of": AS_OF.isoformat(), "tickers": len(base),
        "source": "Yahoo chart adjclose (unofficial, licence pending)",
        "caveat": "current-constituent snapshot: survivorship bias; "
                  "overlapping windows, n is not independent samples",
        "base_rates": base}, indent=2) + "\n")
    # A/B(/C) filing-event eval.
    filings = [json.loads(l) for l in
               (DATA / "phase14" / "filings_expanded.jsonl")
               .read_text().splitlines() if l.strip()]
    obs, excluded, audit = build_observations(prices, filings)
    # 200 bootstrap iters: at 7.9k obs the date-cluster bootstrap
    # dominates runtime; 200 gives CI resolution ~0.5% of the diff
    # distribution, disclosed in config. Sensitivity reuses main run.
    result = evaluate(obs, min_train=30, min_conditional=8,
                      bootstrap_iters=200)
    sensitivity = {"None": {
        t: {"pinball": result["tiers"][t]["pinball"],
            "coverage_80": result["tiers"][t]["coverage_80"]}
        for t in "ABC"}}
    for hl in (1460,):
        r = evaluate(obs, min_train=30, min_conditional=8,
                     bootstrap_iters=0, recency_half_life_days=hl)
        sensitivity[str(hl)] = {
            t: {"pinball": r["tiers"][t]["pinball"],
                "coverage_80": r["tiers"][t]["coverage_80"]}
            for t in "ABC"}
    summary = {
        "phase": 15,
        "method": "63-ticker filing events; A=base rate, B=A width scaled "
                  "by filing form (PROXY, not extracted signals), "
                  "C=form+vol regime (secondary)",
        "caveats": [
            "B signal is filing form only; extracted content signals "
            "are mock_keyword_pipeline, not tested here",
            "prices Yahoo chart adjclose unofficial, licence pending; "
            "Stooq bot-checked",
            "constituents current snapshot: survivorship bias",
            "overlapping 5/20d windows; date-cluster bootstrap CIs "
            "are the result, negative diff = improvement",
            "thin histories: XOM 2 filings (new CIK), TKO/APO short; "
            "per-ticker A falls back to pooled when thin (disclosed "
            "via fallback_rate)",
        ],
        "leakage_purge": {
            "anchor": "last close strictly before EDGAR available_at "
                      "(16:00 ET close time, DST-correct)",
            "training_purge": "harness: train outcome_end < test "
                              "anchor date (explicit trading days)",
            "regime": "prior vols strictly before anchor only",
            "amendments_excluded": excluded.get("amendment_excluded", 0),
            "audit": audit,
        },
        "n_tickers": len(prices),
        "price_rows": sum(len(s) for s in prices.values()),
        "n_filings": len(filings),
        "n_events": len({o.event_id for o in obs}),
        "excluded": excluded,
        "config": result["config"],
        "n_observations": result["n_observations"],
        "n_evaluated": result["n_evaluated"],
        "n_skipped_warmup": result["n_skipped_warmup"],
        "duplicates_dropped": result.get("n_duplicates_dropped"),
        "tiers": result["tiers"],
        "conditional_only": result["conditional_only"],
        "by_horizon": result["by_horizon"],
        "comparisons": result["comparisons"],
        "comparisons_by_horizon": result["comparisons_by_horizon"],
        "gate": result["gate"],
        "recency_sensitivity": sensitivity,
    }
    (OUT / "ab_eval_63.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"tickers={len(prices)} price_rows={summary['price_rows']} "
          f"events={summary['n_events']} obs={result['n_observations']} "
          f"evaluated={result['n_evaluated']} "
          f"warmup={result['n_skipped_warmup']} excluded={excluded}")
    print("audit:", audit)
    for t in "ABC":
        s = result["tiers"][t]
        print(f"{t}: pinball={s['pinball']:.6f} cov50={s['coverage_50']:.3f} "
              f"cov80={s['coverage_80']:.3f} width80={s['width_80']:.4f} "
              f"fallback={s['fallback_rate']:.3f}")
    for k, c in result["comparisons"].items():
        print(f"{k}: rel={c['relative_diff']:+.4%} CI={c['ci95']}")
    for h, comps in result["comparisons_by_horizon"].items():
        print(f"h={h}: " + " ".join(
            f"{k} rel={v['relative_diff']:+.4%} CI={v['ci95']}"
            for k, v in comps.items()))
    print("gate:", result["gate"]["ship_tier"],
          "|", " ; ".join(result["gate"]["reasons"]))
    # Base-rate spot summary
    med = {h: statistics.median(
        base[t]["windows"][str(h)]["typical_abs_move"] for t in base)
        for h in HORIZONS}
    print("median typical |move| across 63:", med)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("cmd", choices=["fetch", "run"])
    a = p.parse_args(argv)
    return cmd_fetch() if a.cmd == "fetch" else cmd_run()


if __name__ == "__main__":
    raise SystemExit(main())
