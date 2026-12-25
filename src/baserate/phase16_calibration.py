#!/usr/bin/env python3
"""BaseRate phase 16: calibration fix for under-covering intervals.

Phase 15 (63 tickers, filing events): nominal 80% interval covered 70.1%,
50% covered 41.8%. Tier A there trained only on past *filing* outcomes of
the same ticker (a few dozen points, expanding window dominated by calm
early years). The demo ranges, by contrast, are unconditional all-days
quantiles. This phase separates those two things and tests, on the exact
same filing-event observations/anchors as phase 15:

  * training source: past filing outcomes vs all past h-day returns
  * recency weighting (half-lives 730/1460/2920d) and rolling 3y/5y
  * online conformal widening on top of each

Leakage rules (stricter than / equal to phase 15):
  * Anchor = last close strictly before EDGAR available_at (16:00 ET).
  * A training window is usable only if its outcome_end < anchor date.
  * Conformal calibration pool for a test obs contains only past
    predictions (same variant, same horizon) whose outcome_end is
    strictly before the test anchor -- never the test outcome, never a
    same-anchor sibling horizon, never a future filing.
  * Recency weights use only dates <= anchor.
  * Amendments excluded; duplicate accession+horizon dropped.

Conformal method: normalised conformity score per interval level,
  s = max(lo - y, y - hi) / halfwidth        (s <= 0 means covered)
Adjustment = ceil((n+1)*level)/n empirical quantile of past scores,
applied as lo -= adj*halfwidth, hi += adj*halfwidth, median unchanged,
quantiles re-monotonised. Pool is per-horizon (h1/h5/h20 scales differ),
minimum 100 realised calibration points before any adjustment.
This is online/sequential conformal under distribution shift, NOT a
finite-sample coverage guarantee -- exchangeability does not hold for
filing events over a decade, and the report says so.

Selection rule (fixed before running): among variants with
|cov80-0.80| <= 0.02 and |cov50-0.50| <= 0.03 on the full evaluated set,
pick lowest pinball; if none qualify, pick lowest
|cov80-0.80| + |cov50-0.50|. Selection on the same backtest that
reports the winner is optimistic -- a future/live holdout must confirm.

Inputs (local caches, do not commit prices): phase15 prices_63.csv,
phase14 filings_expanded.jsonl. No network, no billing, no push.
Outputs: baserate-data/output/phase16/calibration_63.json
"""
from __future__ import annotations

import bisect
import csv
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, time as dtime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
# Works in baserate-eval/ and copied into baserate-repo/src/baserate/.
FILES = next((c for c in [HERE.parent, *HERE.parents]
              if (c / "baserate-data" / "output" / "phase15").exists()),
             HERE.parent)
DATA = FILES / "baserate-data" / "output"
OUT = DATA / "phase16"
ET = ZoneInfo("America/New_York")
HORIZONS = (1, 5, 20)
TAUS = (0.10, 0.25, 0.50, 0.75, 0.90)
MIN_TRAIN = 30          # same-horizon filing obs before evaluating (phase 15)
MIN_TICKER = 8          # same-ticker filing obs else pooled (phase 15)
MIN_CAL = 100           # realised calibration points before conformal acts
AS_OF = date(2026, 12, 24)

VARIANTS = [
    # name, source, half_life_days, rolling_days, conformal
    ("filing_expanding", "filing", None, None, False),
    ("filing_recency1460", "filing", 1460, None, False),
    ("filing_conformal", "filing", None, None, True),
    ("filing_recency1460_conformal", "filing", 1460, None, True),
    ("alldays_expanding", "alldays", None, None, False),
    ("alldays_recency2920", "alldays", 2920, None, False),
    ("alldays_recency1460", "alldays", 1460, None, False),
    ("alldays_recency730", "alldays", 730, None, False),
    ("alldays_rolling5y", "alldays", None, 1825, False),
    ("alldays_rolling3y", "alldays", None, 1095, False),
    ("alldays_recency1460_conformal", "alldays", 1460, None, True),
    ("alldays_recency730_conformal", "alldays", 730, None, True),
    ("alldays_rolling5y_conformal", "alldays", None, 1825, True),
]


