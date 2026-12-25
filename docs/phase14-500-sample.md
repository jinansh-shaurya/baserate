# BaseRate phase 14 — true 500-filing stratified sample (25 Dec 2026)

Mock/local only: no Nebius spend, no card, no push/post/submit.
Extraction is `mock_keyword_pipeline` plumbing validation, not Nebius
extraction and not signal-quality evidence.

## Manifest expansion (3 → 63 tickers)

`baserate-data/expand_manifest.py` (new, resumable per-ticker state,
sector-proportional ticker selection with dual-share-class CIK dedupe,
SEC metadata at 3 req/s, identifying UA from env):

- 60 new tickers selected across all 11 GICS sectors (seed 14) +
  existing NVDA/AAPL/JPM = **63 tickers**
- **2,667 filings** (10-K 656, 10-Q 1,982, amendments 29), since
  2016-01-01, years balanced 234–254/year, 0 duplicate accessions,
  0 pagination-truncated tickers, 0 fetch failures
- Resumability proven live: rerun after selection fix skipped 53
  tickers, fetched only 7 new (11 HTTP requests)
- Thinnest histories: XOM 2 filings (new CIK), TKO 13, APO 19 —
  recorded in `output/phase14/manifest_phase14.json`, not hidden
- Outputs: `baserate-data/output/phase14/filings_expanded.jsonl`,
  `manifest_phase14.json`, per-ticker files under `tickers/`
- Caveat unchanged: constituents are a current snapshot
  (survivorship bias); `available_at` = EDGAR acceptance time

## Stratified 500 sample

Sampler bug found and fixed in `baserate-extraction/pipeline.py`:
round-robin over sorted (year, form, ticker) keys filled 500 from
2016–2019 only once the manifest exceeded ~500 strata. New sampler:
proportional allocation across (year × base-form), least-sampled-ticker
round-robin within stratum, interleaved order so any fetched prefix
is representative. Regression tests added.

Sample (seed 7, `output_phase14/sample_500.json`): **500 filings,
63/63 tickers (2–9 each), 43–48 per year 2016–2026, all 11 sectors**
(Tech 81 … Communication 24), forms 10-Q 371 / 10-K 124 / amendments 5.

## Texts + extraction (full sample, chunked fetch)

- All 476 queued texts fetched from SEC EDGAR at 4 req/s
  (`fetch_queue_texts.py --min-interval 0.25`, resumable, sha256
  manifest): 0 failures, ~1.55 GB new; `texts_all/` now 608 files /
  2.3 GB — **local cache, do not commit/push**
- Chunk proof first: 224/500 texts → 360 ok sections, 1,578/1,578
  citations verbatim; then remainder fetched and ledger resumed
- Final (`output_phase14/report.json`): texts 500/500, section rows
  1,000, **ok 725, insufficient_evidence 211, section_missing 64,
  quarantined 0**, validator pass 100%, historical excerpt ≤3,000
  tokens, cost extrapolation $1.19/500 filings, $75.09/31,525
  (mock-stub pricing assumptions, not a Nebius quote)
- 487/500 filings have ≥1 ok section; insufficient is 206/211
  10-Q Risk Factors (mostly "no material changes" quarters);
  section_missing concentrates in FDX (8), WFC (7), PPL (7),
  SNA/SBAC (6) — section-extractor patterns are the next fix target

## Citation proof (independent)

`baserate-extraction/verify_citations.py` recomputes from disk, not
pipeline self-report: **3,049/3,049 evidence quotes verbatim** in the
full normalized filing texts (100%, gate ≥98%), across 936
validator-passed section rows / 498 filings / 63 tickers.
Proof: `output_phase14/citation_proof.json` (per-ticker breakdown).

## Tests

- `baserate-data`: 30 tests OK (8 new expand-manifest tests)
- `baserate-extraction`: 20 tests OK (sampler balance/prefix,
  BF.B class-share ticker fetch validation)

## Next

Human-label pack on this sample; fix section extraction for
FDX/WFC/PPL-style filings; replace mock with Nebius AI Cloud
extraction after the 3 Jan no-card proof, rerun same sample/ledger
keys with the new method for like-for-like comparison.
