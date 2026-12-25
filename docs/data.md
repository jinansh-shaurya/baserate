# BaseRate — real-data pipeline

Free public sources only. No paid APIs, no keys, no secrets. Stdlib-only Python.

| Data | Source | Notes |
|---|---|---|
| S&P 500 constituents | Wikipedia list page (HTML table) | **Current snapshot** — survivorship bias if used historically; `snapshot_at` recorded |
| Daily prices | Stooq daily CSV (`stooq.com/q/d/l/?s=nvda.us&i=d`) | Split-adjusted close, **not** reliably dividend-adjusted; labelled `source=stooq` |
| SEC filings metadata | EDGAR `company_tickers.json` + `data.sec.gov/submissions` | `available_at` = acceptance time, never period end |

## Safety / politeness built in

- **Cache-first** (`.cache/`, body + JSON sidecar with url/fetched_at/etag/sha256);
  fresh cache = zero network. Conditional GET (ETag/Last-Modified) on revalidate.
- **Rate limits per host**: SEC 5 req/s (fair-access cap is 10), Stooq/Wikipedia
  1 req/s. 429/5xx retried with backoff, honouring `Retry-After`.
- **Host allowlist**: only `en.wikipedia.org`, `stooq.com`, `www.sec.gov`,
  `data.sec.gov` can ever be fetched.
- **Point-in-time**: prices `available_at` = end of trading day UTC; filings
  `available_at` = EDGAR `acceptanceDateTime` (missing → end of filing day,
  never fabricated earlier). Constituents carry `snapshot_at`.
- **SEC User-Agent**: EDGAR requires contact info. Set it in the environment,
  never in code:
  ```bash
  export BASERATE_USER_AGENT="BaseRate research you@example.com"
  ```

## Run

```bash
python3 fetch_data.py --dry-run --tickers NVDA,AAPL   # plan only, no network
python3 fetch_data.py --tickers NVDA,AAPL --out data  # live fetch (cached)
python3 fetch_data.py --tickers NVDA --offline        # cache only
python3 fetch_data.py --tickers NVDA --skip filings   # prices+constituents
python3 fetch_data.py --tickers NVDA --since 2024-01-01
python3 fetch_data.py --tickers JPM --since 2016-01-01  # paginated history
python3 fetch_data.py --tickers JPM --max-submission-pages 0  # recent block only
python3 -m unittest test_fetch_data -v                # offline, fixtures
```

⚠️ No `--tickers` means **all ~500 constituents** → ~500 Stooq fetches at
1/s ≈ 8+ minutes first run (cached after). Start with a few tickers.

**Submissions pagination:** EDGAR's `recent` block is not full history — for
prolific filers (JPM: tens of thousands of 424B2s) it covers only ~1 year.
Older filings live in paginated files under `filings.files`; fetch_data
follows them through the same cached/rate-limited client, dedupes by
accession, and records per-ticker provenance in `manifest.json`
(`filings_pagination`). `--since` skips pages entirely before the date;
`--max-submission-pages` (default 100, `0` = recent-only) caps pages per
ticker and truncation is flagged in manifest warnings — never silent. JPM
needs ~60 pages to reach 2016 (44 10-K/10-Q filings, 2016–2026).

## Outputs (`--out`, default `data/`)

- `constituents.csv` — `ticker,name,sector,sub_industry,cik,snapshot_at,source_url`
- `prices.csv` — `date,ticker,adj_close,available_at,source`
  (feeds `../baserate-quant/base_rates.py` directly)
- `filings.jsonl` — accession, form, filing/report dates, `available_at`,
  primary document, Archives URL (feeds `../baserate-sec` / extraction)
- `manifest.json` — provenance: every fetch (url, fetched_at, sha256,
  from_cache), row counts, and the survivorship/adjustment warnings

## Not yet (next steps)

- Filing full-text download (Archives URL is emitted; fetch via the same
  cached/rate-limited client, then `baserate-sec` section extraction).
- Historical constituent changes (Wikipedia revisions / index-change table)
  to remove survivorship bias — required before honest long-horizon eval.
- Dividend-adjusted prices if a free, licence-clean source is confirmed;
  until then say "split-adjusted close", never "total return".
- Corporate-action / ticker-change handling (e.g. FB→META) in price history.
