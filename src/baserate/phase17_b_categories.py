#!/usr/bin/env python3
"""BaseRate phase 17: B model with extracted signal categories vs form proxy.

Question: does conditioning interval WIDTH on extracted filing-content
categories beat conditioning on filing form alone (the phase-15 proxy)?

Data (all local, no network, no Nebius spend):
  * Events/prices: identical to phase 15 -- 63 tickers, phase-14 filings
    manifest, Yahoo chart adjclose cache (unofficial, licence pending).
  * Categories: mock_keyword_pipeline extraction ledgers --
    phase-15 500-filing stratified sample (output_phase15, supersedes
    older extraction for overlapping accessions) UNION phase-13
    historical NVDA/AAPL/JPM ledger (output/) for non-overlapping
    accessions. 605 filings with >=1 ok section. This is MOCK keyword
    extraction, not Nebius/model extraction: a null here condemns
    keyword-category saturation, not necessarily model extraction; a
    win here would still need re-testing with real extraction.

Design (fixed before running phase-17 outcomes):
  * Test observations = extracted, non-amendment filings only, horizons
    1/5/20, so every variant is scored on identical observations.
  * Leakage purge identical to phase 15: anchor = last close strictly
    before EDGAR available_at; a training obs is usable only if its
    outcome_end < test anchor date; amendments excluded everywhere;
    categories come from the filing itself (knowable at available_at).
  * A: same-ticker past filing outcomes (pooled fallback if <8),
    min_train=30 same-horizon -- phase-15 harness semantics.
  * B_form: A width scaled by same-form conditional MAD ratio
    (same-ticker if >=8 else pooled if >=20), shrinkage k=20.
    Training pool = ALL past filing events (form is known for all).
  * B_cat (PRIMARY extracted variant): A width scaled by a
    Jaccard-similarity-weighted conditional MAD ratio over past
    EXTRACTED filings (weight = Jaccard(category set, test set);
    same-ticker pool if effective n>=8 else pooled if eff. n>=20;
    log-shrinkage k=20 on effective n). Median never moves.
  * Secondary/exploratory (no gate): B_cat_pow4 (weight=Jaccard^4,
    sharper kernel), B_count (category-count bucket <=4/5/>=6 equality),
    B_form_cat (product of the two shrunk scales), B_exact (exact
    category-set match, pooled).
  * Sensitivity: extracted-only training for A/B_form/B_cat (like-for-
    like sparse pools) reported alongside the primary sparse-extraction
    design, where A/B_form legitimately train on all filings.

Gate (pre-registered here, before results): ship B_cat over B_form iff
ALL of: h1 pinball relative diff <= -1% with date-cluster bootstrap
CI95 upper < 0; overall relative diff < 0; h5 relative diff <= +0.5%;
coverage80 error within 0.05 below B_form (overall and h1);
conditioning rate (ticker or pooled conditional actually used) >= 0.8.
Otherwise keep the phase-15 conclusion (ship A overall; form helps h1
only). Negative diff = lower pinball = improvement, everywhere.

Usage: python3 phase17_b_categories.py run
Output: baserate-data/output/phase17/b_categories_63.json
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
try:
    from .eval_harness import (TAUS, TierStats, _paired_comparison,
                               pinball_loss, predict_quantiles,
                               scale_quantiles, weighted_quantile,
                               width_scale)
    from .phase15_prices_ab import build_observations, load_cached_prices
except ImportError:  # direct script run
    sys.path.insert(0, str(HERE))
    from eval_harness import (TAUS, TierStats, _paired_comparison,  # noqa: E402
                              pinball_loss, predict_quantiles,
                              scale_quantiles, weighted_quantile, width_scale)
    from phase15_prices_ab import build_observations, load_cached_prices  # noqa: E402

import os
# Local caches (prices, extraction ledgers) are not committed; point
# BASERATE_FILES at the workspace files/ dir to reproduce the run.
FILES = Path(os.environ.get("BASERATE_FILES", "."))
DATA = FILES / "baserate-data" / "output"
OUT = DATA / "phase17"
LEDGERS = [FILES / "baserate-extraction" / "output_phase15" / "ledger.jsonl",
           FILES / "baserate-extraction" / "output" / "ledger.jsonl"]
VARIANTS = ("A", "B_form", "B_cat", "B_cat_pow4", "B_count",
            "B_form_cat", "B_exact")
MIN_TRAIN, MIN_COND, SHRINK_K = 30, 8, 20.0


def load_categories(ledger_paths=LEDGERS) -> dict[str, frozenset]:
    """Accession -> category set. Earlier ledger wins per accession
    (phase-15 section extraction supersedes phase-13 for overlaps);
    categories union across that filing's ok sections in that ledger."""
    cats: dict[str, set] = {}
    claimed: set[str] = set()
    for path in ledger_paths:
        per_filing: dict[str, set] = {}
        for line in Path(path).read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("status") == "ok" and r.get("categories"):
                per_filing.setdefault(r["accession"], set()).update(
                    r["categories"])
        for acc, cs in per_filing.items():
            if acc not in claimed:
                cats[acc] = cs
                claimed.add(acc)
    return {a: frozenset(c) for a, c in cats.items()}


