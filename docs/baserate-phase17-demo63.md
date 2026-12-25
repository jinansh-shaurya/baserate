# BaseRate phase 17 — 63-ticker demo (25 Dec 2026)

No card/billing. Demo goes 3 → **63 tickers**, both frontend copies
(`baserate-repo/frontend/`, `baserate-end-product/frontend/`,
identical `data.json`, 552,050 bytes).

## Calibrated ranges (all 63)

`baserate-repo/scripts/build_demo_63.py` replicates phase-16
`demo_ranges` for every ticker: all-days rolling-5y (1825d) window
quantiles as of 2026-12-24 + final online-conformal factors
(`alldays_rolling5y_conformal`), median unchanged. **Replication
check exact** vs phase-16 published NVDA/AAPL/JPM calibrated ranges
(n windows, typical, all quantiles). Raw full-history base rates
(phase 15, 2015+) kept alongside; UI distinguishes the two.
Median calibrated typical |move| across 63: **1d 1.0%, 5d 2.4%,
20d 5.3%**. Backtest coverage carried per horizon (80% range:
77.2/78.4/79.7% at 1/5/20d — still under nominal, labelled).

## Latest filing signals (all 63, mock labelled)

- Latest non-amendment 10-K/10-Q per ticker from phase-14 manifest:
  58× 10-Q + 5× 10-K, filed 2026-10-01 → 2026-12-17.
- Fetched 48 missing texts from EDGAR at ≤3 req/s (15 already on
  disk, 0 failures, ~139 MB; texts stay local, do not commit).
- Extraction pipeline rerun on the 63 latest filings
  (`baserate-extraction/output_phase17/`): 126 section rows,
  **86 ok / 35 insufficient / 5 section_absent, 0 quarantined**,
  MD&A ok 63/63, validator 100%, **citations 383/383 verbatim**.
- Demo shows ≤4 category-deduped signals/ticker (251 total:
  239 `mock_keyword_pipeline` + 12 curated NVDA/AAPL/JPM
  `mock_keyword_pilot` preserved). Every record labelled mock,
  not Nebius, width effect untested.
- Honesty: 60 new tickers `widthTested=false`, filing verdict
  "Not width-tested yet", analogues not computed (empty, disclosed).
  Only NVDA/AAPL/JPM keep real vol-only analogues (n=29/37/29,
  no clear change).

## Frontend search (all 63)

Datalist carries all 63 tickers + company names; lookup accepts
ticker (incl. BF.B) or unique company-name substring; popular-chip
subset (NVDA/AAPL/JPM/XOM/CRWD/BF.B); mock-pipeline badge added;
index copy updated to 63-ticker/calibrated/mock-labelled.

## QA

- New `baserate-repo/tests/test_phase17_demo63.py`: 6 tests
  (63 tickers, calibrated monotonicity/method, mock labels +
  accession/quote checks, width honesty, search assets,
  quantile/widen units).
- `baserate-repo/run_tests.sh`: **260 tests OK** + 15 label-pack
  (4 skipped) + frontend QA (63 tickers).
- `baserate-end-product/run_tests.sh`: all suites OK + 63-ticker QA.
- HTTP smoke: index 200, served data.json 63 tickers.

## Caveats / next

Yahoo prices unofficial/licence pending; survivorship snapshot;
mock signals are plumbing, not evidence; analogues + width test
for 60 tickers and Nebius extraction (post Jan-3 proof) still open.
