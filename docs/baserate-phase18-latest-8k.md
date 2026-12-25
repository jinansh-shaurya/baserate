# BaseRate phase 18 — latest 8-K per ticker, separate evidence tier (25 Dec 2026)

No card/billing/push. Demo evidence goes from one tier (latest
10-K/10-Q) to **two distinct tiers** for all 63 tickers; the 8-K tier
never overwrites or merges into the periodic filing, signals, verdict
or analogues.

## Fetch (polite, point-in-time)

`baserate-extraction/phase18_latest_8k.py` (copied to
`baserate-repo/scripts/`): EDGAR submissions metadata + primary-document
text for the 63 demo tickers at ≤3 req/s, identifying UA, sec.gov
hosts only, resumable caches (`baserate-data/output/phase18/`, texts
local — do not commit). Initial run: 63 submissions + 63 texts, 126
network requests, **0 failures**; reruns are fully cached/offline.

- Latest **non-amendment 8-K accepted on/before demo asOf
  2026-12-24** per ticker (8-K/A counted, not selected; nothing newer
  than the demo prices): **63/63**, filed 2026-10-13 → 2026-12-23.
- Items: 9.01×54, 2.02×21, 5.02×18, 8.01×16, 7.01×16, 1.01×5,
  2.03×5, others ≤2. Metadata (items, report date, accession,
  document/index URLs, sha256) in
  `baserate-extraction/output_phase18/latest8k63.jsonl`.

## Mock extraction + citations

Mock keyword extraction (`mock_keyword_8k`, not Nebius) over the
**primary document only** — furnished exhibits (e.g. Item 2.02 earnings
releases) are not fetched, disclosed in UI and ledger. Boilerplate
(forward-looking, Regulation FD/S-K, Item 404, exhibit index Item
9.01, signatures, cover text) filtered before matching; validator
extended to accept `8-K Item N.NN` sections (all three copies).

- **18 ok / 45 insufficient_evidence / 0 quarantined**, validator
  **63/63**, citations **29/29 verbatim** (≤40 words, item-labelled).
- Categories: liquidity 13, capital_allocation 6, regulation 4,
  guidance 3, competition 1, demand 1, margins 1. Honest read: most
  latest 8-Ks are officer changes / furnished releases whose substance
  sits in exhibits, so primary-document keyword yield is low — that is
  reported, not padded. Bug caught en route: summary text "8-K"
  tripped the validator's unsupported-number rule (23 quarantined);
  fixed wording, not the validator.

## Demo evidence tiers

Both frontend copies (identical `data.json`): per ticker
`evidenceTiers=[periodic_10k_q, current_8k]` + `latest8k` (filing
badge/items/dates/EDGAR links, ≤4 cited signals, status,
`widthTested=false`) and top-level `evidenceTierNote`. Frontend
renders a separate "Latest 8-K — separate evidence tier" card with
its own citation chips and explicit copy: does not change the
10-K/10-Q verdict/analogues, width effect untested, mock extraction,
exhibits not fetched; metadata-only state shown when no signal
passes. Index/method copy updated.

## QA

- New `test_phase18_latest_8k.py` (extraction + repo copies): 6 tests
  (PIT/amendment selection, verbatim + boilerplate/9.01 filtering,
  insufficient state, tier never overwrites periodic, fetcher
  allowlist/rate, live 63-ticker tier invariants).
- `run_tests.sh` QA in both copies asserts tier order, 8-K ≤ asOf,
  accession distinct from periodic, mock labels on every 8-K signal.
- Repo suite: **273 tests OK** + 15 label-pack (4 skipped) + frontend
  QA; end-product: all suites OK + 63-ticker QA. HTTP smoke: index
  200, served data.json 63 tickers / 29 8-K signals. Concurrent
  phase-18 analogues work in the same data.json preserved.

## Next

Fetch furnished exhibits for Item 2.02/7.01 (earnings/guidance
substance) under the same polite/cache rules; Nebius extraction
(post Jan-3 proof) rerun on the same 63; 8-K width test only via the
pre-registered gate machinery, never by merging tiers in the UI.