# ---------------------------------------------------------------- quantiles
def quantile(sorted_values, tau):
    if not sorted_values:
        raise ValueError("quantile of empty sequence")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = tau * (len(sorted_values) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return float(sorted_values[int(pos)])
    frac = pos - lo
    return float(sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac)


def weighted_quantile(values, weights, tau):
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    if total <= 0:
        raise ValueError("weights must sum to a positive value")
    points, cum = [], 0.0
    for v, w in pairs:
        points.append(((cum + w / 2.0) / total, float(v)))
        cum += w
    if tau <= points[0][0]:
        return points[0][1]
    if tau >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= tau <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (tau - x0) / (x1 - x0)
    return points[-1][1]


def predict_qs(outcomes, weights=None):
    if weights is None:
        s = sorted(outcomes)
        return {t: quantile(s, t) for t in TAUS}
    pairs = sorted(zip(outcomes, weights))
    total = sum(w for _, w in pairs)
    points, cum = [], 0.0
    for v, w in pairs:
        points.append(((cum + w / 2.0) / total, float(v)))
        cum += w
    out = {}
    for tau in TAUS:
        if tau <= points[0][0]:
            out[tau] = points[0][1]
        elif tau >= points[-1][0]:
            out[tau] = points[-1][1]
        else:
            i = bisect.bisect_left([p[0] for p in points], tau)
            (x0, y0), (x1, y1) = points[i - 1], points[i]
            out[tau] = y0 if x1 == x0 else y0 + (y1 - y0) * (tau - x0) / (x1 - x0)
    return out


def pinball(y, q, tau):
    d = y - q
    return max(tau * d, (tau - 1.0) * d)


def interval_score(y, lo, hi, alpha):
    w = hi - lo
    if y < lo:
        return w + (2.0 / alpha) * (lo - y)
    if y > hi:
        return w + (2.0 / alpha) * (y - hi)
    return w


# ---------------------------------------------------------------- conformal
def conformity_score(y, lo, hi):
    half = (hi - lo) / 2.0
    if half <= 0:
        return 0.0
    return max(lo - y, y - hi) / half


def conformal_adjustment(sorted_scores, level):
    """ceil((n+1)*level) empirical quantile; None if pool too small."""
    n = len(sorted_scores)
    if n < MIN_CAL:
        return None
    k = math.ceil((n + 1) * level)
    if k > n:
        return sorted_scores[-1]
    return sorted_scores[k - 1]


def apply_conformal(qs, adj50, adj80):
    out = dict(qs)
    if adj80 is not None:
        half = (qs[0.90] - qs[0.10]) / 2.0
        out[0.10] = qs[0.10] - adj80 * half
        out[0.90] = qs[0.90] + adj80 * half
    if adj50 is not None:
        half = (qs[0.75] - qs[0.25]) / 2.0
        out[0.25] = qs[0.25] - adj50 * half
        out[0.75] = qs[0.75] + adj50 * half
    # Re-monotonise around the (unchanged) median.
    out[0.25] = min(out[0.25], out[0.50])
    out[0.75] = max(out[0.75], out[0.50])
    out[0.10] = min(out[0.10], out[0.25])
    out[0.90] = max(out[0.90], out[0.75])
    return out


# ---------------------------------------------------------------- data
def load_prices():
    prices = defaultdict(list)
    with open(DATA / "phase15" / "prices_63.csv", newline="") as fh:
        for row in csv.DictReader(fh):
            prices[row["ticker"]].append(
                (date.fromisoformat(row["date"]), float(row["adj_close"])))
    for t in prices:
        prices[t].sort()
    return dict(prices)


def close_time(d):
    return datetime.combine(d, dtime(16, 0), tzinfo=ET).astimezone(timezone.utc)


def anchor_index(dates, available_at):
    et_date = available_at.astimezone(ET).date()
    idx = bisect.bisect_right(dates, et_date) - 1
    while idx >= 0 and close_time(dates[idx]) >= available_at:
        idx -= 1
    return idx


def build_observations(prices, filings):
    """Identical event/anchor construction to phase 15."""
    obs, excluded, audit = [], Counter(), Counter()
    by_ticker = defaultdict(list)
    for f in filings:
        by_ticker[f["ticker"].upper()].append(f)
    for ticker, rows in sorted(by_ticker.items()):
        series = prices.get(ticker) or []
        dates = [d for d, _ in series]
        closes = [c for _, c in series]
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
            assert close_time(dates[idx]) < avail
            audit["anchor_close_before_available_at"] += 1
            for h in HORIZONS:
                obs.append({
                    "date": dates[idx].toordinal(), "ticker": ticker,
                    "horizon": h, "outcome": closes[idx + h] / closes[idx] - 1.0,
                    "outcome_end": dates[idx + h].toordinal(),
                    "event_id": f["accession"], "form": f["form"],
                })
    # Dedupe (event, horizon), chronological first wins.
    obs.sort(key=lambda o: (o["date"], o["ticker"], o["horizon"]))
    seen, deduped = set(), []
    for o in obs:
        key = (o["event_id"], o["horizon"])
        if key in seen:
            excluded["duplicate_event_horizon"] += 1
            continue
        seen.add(key)
        deduped.append(o)
    return deduped, dict(excluded), dict(audit)


def alldays_windows(prices):
    """Per (ticker,h): list of (end_ordinal, outcome) for every h-day window."""
    out = {}
    for ticker, series in prices.items():
        dates = [d for d, _ in series]
        closes = [c for _, c in series]
        for h in HORIZONS:
            out[(ticker, h)] = [
                (dates[i + h].toordinal(), closes[i + h] / closes[i] - 1.0)
                for i in range(len(closes) - h)]
    return out


# ---------------------------------------------------------------- evaluation
class Stats:
    def __init__(self):
        self.n = self.c50 = self.c80 = self.adjusted = 0
        self.w50 = self.w80 = self.pin = self.is50 = self.is80 = 0.0

    def add(self, y, qs, adjusted=False):
        self.n += 1
        self.c50 += qs[0.25] <= y <= qs[0.75]
        self.c80 += qs[0.10] <= y <= qs[0.90]
        self.w50 += qs[0.75] - qs[0.25]
        self.w80 += qs[0.90] - qs[0.10]
        self.is50 += interval_score(y, qs[0.25], qs[0.75], 0.50)
        self.is80 += interval_score(y, qs[0.10], qs[0.90], 0.20)
        self.pin += sum(pinball(y, qs[t], t) for t in TAUS) / len(TAUS)
        self.adjusted += bool(adjusted)

    def summary(self):
        if not self.n:
            return {"n": 0}
        return {
            "n": self.n,
            "coverage_50": round(self.c50 / self.n, 4),
            "coverage_80": round(self.c80 / self.n, 4),
            "coverage_error_50": round(self.c50 / self.n - 0.50, 4),
            "coverage_error_80": round(self.c80 / self.n - 0.80, 4),
            "width_50": round(self.w50 / self.n, 6),
            "width_80": round(self.w80 / self.n, 6),
            "interval_score_50": round(self.is50 / self.n, 6),
            "interval_score_80": round(self.is80 / self.n, 6),
            "pinball": round(self.pin / self.n, 6),
            "conformal_adjusted_rate": round(self.adjusted / self.n, 4),
        }


def _qs_from_pool(outcomes, ends, anchor, half_life):
    if half_life:
        weights = [0.5 ** ((anchor - e) / half_life) for e in ends]
        return predict_qs(outcomes, weights)
    return predict_qs(outcomes)


def precompute_raw(obs, evaluated, windows):
    """Raw (uncalibrated) quantiles per unique config, leakage-purged.

    Filing pools grow by outcome_end pointer (train obs enter only once
    outcome_end < current anchor). All-days windows are sliced by
    end_ordinal < anchor via bisect on precomputed end arrays.
    Returns {config: [qs-or-None aligned with evaluated]}.
    """
    configs = sorted({(v[1], v[2], v[3]) for v in VARIANTS},
                     key=lambda c: (c[0], c[1] or 0, c[2] or 0))
    cache = {c: [None] * len(evaluated) for c in configs}
    ends_arr = {k: [e for e, _ in wins] for k, wins in windows.items()}

    # Filing-source configs share the same growing pools.
    filing_configs = [c for c in configs if c[0] == "filing"]
    if filing_configs:
        by_end = sorted(obs, key=lambda o: o["outcome_end"])
        ptr = 0
        pool_h = {h: [] for h in HORIZONS}          # obs dicts
        pool_th = defaultdict(list)
        for i, o in enumerate(evaluated):
            while ptr < len(by_end) and by_end[ptr]["outcome_end"] < o["date"]:
                t = by_end[ptr]
                pool_h[t["horizon"]].append(t)
                pool_th[(t["ticker"], t["horizon"])].append(t)
                ptr += 1
            same_t = pool_th[(o["ticker"], o["horizon"])]
            pool = same_t if len(same_t) >= MIN_TICKER else pool_h[o["horizon"]]
            if len(pool) < 3:
                continue
            outcomes = [t["outcome"] for t in pool]
            ends = [t["outcome_end"] for t in pool]
            for c in filing_configs:
                cache[c][i] = _qs_from_pool(outcomes, ends, o["date"], c[1])

    for c in configs:
        if c[0] != "alldays":
            continue
        _, half_life, rolling = c
        for i, o in enumerate(evaluated):
            wins = windows.get((o["ticker"], o["horizon"]))
            if not wins:
                continue
            cut = bisect.bisect_left(ends_arr[(o["ticker"], o["horizon"])],
                                     o["date"])  # end < anchor, strict
            lo = 0
            if rolling:
                lo = bisect.bisect_left(
                    ends_arr[(o["ticker"], o["horizon"])],
                    o["date"] - rolling, 0, cut)
            sel = wins[lo:cut]
            if len(sel) < 30:
                continue
            cache[c][i] = _qs_from_pool(
                [y for _, y in sel], [e for e, _ in sel], o["date"], half_life)
    return cache


def evaluate(obs, windows):
    # Warmup rule identical to phase 15: >=MIN_TRAIN same-horizon filing
    # obs with outcome_end < anchor, else skip (same evaluated set).
    ends_by_h = {h: sorted(t["outcome_end"] for t in obs
                           if t["horizon"] == h) for h in HORIZONS}
    evaluated = [o for o in obs
                 if bisect.bisect_left(ends_by_h[o["horizon"]],
                                       o["date"]) >= MIN_TRAIN]
    raw_cache = precompute_raw(obs, evaluated, windows)

    results = {}
    pinball_by_date = {}   # variant -> {date: [sum, count]}
    final_calibration = {}
    for variant in VARIANTS:
        name, _, _, _, conformal = variant
        overall, by_h, by_period = Stats(), defaultdict(Stats), defaultdict(Stats)
        # Conformal state: pending predictions become eligible only when
        # outcome_end < current anchor; pools kept sorted via insort.
        pending = []  # (outcome_end, horizon, score50, score80)
        pools = {h: {0.50: [], 0.80: []} for h in HORIZONS}
        per_date = defaultdict(lambda: [0.0, 0])
        adj_seen = {h: [] for h in HORIZONS}
        for i, o in enumerate(evaluated):
            if conformal:
                still = []
                for end, h, s50, s80 in pending:
                    if end < o["date"]:
                        bisect.insort(pools[h][0.50], s50)
                        bisect.insort(pools[h][0.80], s80)
                    else:
                        still.append((end, h, s50, s80))
                pending = still
            qs = raw_cache[(variant[1], variant[2], variant[3])][i]
            qs = dict(qs) if qs is not None else None
            if qs is None:
                continue
            adjusted = False
            if conformal:
                # Scores MUST be vs the RAW interval: the adjustment is
                # applied to raw quantiles, so scoring the already-
                # adjusted interval would feed back and under-adjust.
                raw_qs = qs
                adj50 = conformal_adjustment(pools[o["horizon"]][0.50], 0.50)
                adj80 = conformal_adjustment(pools[o["horizon"]][0.80], 0.80)
                if adj80 is not None:
                    adj_seen[o["horizon"]].append(adj80)
                if adj50 is not None or adj80 is not None:
                    qs = apply_conformal(qs, adj50, adj80)
                    adjusted = True
                pending.append((
                    o["outcome_end"], o["horizon"],
                    conformity_score(o["outcome"], raw_qs[0.25], raw_qs[0.75]),
                    conformity_score(o["outcome"], raw_qs[0.10], raw_qs[0.90])))
            y = o["outcome"]
            overall.add(y, qs, adjusted)
            by_h[o["horizon"]].add(y, qs, adjusted)
            period = "2020+" if date.fromordinal(o["date"]).year >= 2020 else "pre2020"
            by_period[period].add(y, qs, adjusted)
            p = sum(pinball(y, qs[t], t) for t in TAUS) / len(TAUS)
            per_date[o["date"]][0] += p
            per_date[o["date"]][1] += 1
        pinball_by_date[name] = dict(per_date)
        # Final calibration factors (all realised by AS_OF) for demo use.
        if conformal:
            for end, h, s50, s80 in pending:
                if end <= AS_OF.toordinal():
                    bisect.insort(pools[h][0.50], s50)
                    bisect.insort(pools[h][0.80], s80)
            final_calibration[name] = {
                str(h): {
                    "pool_n": len(pools[h][0.80]),
                    "adj50": conformal_adjustment(pools[h][0.50], 0.50),
                    "adj80": conformal_adjustment(pools[h][0.80], 0.80),
                    "median_adj80_during_backtest": (
                        round(statistics.median(adj_seen[h]), 4)
                        if adj_seen[h] else None),
                } for h in HORIZONS}
        results[name] = {
            "config": {"source": variant[1], "half_life_days": variant[2],
                       "rolling_days": variant[3], "conformal": variant[4]},
            "overall": overall.summary(),
            "by_horizon": {str(h): by_h[h].summary() for h in HORIZONS},
            "by_period": {k: v.summary() for k, v in sorted(by_period.items())},
        }
    return evaluated, results, pinball_by_date, final_calibration


def paired_bootstrap(per_date_a, per_date_b, iters=200, seed=42):
    """Pinball diff (a-b), date-cluster bootstrap. Negative = a better."""
    dates = sorted(set(per_date_a) & set(per_date_b))
    def mean_diff(sample_dates):
        num = sum(per_date_a[d][0] - per_date_b[d][0] for d in sample_dates)
        den = sum(per_date_a[d][1] for d in sample_dates)
        return num / den
    base_mean = (sum(v[0] for v in per_date_b.values())
                 / sum(v[1] for v in per_date_b.values()))
    rng = random.Random(seed)
    means = sorted(mean_diff([rng.choice(dates) for _ in dates])
                   for _ in range(iters))
    md = mean_diff(dates)
    return {"mean_pinball_diff": round(md, 6),
            "relative_diff": round(md / base_mean, 4),
            "ci95": [round(quantile(means, 0.025), 6),
                     round(quantile(means, 0.975), 6)],
            "n_dates": len(dates),
            "sign_convention": "negative = variant pinball lower (improvement)"}


def select_variant(results):
    eligible = [n for n, r in results.items()
                if abs(r["overall"]["coverage_error_80"]) <= 0.02
                and abs(r["overall"]["coverage_error_50"]) <= 0.03]
    if eligible:
        return min(eligible, key=lambda n: results[n]["overall"]["pinball"]), eligible
    return min(results, key=lambda n: abs(results[n]["overall"]["coverage_error_80"])
               + abs(results[n]["overall"]["coverage_error_50"])), eligible


def demo_ranges(prices, windows, chosen, final_calibration):
    """Calibrated demo ranges for NVDA/AAPL/JPM as of AS_OF.

    Raw quantiles from the chosen variant's training source as of AS_OF
    (windows fully realised by AS_OF), then the final conformal factors
    if the chosen variant is conformal. Percentages, 1 decimal like the
    existing demo, plus exact fractions in the JSON report.
    """
    variant = next(v for v in VARIANTS if v[0] == chosen)
    _, source, half_life, rolling, conformal = variant
    out = {}
    for ticker in ("NVDA", "AAPL", "JPM"):
        out[ticker] = {}
        for h in HORIZONS:
            if source == "alldays":
                wins = [(e, y) for e, y in windows[(ticker, h)]
                        if e <= AS_OF.toordinal()]
                if rolling:
                    wins = [(e, y) for e, y in wins
                            if AS_OF.toordinal() - e <= rolling]
                ends = [e for e, _ in wins]
                outcomes = [y for _, y in wins]
            else:
                raise ValueError("demo ranges need alldays source; "
                                 "filing-source winner needs filing pool")
            if half_life:
                weights = [0.5 ** ((AS_OF.toordinal() - e) / half_life)
                           for e in ends]
                qs = predict_qs(outcomes, weights)
                typical = weighted_quantile(
                    [abs(y) for y in outcomes], weights, 0.50)
            else:
                qs = predict_qs(outcomes)
                typical = quantile(sorted(abs(y) for y in outcomes), 0.50)
            raw = dict(qs)
            if conformal:
                cal = final_calibration[chosen][str(h)]
                qs = apply_conformal(qs, cal["adj50"], cal["adj80"])
            out[ticker][str(h)] = {
                "n_windows": len(outcomes),
                "typical_abs_move_pct": round(typical * 100, 2),
                "raw_pct": {str(t): round(raw[t] * 100, 2) for t in TAUS},
                "calibrated_pct": {str(t): round(qs[t] * 100, 2) for t in TAUS},
            }
    return out


def main():
    prices = load_prices()
    filings = [json.loads(l) for l in
               (DATA / "phase14" / "filings_expanded.jsonl")
               .read_text().splitlines() if l.strip()]
    obs, excluded, audit = build_observations(prices, filings)
    windows = alldays_windows(prices)
    evaluated, results, pinball_by_date, final_cal = evaluate(obs, windows)
    chosen, eligible = select_variant(results)
    comparisons = {
        name: paired_bootstrap(pinball_by_date[name],
                               pinball_by_date["filing_expanding"])
        for name in results if name != "filing_expanding"}
    demo = None
    if next(v for v in VARIANTS if v[0] == chosen)[1] == "alldays":
        demo = demo_ranges(prices, windows, chosen, final_cal)
    summary = {
        "phase": 16,
        "method": "same 63-ticker filing events/anchors as phase 15; "
                  "training source x recency/rolling x online conformal",
        "caveats": [
            "conformal here is sequential/online under distribution "
            "shift: no finite-sample coverage guarantee (exchangeability "
            "fails for decade-spanning filing events)",
            "variant selection on the same backtest is optimistic; "
            "confirm on future/live filings before claiming calibration",
            "prices Yahoo chart adjclose unofficial, licence pending",
            "current-constituent snapshot: survivorship bias",
            "overlapping 5/20d windows; date-cluster bootstrap CIs",
            "demo raw ranges are unconditional all-days quantiles; "
            "calibrated ranges target filing-event coverage -- the two "
            "must not be conflated in UI copy",
        ],
        "leakage_purge": {
            "anchor": "last close strictly before EDGAR available_at",
            "training": "outcome_end < anchor (both sources)",
            "conformal_pool": "past predictions same variant+horizon with "
                              "outcome_end < test anchor only",
            "min_calibration_pool": MIN_CAL,
            "audit": audit, "excluded": excluded,
        },
        "n_tickers": len(prices),
        "n_events": len({o["event_id"] for o in obs}),
        "n_observations": len(obs),
        "n_evaluated": len(evaluated),
        "variants": results,
        "comparisons_vs_filing_expanding": comparisons,
        "selection_rule": "eligible |cov80 err|<=0.02 and |cov50 err|<=0.03, "
                          "lowest pinball; else lowest coverage-error sum",
        "eligible_variants": eligible,
        "chosen_variant": chosen,
        "final_calibration_factors": final_cal,
        "demo_calibrated_ranges": demo,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "calibration_63.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"tickers={len(prices)} events={summary['n_events']} "
          f"obs={len(obs)} evaluated={len(evaluated)} excluded={excluded}")
    for name, r in results.items():
        o = r["overall"]
        print(f"{name:38s} cov50={o['coverage_50']:.3f} cov80={o['coverage_80']:.3f} "
              f"pinball={o['pinball']:.6f} width80={o['width_80']:.4f} "
              f"adj_rate={o['conformal_adjusted_rate']:.2f}")
    print("eligible:", eligible)
    print("chosen:", chosen)
    c = comparisons.get(chosen)
    if c:
        print(f"chosen vs filing_expanding pinball rel={c['relative_diff']:+.2%} "
              f"CI={c['ci95']}")
    if demo:
        for t, hs in demo.items():
            for h, d in hs.items():
                print(t, h, "typical", d["typical_abs_move_pct"],
                      "raw50", d["raw_pct"]["0.25"], d["raw_pct"]["0.75"],
                      "cal50", d["calibrated_pct"]["0.25"],
                      d["calibrated_pct"]["0.75"],
                      "cal80", d["calibrated_pct"]["0.1"],
                      d["calibrated_pct"]["0.9"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
