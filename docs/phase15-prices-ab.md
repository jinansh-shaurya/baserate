# BaseRate phase 15 — 63-ticker prices/base rates + A/B filing-event eval (25 Dec 2026)

No billing/card/push (push handled separately). Prices are Yahoo Finance
chart adjusted close — unofficial, licence/terms check still pending;
Stooq remains bot-checked from here. Do not commit
`baserate-data/output/phase15/prices_63.csv` or `price_cache/` (local
cache, ~11 MB + raw JSON); the fetch script reproduces them.

## Prices + base rates (3 → 63 tickers)

`baserate-eval/phase15_prices_ab.py fetch|run` (resumable per-ticker
cache, ≤2 req/s, stop on 429/403, BF.B→BF-B):

- **63/63 tickers, 188,702 rows**, 2015-01-02 → 2026-12-24, 0 null/bad
  rows dropped. 62 tickers have the full 3,013 rows; CRWD starts
  2019-06-12 (IPO, 1,896 rows). TKO's pre-2023 history is Yahoo's
  predecessor (WWE) series — flagged, not hidden.
- Base rates as of 2026-12-24 for all 63 (`output/phase15/base_rates_63.json`),
  point-in-time windows fully realised by as_of. Median typical |move|
  across 63: **1d 0.90%, 5d 2.20%, 20d 4.74%**. NVDA 1.56/3.91/8.58%
  (longer 2015+ history than the old 2016-12+ 1.69/4.12/8.46%),
  AAPL 0.86/2.25/5.52%, JPM 0.79/1.93/4.23%; last closes match the
  prior file (NVDA 141.83, AAPL 345.67, JPM 311.50).
- Caveats unchanged: current-constituent snapshot (survivorship bias),
  overlapping windows (n ≠ independent samples).

## A/B eval with filing events (leakage-purged)

2,667 phase-14 filings → **2,634 events** (29 amendments excluded,
4 outcomes beyond price history), 7,902 observations, **7,756 evaluated**
(146 warmup skipped), horizons 1/5/20.

Leakage rules, stricter than the 3-ticker dry-run:

- Anchor = last close whose 16:00 America/New_York close time is
  **strictly before** EDGAR `available_at` (DST-correct). Audit:
  1,496 same-day anchors (filed after close), 1,138 prior-day anchors
  (intraday/weekend filings — outcome includes filing-day move, not
  yet known at filing time). The old anchor (last close on/before
  filing *date*) could use a close not yet public for intraday filings.
- Training purge via explicit `outcome_end` trading day
  (train outcome must end before test anchor); regime vol tercile from
  prior vols strictly before anchor; expanding window, no random split.
- **B signal = filing form (10-K vs 10-Q), a proxy.** Extracted content
  signals are still mock_keyword_pipeline; this does not test
  extracted-signal matching. C = form + vol regime, secondary only;
  Jan-17 gate identity unchanged.

Results (pinball, negative diff = improvement, date-cluster bootstrap
200 iters, `output/phase15/ab_eval_63.json`):

| tier | pinball | cov50 | cov80 | width80 | fallback |
|---|---|---|---|---|---|
| A | 0.016062 | 0.418 | 0.701 | 0.1088 | 0.174 |
| B | 0.016058 | 0.415 | 0.699 | 0.1087 | 0.361 |
| C | 0.016081 | 0.417 | 0.695 | 0.1093 | 0.744 |

- **B_vs_A overall −0.03%, CI crosses zero → gate ships A.** Honest null
  at 63-ticker scale for form-as-signal.
- By horizon: **h1 B_vs_A −0.44%, CI [−6.4e-05, −1.4e-05] entirely < 0**
  (10-K vs 10-Q width differs on day 1); h5 −0.14% CI crosses zero;
  h20 +0.19% CI crosses zero. C_vs_B h1 +0.45% CI > 0 — regime
  conditioning hurts at h1, consistent with Jan-17 dry-run SHIP_B.
- **Intervals under-cover badly**: 80% interval covers 70.1% (h1 67.9%),
  50% covers 41.8%. Filing-event vol is nonstationary and the expanding
  window is dominated by calmer early years. Recency weighting
  (half-life 1460d) lifts cov80 to 74.1% at ~equal pinball — reported
  as sensitivity; calibration fix (recency/conformal widening) is a
  real product issue, not a footnote, before any demo claims ranges.
- Fallback: B conditions on same-ticker form only 64% of the time
  (pooled ratio otherwise); C 26%. XOM (2 filings) etc. rely on pooled.

## Tests

- `test_phase15_prices_ab.py`: 10 tests (Yahoo parse nulls/dupes,
  after-close/intraday/exact-close/DST/weekend anchors, outcome +
  purge fields, amendment/beyond-history exclusion, regime PIT).
- Eval suite 39 tests OK (phase15 + harness + Jan-17 gate);
  quant base-rates 20 tests OK.

## Next

Calibration: recency-weighted or conformal-widened A before demo;
replace form proxy with Nebius-extracted signals after Jan-3 proof and
rerun identical events/anchors; Yahoo licence decision before submission.
