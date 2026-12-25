# BaseRate phase 16 — calibration fix (25 Dec 2026)

No billing/card/push (push handled separately). Same 63 tickers, same
2,634 filing events / 7,756 evaluated observations / anchors as phase 15.
Baseline replication is exact: filing-expanding cov50 41.8%, cov80
70.1%, pinball 0.016062 — matching phase 15 to all printed digits.

## Diagnosis

Two different things were being conflated:

1. Phase-15 tier A trained only on past *filing* outcomes of the same
   ticker (dozens of points, expanding window dominated by calm early
   years) → intervals too narrow for filing-event vol.
2. Demo ranges are unconditional all-days quantiles — descriptively
   correct in-sample, but as *filing-event predictions* all-days
   quantiles are even narrower (cov80 67.2%): filing windows move more
   than ordinary windows, especially h1 (all-days rolling-5y h1 cov80
   only 59.4% uncalibrated).

Recency alone does not fix it (filing recency-1460: cov80 74.1%;
all-days recency-730: 68.8%). Online conformal widening does most of
the work.

## Method

`baserate-eval/phase16_calibration.py` (stdlib, offline from phase-15
price cache; copied to `baserate-repo/src/baserate/`):

- Variants: training source (filing vs all-days) × recency half-life
  (730/1460/2920d) / rolling (3y/5y) × online conformal on/off.
- Leakage: anchor = last close strictly before EDGAR `available_at`;
  training windows usable only if `outcome_end < anchor`; conformal
  pool = past predictions of same variant+horizon with
  `outcome_end < test anchor` only (min 100 before adjusting, 95.7%
  of obs adjusted); amendments excluded.
- Conformal: normalised score `max(lo-y, y-hi)/halfwidth` vs the
  **raw** interval (scoring the adjusted interval feeds back and
  under-adjusts — caught in first run: cov80 stuck at 75.5%),
  `ceil((n+1)·level)` quantile, widen symmetrically per level,
  median unchanged, re-monotonised.
- Selection rule fixed before running: eligible if |cov80 err| ≤ 2pts
  and |cov50 err| ≤ 3pts, then lowest pinball.

## Results (7,756 obs; all-days variants 7,753 — 3 early CRWD obs lack
30 windows)

| variant | cov50 | cov80 | pinball | width80 |
|---|---|---|---|---|
| filing_expanding (phase-15 A) | 0.418 | 0.701 | 0.016062 | 0.1088 |
| filing_recency1460 | 0.445 | 0.741 | 0.016062 | 0.1221 |
| filing_conformal | 0.480 | **0.793** | 0.015992 | 0.1404 |
| filing_recency1460_conformal | 0.486 | 0.797 | 0.016075 | 0.1431 |
| alldays_expanding | 0.395 | 0.672 | 0.015780 | 0.1010 |
| alldays_recency730 | 0.411 | 0.688 | 0.015769 | 0.1063 |
| alldays_rolling5y | 0.412 | 0.689 | 0.015749 | 0.1060 |
| alldays_recency1460_conformal | 0.470 | 0.780 | 0.015591 | 0.1259 |
| **alldays_rolling5y_conformal (chosen)** | **0.478** | **0.784** | **0.015606** | 0.1280 |

- Chosen vs phase-15 A: pinball **−2.88%**, date-cluster bootstrap
  95% CI [−0.000636, −0.000325] (entirely < 0, 1,024 dates). Width80
  +17.7% — the intervals were simply too narrow; widening *improves*
  pinball/interval score (IS80 0.2260 → 0.2177), it is not a
  coverage-for-accuracy trade at this margin.
- Coverage/pinball tradeoff across eligible variants: filing-source
  conformal gets closest to nominal (79.3–79.7% / 48.0–48.6%) but
  pinball ~2.5% worse than chosen and width80 0.140–0.143. Chosen
  leaves cov80 1.6pts under nominal.
- By horizon (chosen): h1 cov50/cov80 44.7/77.2% (weakest — filing-day
  jump), h5 49.0/78.4%, h20 49.8/79.7%. By period: pre-2020
  46.8/77.6%, 2020+ 48.3/78.9% — no period collapse.
- Final conformal factors (pool ≈2,580/horizon): adj80 h1 0.84,
  h5 0.27, h20 0.09 (× halfwidth) — h1 filing jump needs the big
  widening, h20 barely any. That gradient is the honest story.

## Demo update

`phase16_update_demo.py` injected calibrated ranges into both
`baserate-end-product/frontend/data.json` and
`baserate-repo/frontend/data.json`; `app.js` (both) now shows
calibrated middle half + calibrated 80% range + backtest coverage,
with a calibration note distinguishing raw historical quantiles from
filing-event calibrated ranges. Examples (calibrated middle half /
80% range): NVDA 1d −2.8/+3.1%, −6.8/+7.0%; NVDA 20d −6.5/+12.4%,
−16.6/+25.0%; AAPL 20d −4.6/+6.8%, −9.0/+11.6%; JPM 20d −3.2/+6.6%,
−7.6/+10.3%. Verdict text updated to calibrated 20d middle half.

## Caveats

- Sequential conformal under distribution shift: **no finite-sample
  coverage guarantee** (exchangeability fails over a decade).
- Variant selected on the same backtest that reports it — optimistic;
  confirm on future/live filings. h1 remains ~3pts under nominal.
- Yahoo prices unofficial/licence pending; survivorship snapshot;
  overlapping windows. Full numbers:
  `baserate-data/output/phase16/calibration_63.json`.

## Tests

`test_phase16_calibration.py`: 11 tests (conformal score/quantile/
widening/monotonicity, weighted quantile, filing-pool and all-days
leakage poison tests, anchor public-close, selection rule) — pass in
`baserate-eval/` and copied into `baserate-repo/tests/`. JS syntax
checked both frontends. Existing repo suite not rerun this phase.