def jaccard(a: frozenset, b: frozenset) -> float:
    if not a and not b:
        return 1.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def effective_n(weights) -> float:
    s, sq = sum(weights), sum(w * w for w in weights)
    return s * s / sq if sq > 0 else 0.0


def weighted_mad(values, weights) -> float:
    med = weighted_quantile(values, weights, 0.5)
    return weighted_quantile([abs(v - med) for v in values], weights, 0.5)


def weighted_width_scale(cond_values, cond_weights, base_values,
                         shrinkage_k=SHRINK_K) -> float:
    """Jaccard-weighted analogue of eval_harness.width_scale."""
    if len(cond_values) < 3 or len(base_values) < 3:
        return 1.0
    cond_dev = weighted_mad(cond_values, cond_weights)
    base_med = statistics.median(base_values)
    base_dev = statistics.median(abs(v - base_med) for v in base_values)
    if cond_dev <= 0 or base_dev <= 0:
        return 1.0
    # Shrinkage on similarity MASS (sum of weights), not effective n:
    # effective n is scale-invariant, so uniformly dissimilar filings
    # (all weights ~0.01) would otherwise get full weight. Weights are
    # Jaccard in [0,1], so sum = equivalent number of identical filings.
    mass = sum(cond_weights)
    w = mass / (mass + shrinkage_k)
    return math.exp(w * math.log(cond_dev / base_dev))


def count_bucket(n: int) -> str:
    return "<=4" if n <= 4 else "5" if n == 5 else ">=6"


def _form_scale(train, test, pooled_outcomes, a_outcomes):
    """Phase-15 B_form scale. Returns (scale, pool)."""
    cond_t = [o.outcome for o in train
              if o.signal == test.signal and o.ticker == test.ticker]
    if len(cond_t) >= MIN_COND:
        return width_scale(cond_t, a_outcomes, SHRINK_K), "ticker"
    cond_p = [o.outcome for o in train if o.signal == test.signal]
    if len(cond_p) >= max(MIN_COND, 20):
        return width_scale(cond_p, pooled_outcomes, SHRINK_K), "pooled"
    return 1.0, "none"


def _cat_scale(train_extracted, test, test_cats, cats, pooled_outcomes,
               a_outcomes, power=1):
    """Jaccard-weighted category scale. Returns (scale, pool, eff_n)."""
    def weighted(rows):
        vals = [o.outcome for o in rows]
        wts = [jaccard(cats[o.event_id], test_cats) ** power for o in rows]
        return vals, wts
    rows_t = [o for o in train_extracted if o.ticker == test.ticker]
    vals, wts = weighted(rows_t)
    if effective_n(wts) >= MIN_COND:
        return (weighted_width_scale(vals, wts, a_outcomes),
                "ticker", effective_n(wts))
    vals, wts = weighted(train_extracted)
    if effective_n(wts) >= max(MIN_COND, 20):
        return (weighted_width_scale(vals, wts, pooled_outcomes),
                "pooled", effective_n(wts))
    return 1.0, "none", effective_n(wts)


def _equality_scale(rows, key, test_key, pooled_outcomes, a_outcomes,
                    test_ticker):
    cond_t = [o.outcome for o in rows
              if key(o) == test_key and o.ticker == test_ticker]
    if len(cond_t) >= MIN_COND:
        return width_scale(cond_t, a_outcomes, SHRINK_K), "ticker"
    cond_p = [o.outcome for o in rows if key(o) == test_key]
    if len(cond_p) >= max(MIN_COND, 20):
        return width_scale(cond_p, pooled_outcomes, SHRINK_K), "pooled"
    return 1.0, "none"


