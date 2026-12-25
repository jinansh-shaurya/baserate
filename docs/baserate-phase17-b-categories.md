# BaseRate phase 17 — B with extracted categories vs form proxy (25 Dec 2026)

No billing/card/push (push handled separately). Question: does
conditioning interval width on extracted filing-content categories beat
conditioning on filing form (the phase-15 proxy)? **Answer: no — honest
null, gate fail-closed.** Categories are `mock_keyword_pipeline`, not
Nebius/model extraction, so this condemns keyword-category saturation,
not necessarily real extraction.

## Data + design

`baserate-eval/phase17_b_categories.py run` (offline, stdlib; copied to
`baserate-repo/src/baserate/`):

- Categories: phase-15 500-filing sample ledger (supersedes older
  extraction on overlap) ∪ phase-13 historical NVDA/AAPL/JPM ledger =
  **605 filings with ≥1 ok section, 63 tickers** (24 overlap, 3 sample
  filings with no ok section excluded).
- Saturation is the story: **mean 5.10 categories/filing**, liquidity in
  92.1%, demand 80.0%, margins 73.9%, regulation 71.6%, guidance 67.3%;
  only 107 distinct category sets; mean pairwise Jaccard **0.542**.
  Keyword presence is near-ubiquitous, so similarity weights are
  near-uniform and conditional width ≈ unconditional width.
- Test obs = extracted non-amendment filings only, identical for every
  variant: **1,768 evaluated** (35 warmup skipped), h1/h5/h20.
  Leakage purge = phase 15 (anchor strictly before `available_at`,
  train `outcome_end` < anchor, amendments excluded).
- A / B_form train on all past filings (form known for all); B_cat
  conditional trains only on past extracted filings (sparse-extraction
  design). Extracted-only-training sensitivity also reported.
- B_cat (primary): Jaccard-weighted conditional MAD width scale,
  same-ticker pool if effective n ≥ 8 else pooled (≥20), log-shrinkage
  k=20 on similarity mass, median never moves. Secondary: Jaccard⁴
  kernel, category-count bucket, form×cat product, exact-set match.
- Gate fixed before running: ship B_cat over B_form iff h1 rel ≤ −1%
  with CI upper < 0, overall rel < 0, h5 rel ≤ +0.5%, cov80 error
  within 0.05, conditioning ≥ 0.8. Negative diff = improvement.

## Results (pinball; date-cluster bootstrap 500 iters)

| variant | pinball | cov80 | width80 | pools (ticker/pooled/none) |
|---|---|---|---|---|
| A | 0.016537 | 0.708 | 0.1119 | 1419/349/– |
| B_form | 0.016527 | 0.700 | 0.1100 | 1089/658/21 |
| **B_cat** | 0.016532 | 0.706 | 0.1120 | 309/1421/38 |
| B_cat_pow4 | 0.016521 | 0.710 | 0.1127 | 252/1383/133 |
| B_count | 0.016621 | 0.686 | 0.1071 | 213/1405/150 |
| B_form_cat | 0.016526 | 0.700 | 0.1102 | 309/1438/21 |
| B_exact | 0.016543 | 0.706 | 0.1119 | 69/114/1585 |

- **B_cat vs B_form overall +0.03%, CI [−4.5e-05, +5.9e-05] — crosses
  zero. h1 +0.37% (B_cat worse where form helps), h5 +0.06%,
  h20 −0.10%, all CIs cross zero. Gate: FAIL h1 + overall →
  keep phase-15 conclusion (ship A; form h1-only).**
- B_cat vs A −0.03% CI crosses zero; B_form vs A −0.06% on this
  extracted subset (phase 15 full-sample: −0.03%, h1 −0.44% CI<0;
  here h1 −0.26% CI crosses zero — subset is ~1/4 the events).
- B_count is significantly *worse* than B_form (+0.57%, CI > 0):
  more keyword categories ≠ wider outcomes in any usable way.
  B_exact barely conditions (183/1768) — exact sets too sparse.
  B_cat_pow4 / B_form_cat ≈ B_form, CIs cross zero; exploratory only,
  not a rescue.
- B_cat scale median 1.000, p10/p90 0.916/1.061 vs B_form median 0.985,
  p10/p90 0.855/1.116 — category conditioning moves width far less
  than form does, exactly as saturation predicts.
- Sensitivity (extracted-only training, 1,701 obs): B_cat vs B_form
  −0.24% CI [−8e-05, 0.0] overall, but h1 **+0.07%** — the gain is
  h5/h20 against a weakened B_form (its training pool shrinks ~4×),
  not evidence categories beat form at production scale. Gate still
  fails on h1.
- Descriptive (in-sample, exploratory): median |h1 move| present/absent
  ratios — supply_chain 1.33, demand 1.33, litigation 1.17, but
  liquidity 0.57 (absent n=47, likely small/thin filings) and guidance
  0.88. Presence correlates with filing size/form/sector; the purged
  walk-forward above is the result, not these ratios.
- Intervals remain phase-15 uncalibrated (cov80 ~70%); phase-16
  conformal calibration is orthogonal, not applied here.

## Bug caught by tests

First shrinkage used effective n, which is scale-invariant: uniformly
dissimilar filings (all Jaccard ≈ 0.01) got full weight (scale 2.83 in
the unit test). Fixed to shrink on similarity mass (Σ weights =
equivalent identical filings); results above are post-fix.

## Tests

- `test_phase17_b_categories.py`: 9 tests (Jaccard, ledger precedence/
  union, effective-n/weighted-MAD, shrinkage direction + tiny-weight
  collapse, count bucket, purge poison, identical test obs, gate
  pass/fail-closed) — pass in `baserate-eval/` (suite 59 OK) and
  `baserate-repo/tests/` (repo 254 tests OK, `run_tests.sh` green).

## Next

Real extraction must produce *discriminating* signals — change vs
prior, direction, magnitude — not category presence. After the 3 Jan
Nebius AI Cloud proof, rerun this exact eval/anchors/gate with
model-extracted signals on the same 605 filings; the harness is ready
and the bar does not move. Full numbers:
`baserate-data/output/phase17/b_categories_63.json`.
