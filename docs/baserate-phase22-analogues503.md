# Post-phase21: analogues for all 503 tickers (25 Dec 2026)

- **Bug fixed**: `scripts/build_demo_503.py` was not actually resumable —
  after the first 503 run, a rerun treated all 503 as existing, computed
  0, and left 320 `not_computed_yet`. Now rich-63 = extraction-bearing
  tickers, the other 440 stay "new", and previously computed analogue
  fields are carried over exact on rebuild.
- Ran `--analogue-chunk 400`: **320 computed, 0 remaining** (6m43s).
  Analogues now cover **all 503 tickers** (form+volatility match only,
  not filing content; phase18 method): ok/width-tested **484**
  (no_clear_change 438, wider 35, narrower 11), exploratory 9,
  insufficient_cases 10, not_computed_yet **0**.
- Original 63 entries preserved **exact** vs previous commit; prior
  120-ticker analogue chunk fields also exact. Both frontend copies
  identical, data.json 6,032,889 B.
- Honesty unchanged: 440 tickers still `extractionMethod=none_yet`,
  zero signals, no 8-K tier; conformal factors still 63-fit, not re-fit
  at 503; survivorship snapshot; Yahoo licence pending. Nebius
  extraction still after Jan-3 proof.
- QA: `scripts/qa_demo.py` pass (503/63, analogues 484/9/10);
  repo **279 tests OK** + label-pack 15 (4 skipped) + app.js syntax OK.
- README banner/status synced to 503 truth. Committed locally only —
  **no push** (Jinansh/Shaurya PR call), no billing, no submission change.
