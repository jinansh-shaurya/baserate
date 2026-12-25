# BaseRate — SEC ingestion prototype

Offline, stdlib-only Python. No network calls, no paid APIs. Parses SEC
EDGAR *submissions* JSON and extracts MD&A / Risk Factors sections from
filing text, feeding the extraction pipeline (`../baserate-extraction/`).

## Files

- `sec_ingest.py` — parser + section extractor + CLI
- `test_sec_ingest.py` — 22 unittest tests
- `fixtures/submissions_sample.json` — sample EDGAR-shaped fixture
  (fictional company/dates/accessions, incl. a duplicate accession, an
  8-K, a 10-Q/A amendment, and a row missing `acceptanceDateTime`)
- `fixtures/sample_filing.txt` — sample 10-Q text with table of contents,
  Item 1A Risk Factors, Item 2 MD&A (curly-apostrophe heading)

## What it does

- **Parse** EDGAR columnar submissions JSON (`filings.recent` parallel
  arrays, or older-file payloads with arrays at top level). Validates
  equal array lengths; rejects rows where availability cannot be
  established.
- **Dedupe by accession number** within a payload and across merged
  payloads (`merge_filings`, first occurrence wins). Amendments
  (`10-Q/A`) are separate records, flagged `is_amendment`.
- **Point-in-time availability:** `filed_at` / `available_at` come from
  EDGAR `acceptanceDateTime`, never `reportDate` (period end). If only a
  filing date exists, availability is conservatively end-of-day UTC.
  `is_available` / `available_as_of` / `latest_filing(as_of=...)` enforce
  it — a filing is unusable before its acceptance timestamp.
- **Filter** by form (default `10-K, 10-Q, 10-K/A, 10-Q/A`; `forms=None`
  keeps all). Sorted newest-first. Constructs the EDGAR Archives URL
  (not fetched).
- **Extract sections** `mdna` and `risk_factors` from plain text or HTML:
  handles 10-K (Item 7 / 1A) and 10-Q (Item 2 / 1A) numbering, curly
  apostrophes, and table-of-contents false headings (the occurrence with
  the longest body wins). Sections end at the next ITEM/PART heading.
  Returns heading, text, and char offsets into the normalized text for
  citation locators. Missing section → `None`, never fabricated.
- `attach_sections` adds sections + SHA-256 `text_hash` to a filing.

## Run

```bash
python3 -m unittest test_sec_ingest -v
python3 sec_ingest.py fixtures/submissions_sample.json
python3 sec_ingest.py fixtures/submissions_sample.json \
    --as-of 2026-11-01 --text fixtures/sample_filing.txt
```

## Next steps (not in this prototype)

- Live EDGAR fetch with proper User-Agent + rate limiting (SEC fair
  access), only when the team decides to pull real filings.
- Inline-XBRL / exhibit handling, `10-Q/A` → amended-accession linking.
- Hand extracted sections to the validator-gated extraction pipeline;
  cache by accession + model + prompt/schema version.