def evaluate_variants(all_obs, cats, extracted_only_train=False,
                      bootstrap_iters=500, seed=17):
    """Walk-forward purged eval of all variants on extracted test obs."""
    test_obs = sorted((o for o in all_obs if o.event_id in cats),
                      key=lambda o: (o.date, o.ticker, o.horizon_days))
    overall = {v: TierStats() for v in VARIANTS}
    by_horizon: dict[int, dict] = {}
    pools = {v: Counter() for v in VARIANTS}
    scales = {v: [] for v in VARIANTS}
    paired, paired_h = [], {}
    skipped = 0
    for test in test_obs:
        train_all = [o for o in all_obs
                     if o.horizon_days == test.horizon_days
                     and o.train_end < test.date]
        if extracted_only_train:
            train_all = [o for o in train_all if o.event_id in cats]
        if len(train_all) < MIN_TRAIN:
            skipped += 1
            continue
        train_ext = [o for o in train_all if o.event_id in cats]
        same_ticker = [o.outcome for o in train_all
                       if o.ticker == test.ticker]
        pooled = [o.outcome for o in train_all]
        if len(same_ticker) >= MIN_COND:
            a_outcomes, a_pool = same_ticker, "ticker"
        else:
            a_outcomes, a_pool = pooled, "pooled"
        a_qs = predict_quantiles(a_outcomes)
        test_cats = cats[test.event_id]

        form_scale, form_pool = _form_scale(train_all, test, pooled,
                                            a_outcomes)
        cat_scale, cat_pool, _ = _cat_scale(
            train_ext, test, test_cats, cats, pooled, a_outcomes, power=1)
        pow4_scale, pow4_pool, _ = _cat_scale(
            train_ext, test, test_cats, cats, pooled, a_outcomes, power=4)
        count_scale, count_pool = _equality_scale(
            train_ext, lambda o: count_bucket(len(cats[o.event_id])),
            count_bucket(len(test_cats)), pooled, a_outcomes, test.ticker)
        exact_scale, exact_pool = _equality_scale(
            train_ext, lambda o: cats[o.event_id], test_cats,
            pooled, a_outcomes, test.ticker)
        variant_scale = {
            "A": (1.0, a_pool), "B_form": (form_scale, form_pool),
            "B_cat": (cat_scale, cat_pool),
            "B_cat_pow4": (pow4_scale, pow4_pool),
            "B_count": (count_scale, count_pool),
            "B_form_cat": (form_scale * cat_scale,
                           form_pool if cat_pool == "none" else cat_pool),
            "B_exact": (exact_scale, exact_pool),
        }
        pinballs = {}
        for v in VARIANTS:
            scale, pool = variant_scale[v]
            qs = scale_quantiles(a_qs, scale)
            fell_back = pool != "ticker"  # harness convention
            overall[v].add(test.outcome, qs, fell_back)
            by_horizon.setdefault(
                test.horizon_days,
                {x: TierStats() for x in VARIANTS})[v].add(
                    test.outcome, qs, fell_back)
            pools[v][pool] += 1
            scales[v].append(scale)
            pinballs[v] = sum(pinball_loss(test.outcome, qs[t], t)
                              for t in TAUS) / len(TAUS)
        paired.append((test.date, pinballs))
        paired_h.setdefault(test.horizon_days, []).append(
            (test.date, pinballs))

    pairs = [("B_form", "A"), ("B_cat", "A"), ("B_cat", "B_form"),
             ("B_cat_pow4", "B_form"), ("B_count", "B_form"),
             ("B_form_cat", "B_form"), ("B_exact", "B_form")]
    comparisons = {
        f"{t}_vs_{b}": _paired_comparison(paired, t, b, bootstrap_iters,
                                          seed + i)
        for i, (t, b) in enumerate(pairs)}
    comparisons_h = {
        str(h): {f"{t}_vs_{b}": _paired_comparison(
            rows, t, b, bootstrap_iters, seed + 100 + h + i)
            for i, (t, b) in enumerate(pairs)}
        for h, rows in sorted(paired_h.items())}
    return {
        "n_test_observations": len(test_obs),
        "n_evaluated": overall["A"].n,
        "n_skipped_warmup": skipped,
        "tiers": {v: overall[v].summary() for v in VARIANTS},
        "by_horizon": {str(h): {v: s[v].summary() for v in VARIANTS}
                       for h, s in sorted(by_horizon.items())},
        "pool_counts": {v: dict(pools[v]) for v in VARIANTS},
        "conditioning_rate": {
            v: round(1 - pools[v].get("none", 0) / overall[v].n, 4)
            if overall[v].n else None for v in VARIANTS},
        "scale_distribution": {
            v: {"median": round(statistics.median(scales[v]), 4),
                "p10": round(sorted(scales[v])[len(scales[v]) // 10], 4),
                "p90": round(sorted(scales[v])[9 * len(scales[v]) // 10], 4)}
            for v in VARIANTS if scales[v]},
        "comparisons": comparisons,
        "comparisons_by_horizon": comparisons_h,
    }


def gate_decision(result: dict) -> dict:
    """Pre-registered phase-17 gate: B_cat over B_form, fail-closed."""
    reasons, ok = [], True

    def check(cond, msg):
        nonlocal ok
        reasons.append(("PASS " if cond else "FAIL ") + msg)
        ok = ok and cond

    h1 = result["comparisons_by_horizon"]["1"]["B_cat_vs_B_form"]
    overall = result["comparisons"]["B_cat_vs_B_form"]
    h5 = result["comparisons_by_horizon"]["5"]["B_cat_vs_B_form"]
    check(h1["relative_diff"] is not None and h1["relative_diff"] <= -0.01
          and h1["ci95"] and h1["ci95"][1] < 0,
          f"h1 B_cat vs B_form rel {h1['relative_diff']:+.2%} "
          f"CI {h1['ci95']} (need <=-1% and CI upper <0)")
    check(overall["relative_diff"] is not None
          and overall["relative_diff"] < 0,
          f"overall rel {overall['relative_diff']:+.2%} (need <0)")
    check(h5["relative_diff"] is not None and h5["relative_diff"] <= 0.005,
          f"h5 rel {h5['relative_diff']:+.2%} (need <=+0.5%)")
    for scope, tiers in (("overall", result["tiers"]),
                         ("h1", result["by_horizon"]["1"])):
        cov_cat = tiers["B_cat"]["coverage_error_80"]
        cov_form = tiers["B_form"]["coverage_error_80"]
        check(cov_cat >= cov_form - 0.05,
              f"{scope} cov80 err B_cat {cov_cat} vs B_form {cov_form} "
              f"(need within 0.05 below)")
    cond = result["conditioning_rate"]["B_cat"]
    check(cond is not None and cond >= 0.8,
          f"B_cat conditioning rate {cond} (need >=0.8)")
    return {"ship": "B_cat" if ok else "keep_phase15_A_form_h1_only",
            "reasons": reasons,
            "rule": "h1 rel<=-1% + CI<0, overall<0, h5<=+0.5%, cov80 "
                    "within 0.05, conditioning>=0.8; else fail-closed"}


def category_diagnostics(all_obs, cats) -> dict:
    """Saturation + descriptive (in-sample, exploratory) category stats."""
    sets = list(cats.values())
    prevalence = Counter(c for s in sets for c in s)
    # Deterministic pairwise Jaccard on a stride sample (full pairs ~183k,
    # still cheap, but stride keeps it O(n) and reproducible).
    sample = sets[::3]
    jac = [jaccard(a, b) for i, a in enumerate(sample)
           for b in sample[i + 1:]]
    diag = {
        "n_extracted_filings": len(sets),
        "mean_categories_per_filing": round(
            statistics.fmean(len(s) for s in sets), 3),
        "category_prevalence": {
            c: round(n / len(sets), 3) for c, n in prevalence.most_common()},
        "mean_pairwise_jaccard_stride3": round(statistics.fmean(jac), 3),
        "distinct_category_sets": len(set(sets)),
        "descriptive_abs_outcome_by_category_presence": {},
    }
    test_obs = [o for o in all_obs if o.event_id in cats]
    for cat in sorted(prevalence):
        per_h = {}
        for h in (1, 5, 20):
            present = [abs(o.outcome) for o in test_obs
                       if o.horizon_days == h and cat in cats[o.event_id]]
            absent = [abs(o.outcome) for o in test_obs
                      if o.horizon_days == h and cat not in cats[o.event_id]]
            if present and absent:
                per_h[str(h)] = {
                    "n_present": len(present), "n_absent": len(absent),
                    "median_abs_present": round(statistics.median(present), 4),
                    "median_abs_absent": round(statistics.median(absent), 4),
                    "ratio": round(statistics.median(present)
                                   / statistics.median(absent), 3)}
        diag["descriptive_abs_outcome_by_category_presence"][cat] = per_h
    return diag


def cmd_run(bootstrap_iters=500) -> int:
    prices = load_cached_prices()
    filings = [json.loads(l) for l in
               (DATA / "phase14" / "filings_expanded.jsonl")
               .read_text().splitlines() if l.strip()]
    obs, excluded, audit = build_observations(prices, filings)
    cats = load_categories()
    primary = evaluate_variants(obs, cats, bootstrap_iters=bootstrap_iters)
    sensitivity = evaluate_variants(obs, cats, extracted_only_train=True,
                                    bootstrap_iters=bootstrap_iters, seed=117)
    summary = {
        "phase": 17,
        "method": "B_cat = Jaccard-weighted extracted-category width "
                  "scale vs B_form proxy; identical extracted test obs; "
                  "phase-15 anchors/purge; median never moves",
        "caveats": [
            "categories are mock_keyword_pipeline, NOT Nebius/model "
            "extraction; change_vs_prior is 'unclear' throughout",
            "keyword categories saturate (see diagnostics): most filings "
            "carry most categories, so Jaccard weights are near-uniform",
            "A/B_form train on all filings, B_cat conditional only on "
            "past extracted filings (sparse-extraction design); "
            "extracted-only sensitivity reported separately",
            "intervals are phase-15 uncalibrated A (cov80 ~70%); phase-16 "
            "conformal calibration is orthogonal and not applied here",
            "prices Yahoo chart adjclose unofficial, licence pending; "
            "survivorship snapshot; overlapping windows, date-cluster "
            "bootstrap CIs are the result; negative diff = improvement",
        ],
        "leakage_purge": {
            "anchor": "last close strictly before EDGAR available_at",
            "training_purge": "train outcome_end < test anchor date",
            "amendments_excluded": excluded.get("amendment_excluded", 0),
            "audit": audit},
        "n_tickers": len(prices),
        "n_filings_manifest": len(filings),
        "diagnostics": category_diagnostics(obs, cats),
        "primary": primary,
        "sensitivity_extracted_only_train": {
            k: sensitivity[k] for k in
            ("n_evaluated", "n_skipped_warmup", "tiers", "comparisons",
             "comparisons_by_horizon", "pool_counts",
             "conditioning_rate")},
        "gate": gate_decision(primary),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "b_categories_63.json").write_text(
        json.dumps(summary, indent=2) + "\n")
    d = summary["diagnostics"]
    print(f"extracted filings={d['n_extracted_filings']} "
          f"mean_cats={d['mean_categories_per_filing']} "
          f"mean_jaccard={d['mean_pairwise_jaccard_stride3']} "
          f"distinct_sets={d['distinct_category_sets']}")
    print(f"evaluated={primary['n_evaluated']} "
          f"warmup={primary['n_skipped_warmup']}")
    for v in VARIANTS:
        s = primary["tiers"][v]
        print(f"{v}: pinball={s['pinball']:.6f} cov80={s['coverage_80']:.3f} "
              f"width80={s['width_80']:.4f} pools={primary['pool_counts'][v]} "
              f"scale_med={primary['scale_distribution'][v]['median']}")
    for k, c in primary["comparisons"].items():
        print(f"{k}: rel={c['relative_diff']:+.4%} CI={c['ci95']}")
    for h, comps in primary["comparisons_by_horizon"].items():
        print(f"h={h}: " + " ".join(
            f"{k} rel={v['relative_diff']:+.4%} CI={v['ci95']}"
            for k, v in comps.items()
            if k in ("B_form_vs_A", "B_cat_vs_A", "B_cat_vs_B_form")))
    print("gate:", summary["gate"]["ship"])
    for r in summary["gate"]["reasons"]:
        print(" ", r)
    sens = summary["sensitivity_extracted_only_train"]
    print(f"sensitivity extracted-only: evaluated={sens['n_evaluated']} "
          f"B_cat_vs_B_form rel="
          f"{sens['comparisons']['B_cat_vs_B_form']['relative_diff']:+.4%} "
          f"CI={sens['comparisons']['B_cat_vs_B_form']['ci95']}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("cmd", choices=["run"])
    p.add_argument("--bootstrap-iters", type=int, default=500)
    a = p.parse_args(argv)
    return cmd_run(a.bootstrap_iters)


if __name__ == "__main__":
    raise SystemExit(main())
