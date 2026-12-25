# Phase 21 — extraction scale chunk: 2,000 filings / 500 tickers

Mock/local only (`mock_keyword_pipeline`), no Nebius spend, no card.
This is plumbing/coverage/citation proof at scale, not signal evidence.

## Universe honesty

- Periodic universe (phase-19 manifest): 21,142 rows → **21,020 unique
  accessions** (122 dual-class duplicates deduped), 503 tickers, 2016–2026.
- The 31,525 figure is the Shaurya-side 8-K universe; this chunk does
  not claim it. Cost extrapolation below keeps the pipeline's 31,525
  denominator only for comparability with earlier phases.

## Chunk

- Stratified sample **2,000 filings** (seed 21, proportional year×form,
  ticker round-robin): **500 tickers, all 11 sectors**, 2016–2026.
- Fetch: 1,926 missing texts fetched from EDGAR, **0 failures**,
  identifying UA, sec.gov-only, resumable. Rate: 3 shards × 1 req/s
  (aggregate ≤3 req/s). Fetcher fixed to request gzip — identity
  encoding was transfer-bound at ~0.5 filings/s (~3MB each); gzip +
  sharding reached ~2.9/s. Local cache now 2,582 texts / 8.4GB
  (`baserate-data/output/texts_all/`, do not commit).
- Extraction: new `phase21_scale_extract.py` — same sample/tiers/
  excerpt caps/mock extractor/validator-vs-full-text/ledger keys as
  `pipeline.py`, but 4-process parallel + incremental resumable
  ledger. 1,926 new filings in 20.9 min (92/min); single-thread
  pipeline measured ~51/min on the first 74 and would not scale.
  Equivalence + resume + chunking covered by tests.

## Results (`baserate-extraction/output_phase21_scale/`)

- 4,000 section rows: **ok 3,018**, insufficient 744
  (512 no-material-change = usable no-change, 170 short, 43 no
  keyword, 19 incorporated-by-reference), section_absent 185,
  **section_missing 49** (heading_unparsed; worst EXPE 5, URI/AIG/
  HUBB/ALLE 4), rejected_oversize 4 (COF/PANW/EQIX/CINF), quarantined 0.
- Ok-rate among present sections **79.11%** — identical to the
  500-filing phase-15 rate (79.11%), so coverage holds at 4× scale
  and across all sectors (worst Consumer Staples 169/258 rows ok,
  best Information Technology 532/608).
- MD&A ok 1,918/2,000; Risk Factors ok 1,100/2,000 (10-Q
  no-material-change dominates, as before).
- Filings with ≥1 ok section: 1,955/2,000.
- Validator pass 100%; **independent citation proof
  12,793/12,793 verbatim (100%, gate ≥98%)**, 3,762 passed section
  rows / 1,971 filings / 498 tickers, recomputed from disk
  (`citation_proof.json`, 12.2 min single-thread — parallelise next).
- Categories: liquidity 2,567, demand 2,146, margins 1,768,
  regulation 1,743, guidance 1,625, supply_chain 1,337,
  competition 873, litigation 734 (mock keyword saturation unchanged).
- Cost extrapolation (stub pricing assumptions, not a Nebius quote):
  $1.22/500 filings, $76.92/31,525. Historical excerpt max 3,002
  tokens vs 3,000 cap (rounding in token estimate, pre-existing).

## Remaining to full periodic universe

19,020 filings not yet extracted. At measured rates: fetch ~1.8h
(≤3 req/s, ~65GB more local cache) + extraction ~3.4h (4 workers).
Gate that on Jan-3 Nebius proof: if Nebius extraction replaces mock,
rerunning this exact chunk/sample first is the like-for-like check.
Section-missing 49 and oversize 4 are the extractor fix list.
