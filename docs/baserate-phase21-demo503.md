# Post-phase20: demo 503 tickers

- Demo scaled 63 -> **503 tickers** (`scripts/build_demo_503.py`, resumable
  analogue chunk). Both frontend copies identical, data.json 4,275,786 B.
- Original 63 entries preserved **exact** (mock signals, analogues, 8-K tier).
- 440 new: raw base-rate ranges (phase19 503/503) + calibrated
  rolling-5y conformal ranges. Conformal factors fit on 63-ticker backtest,
  applied unchanged to 503 — **not re-fit at scale**, labelled in data/UI.
  Median calibrated typical |move| 1d 1.0% / 5d 2.4% / 20d 5.3%.
- 440 latest periodic filing metadata only, `extractionMethod=none_yet`,
  zero signals — no extraction claimed. Nebius extraction after Jan-3 proof.
- Analogues chunk: +120 new tickers form+vol (phase18 method).
  Totals: ok 178 (width-tested), exploratory 3, insufficient 2,
  not_computed_yet 320. Verdicts: no_clear_change 160, wider 14, narrower 4.
  Rerun builder to extend chunk (320 remaining, ~55s/120).
- QA: `scripts/qa_demo.py` extracted from run_tests.sh; repo 279 tests +
  label-pack 15 (4 skipped) green, app.js syntax OK, HTTP smoke 200/503.
- Caveats: survivorship snapshot, Yahoo licence pending, short-history
  tickers thinner rolling windows (min nWindows 40), 440 no 8-K tier yet.
- No billing, no push yet.
