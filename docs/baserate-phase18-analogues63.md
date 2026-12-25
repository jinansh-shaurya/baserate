# BaseRate phase 18 — analogues/width for 63 tickers (25 Dec 2026)

No card/billing/push (push handled separately). Analogues go
3 → **63 tickers**, both frontend copies identical `data.json`
(905,293 bytes). `widthTested` is now honest per ticker, not
curated-3-only.

## Method

`baserate-eval/phase18_analogues63.py run` (copied to
`baserate-repo/src/baserate/`):

- Query = latest filing shown in demo; pool = same-ticker prior
  non-amendment 10-K/10-Q only (phase-14 expanded manifest,
  2,638 filings). No cross-ticker padding.
- Matching: filing form + trailing-20d vol percentile (analogue
  engine distance/tiers). **Not filing content** — mock signals
  unused (`signalMatching: none_no_signal_matching` everywhere).
- Leakage: anchor = last close strictly before EDGAR
  `available_at` (16:00 ET, DST-correct, phase-15 rule); analogue
  20d outcome must be realised by the query anchor date; vol
  percentile PIT.
- Width ratio is **era-normalised**: each analogue outcome divided
  by that event's own point-in-time rolling-5y typical |move|
  (first run vs query-era typical gave systematically <1 ratios —
  calm-era pool bias; fixed and disclosed). Log-shrinkage k=20 on
  effective n; verdict wider/narrower only if status ok
  (n_eff ≥ 15), shrunk ratio ≥1.15 / ≤0.87, and bootstrap CI
  (500 iters) excludes 1. Headline calibrated ranges are **not**
  rescaled on a null (`appliedScale=1.0` unless verdict passes).

## Results (primary horizon 20d)

- **61 ok / 1 exploratory (TKO, n=12) / 1 insufficient (XOM, n=1,
  thin new-CIK history)** → `widthTested=true` for 61, false for
  TKO/XOM with exploratory/insufficient chips, no fake verdict.
- Verdicts: **55 no clear change, 5 wider (DLTR, FICO, IFF, NEE,
  NOC), 1 narrower (CVX)**. Median era-normalised ratio across ok
  tickers **1.002** — at 20d, filing-form+vol analogues move about
  as much as usual. 5/61 "wider" at 95% CI is close to multiple-
  testing expectation; treat per-ticker wider as weak evidence.
- Horizon gradient is the real story, consistent with phase 16:
  median ratio **h1 1.70** (29 wider), **h5 1.25** (19 wider),
  **h20 1.00**. Filing windows jump on day 1, then wash out —
  exactly why conformal widening was largest at h1.
- Curated 3 under new method: NVDA n=32 ratio 0.88 CI
  [0.77, 1.46], AAPL n=39 0.86 [0.63, 1.28], JPM n=32 1.10
  [0.61, 1.48] — all no clear change (supersedes phase-17
  n=29/37/29 ratios; strict anchor + era normalisation).
- Full numbers: `baserate-data/output/phase18/analogues_63.json`;
  per-ticker meta/horizons/cards in demo `data.json`.

## Demo update

Every ticker: analogue cards (top 6, real accessions), summary
with n/ratio/CI/shrunk/effective-n and "not by filing content",
filing verdict chip from the gate, width notes in filing/signal
records updated (no stale "width effect untested" where tested;
inconclusive where not), headline verdict tail per gate.

## Tests

- New `test_phase18_analogues63.py`: 7 tests (strict anchor
  intraday/DST, PIT typical future-poison, shrinkage + verdict
  gate, thin-history insufficient, ok pool, amendments excluded)
  — pass in `baserate-eval/` and `baserate-repo/tests/`.
- Phase-17 demo test + both `run_tests.sh` QA updated to phase-18
  honesty (61/1/1 counts, appliedScale=1.0 on nulls, XOM/TKO
  widthTested=false).

## Caveats / next

Form+vol only — content matching still awaits Nebius extraction
(Jan-3 proof) and must beat this baseline, not just exist.
Yahoo licence pending; survivorship snapshot; overlapping 20d
windows; bootstrap over cases only. XOM needs predecessor-CIK
filing history before any verdict.
