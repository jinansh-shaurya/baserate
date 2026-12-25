#!/usr/bin/env python3
"""BaseRate walk-forward A/B/C evaluation harness (stdlib only).

Tiers
-----
A  Base rate only: quantiles of past outcomes for the same ticker+horizon
   (pooled fallback if ticker history is thin).
B  A + filing signal: the A interval *width* is scaled by how much wider /
   narrower past outcomes with the same filing `signal` were. The median
   (direction) is never moved by the signal -- BaseRate claims width, not
   direction, and a conditional median from a handful of filings is noise.
C  B + analogues: width scaled by past outcomes with same signal AND same
   `regime` bucket, fallback to B, then A.

Width scaling: scale = median|cond - cond_median| / median|base - base_median|,
shrunk toward 1.0 in log space with weight n_cond / (n_cond + shrinkage_k),
so thin conditional samples move the interval only slightly. When the
same-ticker conditional sample is thin, the scale (a dimensionless ratio)
may be estimated from the pooled cross-ticker conditional sample instead;
that is disclosed as pool="pooled", fell_back=True.

Walk-forward / leakage rules
----------------------------
* Observations are evaluated in chronological order (expanding window).
* A training observation may be used for a test observation only if its
  outcome window is fully realised before the test starts:
      train_end < test.date - embargo_days
  where train_end is the explicit `outcome_end` when supplied (preferred:
  the actual trading day the outcome window closes), else
  train.date + train.horizon_days. Callers using calendar dates without
  outcome_end accept that horizon_days is treated as ordinal steps, which
  under-purges around weekends/holidays -- supply outcome_end for real data.
* Duplicate (event_id, horizon) observations are dropped after the first
  chronological occurrence (amendments / re-disclosures must not double
  count); the drop count is reported.
* No random train/test split. Quantiles use linear interpolation.
* `signal` / `regime` must be knowable at `date` (point-in-time features);
  the harness cannot verify that for the caller.

Metrics per tier (overall and by horizon)
-----------------------------------------
coverage_50/80   fraction inside [p25,p75] / [p10,p90] (nominal .50/.80)
coverage_error   coverage - nominal (negative = intervals too narrow)
width_50/80      mean interval width
interval_score   Winkler interval score at alpha .50/.20 (lower = better)
pinball          mean pinball (quantile) loss over tau in {.1,.25,.5,.75,.9}
mae_median       mean |outcome - p50|
fallbacks, fallback_rate, and conditional_only stats (non-fallback rows)

Paired comparisons (B_vs_A, C_vs_A, C_vs_B)
-------------------------------------------
Mean per-observation pinball difference (tier - base; NEGATIVE means the
tier's error is lower = improvement), relative difference vs the base
mean, and a date-cluster block-bootstrap 95% CI (all observations sharing
a date resample together, because overlapping horizons/tickers on one
date are not independent). `gate_decision` applies a pre-registered rule
so the Jan-17 ship decision is not chosen after seeing the numbers.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import statistics
import sys
from dataclasses import dataclass
from datetime import date

TAUS = (0.10, 0.25, 0.50, 0.75, 0.90)
TIERS = ("A", "B", "C")
DEFAULT_SHRINKAGE_K = 20.0


@dataclass(frozen=True)
class Observation:
    date: int                 # ordinal / trading-day index of event start
    ticker: str
    horizon_days: int
    outcome: float            # realised forward return (fraction, e.g. 0.03)
    signal: str = "unchanged" # filing uncertainty signal: wider|narrower|unchanged|...
    regime: str = "normal"    # analogue regime bucket, e.g. low|normal|high vol
    outcome_end: int | None = None  # ordinal the outcome window closes (preferred)
    event_id: str = ""        # e.g. accession; deduped per horizon when set

    def __post_init__(self):
        if self.horizon_days <= 0:
            raise ValueError("horizon_days must be positive")
        if not math.isfinite(self.outcome):
            raise ValueError("outcome must be finite")
        if self.outcome_end is not None and self.outcome_end <= self.date:
            raise ValueError("outcome_end must be after date")

    @property
    def train_end(self) -> int:
        return self.outcome_end if self.outcome_end is not None \
            else self.date + self.horizon_days


def quantile(sorted_values, tau: float) -> float:
    if not sorted_values:
        raise ValueError("quantile of empty sequence")
    if not 0.0 <= tau <= 1.0:
        raise ValueError("tau must be in [0, 1]")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = tau * (len(sorted_values) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return float(sorted_values[int(pos)])
    frac = pos - lo
    return float(sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac)


def predict_quantiles(outcomes) -> dict:
    s = sorted(outcomes)
    return {tau: quantile(s, tau) for tau in TAUS}


def weighted_quantile(values, weights, tau: float) -> float:
    """Midpoint cumulative-weight quantile; equal weights ~= quantile()."""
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
    return points[-1][1]  # unreachable


def predict_quantiles_weighted(outcomes, weights) -> dict:
    return {tau: weighted_quantile(outcomes, weights, tau) for tau in TAUS}


def pinball_loss(outcome: float, q: float, tau: float) -> float:
    diff = outcome - q
    return max(tau * diff, (tau - 1.0) * diff)


def interval_score(outcome: float, lo: float, hi: float, alpha: float) -> float:
    """Winkler score for a (1-alpha) interval; lower is better."""
    width = hi - lo
    if outcome < lo:
        return width + (2.0 / alpha) * (lo - outcome)
    if outcome > hi:
        return width + (2.0 / alpha) * (outcome - hi)
    return width


def _median_abs_deviation(values) -> float:
    med = statistics.median(values)
    return statistics.median(abs(v - med) for v in values)


def width_scale(cond_outcomes, base_outcomes, shrinkage_k: float = DEFAULT_SHRINKAGE_K) -> float:
    """Shrunk conditional/base width ratio. 1.0 = no width change."""
    if len(cond_outcomes) < 3 or len(base_outcomes) < 3:
        return 1.0
    cond_dev = _median_abs_deviation(cond_outcomes)
    base_dev = _median_abs_deviation(base_outcomes)
    if cond_dev <= 0 or base_dev <= 0:
        return 1.0
    raw = cond_dev / base_dev
    w = len(cond_outcomes) / (len(cond_outcomes) + shrinkage_k)
    return math.exp(w * math.log(raw))


def scale_quantiles(qs: dict, scale: float) -> dict:
    """Scale interval width around the median; median/direction unchanged."""
    med = qs[0.50]
    return {tau: med + scale * (q - med) for tau, q in qs.items()}


@dataclass
class TierStats:
    n: int = 0
    covered_50: int = 0
    covered_80: int = 0
    width_50: float = 0.0
    width_80: float = 0.0
    interval_50: float = 0.0
    interval_80: float = 0.0
    pinball: float = 0.0
    abs_err_median: float = 0.0
    fallbacks: int = 0

    def add(self, outcome, qs, fell_back: bool):
        self.n += 1
        self.covered_50 += qs[0.25] <= outcome <= qs[0.75]
        self.covered_80 += qs[0.10] <= outcome <= qs[0.90]
        self.width_50 += qs[0.75] - qs[0.25]
        self.width_80 += qs[0.90] - qs[0.10]
        self.interval_50 += interval_score(outcome, qs[0.25], qs[0.75], 0.50)
        self.interval_80 += interval_score(outcome, qs[0.10], qs[0.90], 0.20)
        self.pinball += sum(pinball_loss(outcome, qs[t], t) for t in TAUS) / len(TAUS)
        self.abs_err_median += abs(outcome - qs[0.50])
        self.fallbacks += bool(fell_back)

    def summary(self) -> dict:
        if self.n == 0:
            return {"n": 0, "coverage_50": None, "coverage_80": None,
                    "coverage_error_50": None, "coverage_error_80": None,
                    "width_50": None, "width_80": None,
                    "interval_score_50": None, "interval_score_80": None,
                    "pinball": None, "mae_median": None,
                    "fallbacks": 0, "fallback_rate": None}
        cov50, cov80 = self.covered_50 / self.n, self.covered_80 / self.n
        return {
            "n": self.n,
            "coverage_50": round(cov50, 4),
            "coverage_80": round(cov80, 4),
            "coverage_error_50": round(cov50 - 0.50, 4),
            "coverage_error_80": round(cov80 - 0.80, 4),
            "width_50": round(self.width_50 / self.n, 6),
            "width_80": round(self.width_80 / self.n, 6),
            "interval_score_50": round(self.interval_50 / self.n, 6),
            "interval_score_80": round(self.interval_80 / self.n, 6),
            "pinball": round(self.pinball / self.n, 6),
            "mae_median": round(self.abs_err_median / self.n, 6),
            "fallbacks": self.fallbacks,
            "fallback_rate": round(self.fallbacks / self.n, 4),
        }


def _tier_prediction(train, test: Observation, tier: str,
                     min_conditional: int, shrinkage_k: float,
                     recency_half_life_days: float | None = None):
    """Return (quantiles, fell_back, pool, train_n, scale) or None.

    A: same-ticker quantiles (pooled fallback). B/C: A quantiles with the
    width scaled by the conditional sample (same ticker preferred, pooled
    ratio second, plain A last). The median never moves for B/C.
    """
    same_h = [o for o in train if o.horizon_days == test.horizon_days]
    if not same_h:
        return None
    same_ticker = [o.outcome for o in same_h if o.ticker == test.ticker]
    pooled = [o.outcome for o in same_h]
    if len(same_ticker) >= min_conditional:
        a_obs, a_pool = [o for o in same_h if o.ticker == test.ticker], "ticker"
    else:
        a_obs, a_pool = same_h, "pooled"
    a_outcomes = [o.outcome for o in a_obs]
    if recency_half_life_days:
        # Filing-event vol is nonstationary; down-weight old outcomes.
        # Weights use only train dates vs test date (point-in-time safe).
        weights = [0.5 ** ((test.date - o.date) / recency_half_life_days)
                   for o in a_obs]
        a_qs = predict_quantiles_weighted(a_outcomes, weights)
    else:
        a_qs = predict_quantiles(a_outcomes)
    if tier == "A":
        return a_qs, a_pool == "pooled", a_pool, len(a_outcomes), 1.0

    def cond(match_ticker: bool):
        return [o.outcome for o in same_h
                if o.signal == test.signal
                and (tier == "B" or o.regime == test.regime)
                and (not match_ticker or o.ticker == test.ticker)]

    cond_ticker = cond(True)
    if len(cond_ticker) >= min_conditional:
        scale = width_scale(cond_ticker, a_outcomes, shrinkage_k)
        return scale_quantiles(a_qs, scale), False, "ticker", len(cond_ticker), scale
    cond_pooled = cond(False)
    if len(cond_pooled) >= max(min_conditional, 20):
        # Dimensionless ratio vs the pooled base, applied to ticker A.
        scale = width_scale(cond_pooled, pooled, shrinkage_k)
        return scale_quantiles(a_qs, scale), True, "pooled", len(cond_pooled), scale
    if tier == "C":  # fall back to B's prediction, disclosed as fallback
        qs, _, pool, n, scale = _tier_prediction(
            train, test, "B", min_conditional, shrinkage_k,
            recency_half_life_days)
        return qs, True, pool, n, scale
    return a_qs, True, a_pool, len(a_outcomes), 1.0


def _paired_comparison(rows, tier: str, base: str,
                       bootstrap_iters: int, seed: int) -> dict:
    """Paired pinball difference with date-cluster block-bootstrap CI.

    rows: [(date, {tier: pinball}), ...]. Negative diff = tier better.
    """
    diffs_by_date: dict[int, list[float]] = {}
    base_sum = 0.0
    for d, pinballs in rows:
        if tier in pinballs and base in pinballs:
            diffs_by_date.setdefault(d, []).append(pinballs[tier] - pinballs[base])
            base_sum += pinballs[base]
    diffs = [x for v in diffs_by_date.values() for x in v]
    if not diffs:
        return {"n": 0, "mean_pinball_diff": None, "relative_diff": None,
                "ci95": None, "sign_convention": "negative = tier error lower (improvement)"}
    mean_diff = statistics.fmean(diffs)
    base_mean = base_sum / len(diffs)
    ci = None
    dates = sorted(diffs_by_date)
    if bootstrap_iters > 0 and len(dates) >= 5:
        rng = random.Random(seed)
        means = []
        for _ in range(bootstrap_iters):
            sample = []
            for _ in dates:
                sample.extend(diffs_by_date[rng.choice(dates)])
            means.append(statistics.fmean(sample))
        means.sort()
        ci = [round(quantile(means, 0.025), 6), round(quantile(means, 0.975), 6)]
    return {
        "n": len(diffs), "n_dates": len(dates),
        "mean_pinball_diff": round(mean_diff, 6),
        "relative_diff": round(mean_diff / base_mean, 4) if base_mean else None,
        "ci95": ci,
        "sign_convention": "negative = tier error lower (improvement)",
    }


def gate_decision(result: dict) -> dict:
    """Pre-registered Jan-17 style gate. Ship the highest tier that beats
    the tier below it with a bootstrap CI entirely below zero, without
    materially worse 80% coverage, and that actually conditions (fallback
    rate < 0.8). Otherwise ship the lower tier -- honestly."""
    tiers, comp = result["tiers"], result["comparisons"]
    reasons = []

    def passes(tier, base):
        c = comp[f"{tier}_vs_{base}"]
        if not c["ci95"] or c["ci95"][1] >= 0:
            reasons.append(f"{tier} does not beat {base}: pinball diff "
                           f"{c['mean_pinball_diff']} CI {c['ci95']} (need CI < 0)")
            return False
        cov_t, cov_b = tiers[tier]["coverage_error_80"], tiers[base]["coverage_error_80"]
        if cov_t is None or cov_b is None or cov_t < cov_b - 0.05:
            reasons.append(f"{tier} 80% coverage error {cov_t} materially worse than {base} {cov_b}")
            return False
        if (tiers[tier]["fallback_rate"] or 0) >= 0.8:
            reasons.append(f"{tier} fallback rate {tiers[tier]['fallback_rate']} >= 0.8: barely conditions")
            return False
        reasons.append(f"{tier} beats {base}: pinball diff {c['mean_pinball_diff']} "
                       f"({c['relative_diff']:+.1%}) CI {c['ci95']}, coverage ok")
        return True

    if passes("C", "B") and passes("C", "A"):
        ship = "C"
    elif passes("B", "A"):
        ship = "B"
    else:
        ship = "A"
    return {"ship_tier": ship, "reasons": reasons,
            "rule": "highest tier with paired pinball CI<0 vs tier below, "
                    "80% coverage error within 0.05, fallback rate <0.8"}


def evaluate(observations, min_train: int = 30, min_conditional: int = 8,
             embargo_days: int = 0, shrinkage_k: float = DEFAULT_SHRINKAGE_K,
             bootstrap_iters: int = 500, seed: int = 42,
             recency_half_life_days: float | None = None) -> dict:
    """Expanding-window walk-forward evaluation. Returns JSON-able dict."""
    obs = sorted(observations, key=lambda o: (o.date, o.ticker, o.horizon_days))
    seen, deduped, duplicates = set(), [], 0
    for o in obs:
        key = (o.event_id, o.horizon_days) if o.event_id else None
        if key and key in seen:
            duplicates += 1
            continue
        if key:
            seen.add(key)
        deduped.append(o)
    obs = deduped

    overall = {t: TierStats() for t in TIERS}
    conditional_only = {t: TierStats() for t in TIERS}
    by_horizon: dict = {}
    skipped = 0
    predictions = []
    paired_rows = []          # (date, {tier: pinball})
    paired_by_horizon: dict = {}

    for test in obs:
        # Purge: training outcome window must end before test starts.
        train = [o for o in obs if o.train_end < test.date - embargo_days]
        if len([o for o in train if o.horizon_days == test.horizon_days]) < min_train:
            skipped += 1
            continue
        row = {"date": test.date, "ticker": test.ticker,
               "horizon_days": test.horizon_days, "outcome": test.outcome,
               "signal": test.signal, "regime": test.regime,
               "event_id": test.event_id, "tiers": {}}
        pinballs = {}
        for tier in TIERS:
            pred = _tier_prediction(train, test, tier, min_conditional,
                                    shrinkage_k, recency_half_life_days)
            if pred is None:
                continue
            qs, fell_back, pool, train_n, scale = pred
            overall[tier].add(test.outcome, qs, fell_back)
            if not fell_back:
                conditional_only[tier].add(test.outcome, qs, False)
            by_horizon.setdefault(test.horizon_days, {t: TierStats() for t in TIERS})
            by_horizon[test.horizon_days][tier].add(test.outcome, qs, fell_back)
            pinballs[tier] = sum(pinball_loss(test.outcome, qs[t], t)
                                 for t in TAUS) / len(TAUS)
            row["tiers"][tier] = {
                "quantiles": {str(t): round(qs[t], 6) for t in TAUS},
                "train_n": train_n, "fell_back": fell_back, "pool": pool,
                "width_scale": round(scale, 4),
                "pinball": round(pinballs[tier], 6),
            }
        predictions.append(row)
        paired_rows.append((test.date, pinballs))
        paired_by_horizon.setdefault(test.horizon_days, []).append((test.date, pinballs))

    comparisons = {
        "B_vs_A": _paired_comparison(paired_rows, "B", "A", bootstrap_iters, seed),
        "C_vs_A": _paired_comparison(paired_rows, "C", "A", bootstrap_iters, seed + 1),
        "C_vs_B": _paired_comparison(paired_rows, "C", "B", bootstrap_iters, seed + 2),
    }
    result = {
        "config": {"min_train": min_train, "min_conditional": min_conditional,
                   "embargo_days": embargo_days, "shrinkage_k": shrinkage_k,
                   "bootstrap_iters": bootstrap_iters, "taus": list(TAUS),
                   "recency_half_life_days": recency_half_life_days,
                   "walk_forward": "expanding, purged by outcome_end/horizon",
                   "tier_model": "B/C scale A width only; median unchanged"},
        "n_observations": len(obs),
        "n_duplicates_dropped": duplicates,
        "n_evaluated": len(predictions),
        "n_skipped_warmup": skipped,
        "tiers": {t: overall[t].summary() for t in TIERS},
        "conditional_only": {t: conditional_only[t].summary() for t in TIERS},
        "by_horizon": {str(h): {t: s[t].summary() for t in TIERS}
                       for h, s in sorted(by_horizon.items())},
        "comparisons": comparisons,
        "comparisons_by_horizon": {
            str(h): {
                "B_vs_A": _paired_comparison(rows, "B", "A", bootstrap_iters, seed + 10 + h),
                "C_vs_A": _paired_comparison(rows, "C", "A", bootstrap_iters, seed + 20 + h),
                "C_vs_B": _paired_comparison(rows, "C", "B", bootstrap_iters, seed + 30 + h),
            } for h, rows in sorted(paired_by_horizon.items())},
        "predictions": predictions,
    }
    result["gate"] = gate_decision(result)
    return result


def synthetic_observations(seed: int = 7, n_days: int = 600,
                           tickers=("NVDA", "AAPL", "JPM")) -> list:
    """Deterministic synthetic data where signal/regime truly widen outcomes.

    Filing signal 'wider' doubles sigma, 'narrower' halves it; high-vol
    regime multiplies sigma by 1.6. A correct B/C should therefore get
    better pinball/coverage than A on enough data -- a sanity check,
    not a claim about real markets.
    """
    rng = random.Random(seed)
    base_sigma = {"NVDA": 0.030, "AAPL": 0.018, "JPM": 0.015}
    obs = []
    for day in range(0, n_days, 5):  # filing-ish event every 5 trading days
        for ticker in tickers:
            signal = rng.choices(["wider", "unchanged", "narrower"],
                                 weights=[0.3, 0.5, 0.2])[0]
            regime = rng.choices(["low", "normal", "high"],
                                 weights=[0.25, 0.5, 0.25])[0]
            mult = {"wider": 2.0, "unchanged": 1.0, "narrower": 0.5}[signal]
            mult *= {"low": 0.7, "normal": 1.0, "high": 1.6}[regime]
            for horizon in (1, 5, 20):
                sigma = base_sigma.get(ticker, 0.02) * mult * math.sqrt(horizon)
                obs.append(Observation(
                    date=day, ticker=ticker, horizon_days=horizon,
                    outcome=rng.gauss(0.0, sigma),
                    signal=signal, regime=regime,
                    outcome_end=day + horizon,
                    event_id=f"{ticker}-{day}"))
    return obs


def _parse_ordinal(raw: str) -> int:
    raw = raw.strip()
    try:
        return int(raw)
    except ValueError:
        return date.fromisoformat(raw).toordinal()


def load_csv(path) -> list:
    """CSV: date,ticker,horizon_days,outcome[,signal,regime,outcome_end,event_id]"""
    obs = []
    with open(path, newline="", encoding="utf-8") as fh:
        for i, row in enumerate(csv.DictReader(fh), start=2):
            try:
                outcome_end = (row.get("outcome_end") or "").strip()
                obs.append(Observation(
                    date=_parse_ordinal(row["date"]),
                    ticker=row["ticker"].strip(),
                    horizon_days=int(row["horizon_days"]),
                    outcome=float(row["outcome"]),
                    signal=(row.get("signal") or "unchanged").strip(),
                    regime=(row.get("regime") or "normal").strip(),
                    outcome_end=_parse_ordinal(outcome_end) if outcome_end else None,
                    event_id=(row.get("event_id") or "").strip()))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{i}: bad row {row!r}: {exc}") from exc
    return obs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv", nargs="?", help="observations CSV (omit for synthetic demo)")
    ap.add_argument("--demo", action="store_true", help="run synthetic demo")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--min-train", type=int, default=30)
    ap.add_argument("--min-conditional", type=int, default=8)
    ap.add_argument("--embargo-days", type=int, default=0)
    ap.add_argument("--shrinkage-k", type=float, default=DEFAULT_SHRINKAGE_K)
    ap.add_argument("--bootstrap-iters", type=int, default=500)
    ap.add_argument("--recency-half-life-days", type=float, default=None,
                    help="down-weight old training outcomes (e.g. 730)")
    ap.add_argument("--no-predictions", action="store_true",
                    help="omit per-event predictions from output")
    args = ap.parse_args(argv)

    obs = synthetic_observations(seed=args.seed) if (args.demo or not args.csv) \
        else load_csv(args.csv)
    result = evaluate(obs, min_train=args.min_train,
                      min_conditional=args.min_conditional,
                      embargo_days=args.embargo_days,
                      shrinkage_k=args.shrinkage_k,
                      bootstrap_iters=args.bootstrap_iters,
                      recency_half_life_days=args.recency_half_life_days)
    if args.no_predictions:
        result.pop("predictions", None)
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
