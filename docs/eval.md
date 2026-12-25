# BaseRate evaluation harness

Walk-forward A/B/C ablation for BaseRate (Nebius AI Builder Hackathon).
Stdlib-only Python, no paid APIs.

- **A** base rate only (same ticker+horizon past outcomes, pooled fallback)
- **B** A + filing signal: A's interval **width** is scaled by how much
  wider/narrower same-signal past outcomes were (shrunk toward 1.0 by
  sample size). The median never moves — BaseRate claims width, not
  direction, and a conditional median from a few filings is noise.
- **C** B + analogues (same signal + same regime bucket), fallback to B/A.
  Thin same-ticker samples may estimate the dimensionless width ratio from
  the pooled cross-ticker sample (disclosed as `pool="pooled"`).

Expanding window, purged so a training outcome window must finish before
the test event starts. Prefer the explicit `outcome_end` trading day;
`date + horizon` under-purges around weekends/holidays. Duplicate
`(event_id, horizon)` rows (amendments) are dropped and counted.
No random split — that would leak. Optional recency weighting
(`--recency-half-life-days`) down-weights old training outcomes.

Metrics per tier, overall and by horizon: coverage at 50%/80% plus
coverage error vs nominal, mean width, Winkler interval score, mean
pinball loss over tau {.1,.25,.5,.75,.9}, median MAE, fallback rate, and
conditional-only (non-fallback) stats.

Paired comparisons B_vs_A / C_vs_A / C_vs_B: mean pinball difference
(**negative = tier error lower = improvement**), relative difference, and
a date-cluster block-bootstrap 95% CI (same-date observations resample
together — overlapping horizons are not independent). `gate` applies a
pre-registered rule: ship the highest tier whose CI vs the tier below is
entirely below zero, with 80% coverage error within 0.05 and fallback
rate < 0.8; otherwise ship the lower tier.

## Run

```bash
python3 eval_harness.py --demo --no-predictions   # synthetic sanity check
python3 eval_harness.py observations.csv          # real data
python3 real_abc_eval.py                         # real filing-event dry-run
python3 -m unittest test_eval_harness -v
```

CSV columns: `date,ticker,horizon_days,outcome[,signal,regime,outcome_end,event_id]`
(date ISO or integer trading-day index; outcome = realised forward
return as a fraction).

## Results so far (25 Dec 2026)

Synthetic (signal/regime truly scale sigma; harness sanity check only):
B pinball 0.02133 vs A 0.02183 (-2.3%, CI entirely < 0), C 0.02128;
C_vs_B CI crosses zero, so the gate ships **B**, not C. Width-only B/C
raised 80% coverage from 75.1% (A) to 78.5% (B) / 76.9% (C).

Real dry-run (`real_abc_eval.py`, `real_abc_results.json`): 119 real
NVDA/AAPL/JPM filing events, 267 evaluated observations. Historical
filing content is **not extracted yet**, so B = filing form (10-K/10-Q)
and C = form + point-in-time vol-regime tercile — not signal matching.
Result is an honest null: B_vs_A +0.19% pinball (CI crosses zero),
C_vs_A +0.15%, gate ships **A**. Intervals under-cover (A 80% interval
covers 74.5%; 1d only 68.5%) — filing-event vol is nonstationary.
Recency weighting (half-life 1460d) improves A coverage to 78.7% at a
small pinball cost (0.01842 -> 0.01851); reported as sensitivity, not
cherry-picked. Three tickers is far too small to settle B/C — that needs
Shaurya-side scale + extracted historical signals at the Jan 17 gate.

## Jan-17 C-vs-B gate (pre-registered 2026-12-25)

`gate_jan17.py` + `JAN17_GATE_PREREGISTRATION.md`: SHIP_C only if h1 C
beats B on CRPS-proxy by >=1% relative with bootstrap CI upper < 0,
plus h5 (<=+0.5% worse), coverage80 (within 0.05 of B overall/h1/h5),
fallback (<0.8) and sample-size guards; else SHIP_B, fail-closed.
Model identity (signal/regime definitions, width-only rule, config) is
hashed into an append-only, hash-chained gate ledger; verification
recomputes chain, identity and decision from stored metrics. Dry-run
on today's real proxy data (3 tickers, form+vol C): h1 +0.38% vs B,
CI upper > 0 -> **SHIP_B**, all guards pass. Not the Jan-17 run.
