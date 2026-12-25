# BaseRate phase 19 — manifest + prices/base-rates scaled to all 503 (25 Dec 2026)

No card/billing/push (push handled separately). The resumable chunk
runner finished the whole universe this run: **SEC metadata 503/503,
prices 503/503, base rates 503/503, 0 failures, 0 remaining.**

## Runner

`baserate-data/phase19_scale503.py` (+ `test_phase19_scale503.py`, 7 tests):

- Universe = `constituents.csv` snapshot: 503 tickers, 500 unique CIKs
  (dual share classes share a CIK/filings — fetched once via HTTP cache,
  stored per ticker, merged dedupe by (ticker, accession); unique
  accessions reported separately so company filings aren't double-counted).
- Chunk order is sector-stratified round-robin, so any partial chunk is
  representative. `--sec-chunk/--price-chunk N` bounds a run; per-ticker
  files make reruns zero-network for completed tickers. Seeded from
  phase-14 ticker files (70 incl. 4 fetched-but-unmerged) and phase-15
  price cache (63) — prior work never refetched.
- SEC: EDGAR submissions via cached host-allowlisted client at 3 req/s
  (hard cap 5, fair-access ceiling 10). Prices: Yahoo chart adjclose
  ≤2 req/s, hard stop on 429/403 recorded (none hit).
- `output/phase19/progress.json` always counts done/remaining/failed
  against the full 503, per sector, with partial-progress warnings.

## This run (honest counts)

- SEC chunk: 433 new tickers fetched, 18,110 rows, 818 requests
  (815 network / 3 cache), 0 failed. C/GS/MS initially pagination-
  truncated at 25 pages — refetched at max_pages=100 (30 more network
  requests), now **0 truncated**.
- Price chunk: 440 new tickers fetched, 0 failed, no 429/403 stop.
- Totals: **21,142 filing rows** (21,020 unique accessions; 10-Q 15,677,
  10-K 5,194, amendments 271), 2016–2026, all 11 sectors complete
  (e.g. Industrials 83/83, Financials 77/77). Rows/ticker 1–55.
- Prices: **1,454,658 rows**, all 503 last date 2026-12-24, max 3,013
  rows/ticker (2015+). Base rates as of 2026-12-24 for all 503;
  median typical |move| **1d 0.92%, 5d 2.20%, 20d 4.76%**
  (63-ticker medians were 0.90/2.20/4.74% — stable at full scale).
  Spot checks unchanged: NVDA 1.56/3.91/8.58%, AAPL 0.86/2.25/5.52%,
  JPM 0.79/1.93/4.23%.

## Outputs (`baserate-data/output/phase19/`, ~202 MB local, do not commit caches)

- `filings_progress.jsonl` (9.9 MB) — full 503-ticker manifest
- `progress.json` — done/remaining/sector/merged counts + warnings
- `base_rates_progress.json` (952 KB) — per-ticker 1/5/20d distributions
- `tickers/<T>.jsonl`, `price_cache/<T>.json` (162 MB) — resumable caches;
  the runner reproduces them

## Caveats / thin spots (flagged, not hidden)

- Current-constituent snapshot → survivorship bias historically.
- Yahoo adjclose unofficial, licence/terms check still pending;
  predecessor series possible for recent listings/spin-offs.
- Thin filing history (<10 rows): BLK 9, FERG 9, SNDK 9, SKYD 8, Q 5,
  SN 4, FDXF/HONA/XOM 2, VYLR 1 (new CIKs/spin-offs; XOM predecessor-CIK
  issue known since phase 14). No analogue verdicts for these without
  predecessor history or pooled fallback disclosure.
- Short price history (<1,000 rows): VYLR 60, HONA 135, FDXF 148, Q 293,
  SNDK 469, GEV/SOLV/RDDT ~690, VLTO 810, SN 856 — base-rate n is small;
  overlapping windows mean n ≠ independent samples everywhere.
- Metadata + prices only: filing texts/extraction at 503 scale and the
  demo still cover 63 tickers; that's the next scale step, gated on
  Nebius extraction (Jan-3 proof), not on this manifest.

## Tests

`test_phase19_scale503` 7/7 (stratified order, dual-class dedupe,
price resume/429-stop/bad-payload-not-cached, progress counts);
with `test_expand_manifest` + `test_fetch_data`: **37 tests OK**.
