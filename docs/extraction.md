# BaseRate extraction validator prototype

Validates extracted SEC filing signals JSON against source filing text.

Checks: required fields, max 5 signals, verbatim evidence quote (whitespace-normalized,
≤40 words), summary ≤30 words, citation presence (quote + section + accession),
no buy/sell/directional language, unsupported numbers in summary, overall uncertainty enum.

Run tests: `python3 -m unittest test_validator -v`
CLI: `python3 validator.py extraction.json source.txt`

## Batch pipeline toward 500-filing validation (`pipeline.py`)

Mock/local only — no Nebius spend, no card, no network. Stratified
(year/form/ticker) 500-filing sample from a `filings.jsonl` manifest,
latest-per-ticker rich tier (≤12k excerpt tokens) vs historical tier
(≤3k targeted keyword-sentence excerpt, verbatim, original order),
mock keyword extraction, validator gate against the **full** filing
text, resumable `ledger.jsonl`, `quarantine.jsonl` for gate failures,
prioritised `fetch_queue.json` for sample filings whose text is not on
disk, and `report.json` (pass rate, citation validity vs ≥98% gate,
category mix, cost extrapolation to 500 / 31,525 filings).

```bash
python3 pipeline.py --filings ../baserate-data/output/filings.jsonl \
    --texts-dir ../baserate-data/output/pilot --out-dir output --sample 500
python3 -m unittest test_pipeline test_validator -v
```

25 Dec 2026 real run: manifest has 132 filings (3 tickers, shortfall
368 vs 500), 3 texts on disk, 129 in fetch queue; 6/6 sections ok,
validator pass 100%, citations 22/22 verbatim. Cost extrapolation
($2.15/500 filings) is a latest-tier upper bound until historical-tier
texts are fetched. Mock output is plumbing validation, not Nebius
extraction and not signal-quality evidence.
