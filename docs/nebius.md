# BaseRate — Nebius AI Cloud stub

Batch filing-extraction client for the Nebius AI Builder Hackathon
(Jinansh Shah + Shaurya Sancheti, submit 11 Mar 2027). This is the piece
that will run the core AI workload — cited signal extraction from SEC
filing excerpts — on **Nebius AI Cloud**, so the hackathon tech
requirement is genuinely met, not a logo slide.

**Decided constraints:** no bank card, no paid billing, AI Cloud promo
credits only ($25/member, non-transferable, 90-day expiry — claim
staggered ~3 Jan / ~8–10 Jan so expiry covers judging to 9 Apr).
Token Factory is excluded: its billing requires a card with auto-charge.

## Files

- `nebius_client.py` — stdlib-only client: env config, mock + live modes,
  batch extraction, cache, cost guardrails, CLI demo.
- `proof_harness.py` — Jan 3 proof job: manifest batch extraction,
  persistent ledger/resume, validator gate with <=1 repair retry,
  $2.50 spend cap, shutdown verification, live preflight stop rules.
- `extraction_pipeline.py` — 500-filing validation sample -> sections ->
  targeted excerpt -> mock extraction -> validator gate -> report.
- `test_nebius_client.py`, `test_proof_harness.py`,
  `test_extraction_pipeline.py` — offline unittests (no network/secrets).
- Deploy: `Dockerfile` / `docker-compose.yml` / `docs/deploy.md`
  (static demo + run-to-completion batch, scale-to-zero).
- `.env.example` — placeholder config. Copy to `.env` locally; never commit `.env`.

## Modes

- **mock (default):** deterministic, offline, no key. Keyword-matches
  excerpt sentences into validator-shaped signals with verbatim quotes, so
  the full pipeline (SEC ingest → extraction → validator → `build_data.py`
  → frontend) can be tested end to end before any credit is spent.
- **live:** POSTs to an OpenAI-compatible `/chat/completions` endpoint.
  Requires `NEBIUS_API_KEY`, `NEBIUS_BASE_URL`, `NEBIUS_MODEL` in the
  environment and fails loudly if any is missing — it never silently
  falls back to mock. The exact AI Cloud serving endpoint/model is to be
  confirmed in the 3 Jan "hello extraction" proof; no guessed endpoint is
  hard-coded as fact.

## Batch interface

```python
from nebius_client import NebiusClient, NebiusConfig, ExtractionRequest

client = NebiusClient(NebiusConfig.from_env())   # mock unless env says live
req = ExtractionRequest(ticker="NVDA", accession_number="0001045810-26-000123",
                        filing_type="10-Q", filed_at="2026-11-19T21:05:00Z",
                        excerpt="<targeted MD&A excerpt>", section="MD&A",
                        tier="latest")            # or "historical"
print(client.estimate_batch([req]))               # dry-run cost, charges nothing
results = client.extract_batch([req])             # ok / insufficient_evidence /
                                                  # skipped_budget / rejected_oversize / error
```

Output `extraction` matches the contract in
`../baserate-integrated/README.md` and must still pass
`../baserate-extraction/validator.py` before reaching the frontend
(mock output is tested against that validator). One bad filing returns
`status="error"`; it does not kill the batch.

## Cost guardrails (credits are the budget)

- **Budget cap** `BASERATE_BUDGET_USD` (default 25 = one member's credit).
  Every request is charged its worst-case estimate *before* it runs;
  work that would exceed the remaining budget is `skipped_budget`.
- **Batch caps:** `BASERATE_MAX_BATCH_USD` (default 5) and
  `BASERATE_MAX_REQUESTS_PER_BATCH` (default 500) — oversize batches raise
  `BudgetExceeded` so they get split deliberately, not by accident.
- **Tiered excerpt caps:** historical ≤3k input tokens, latest ≤12k
  (phase-3 cost model: full-text extraction of 32,801 filings was
  $253–508, targeted excerpts ~$19–39). Oversize excerpts are
  `rejected_oversize`, never silently truncated — truncation can sever
  the sentences citations must quote verbatim.
- **Output cap** 400 tokens/request, temperature 0 in live mode.
- **Cache** by `accession + model + prompt_version + schema_version`:
  repeat requests are free and never re-extracted.
- **Dry run:** `estimate_batch()` prices a batch without charging.
- Prices are planning estimates (flash-tier $0.30/$1.20 per 1M in/out);
  override via env once real AI Cloud pricing is confirmed. Plan
  extraction against ~$35 of the combined envelope, not the headline $50.

## Secrets hygiene

Config comes from the environment only. The API key never appears in
`repr()`, `config.summary()`, logs, or this repo; `.env.example` carries
empty placeholders. Never commit API keys, credit codes, or `.env`.

## Run

```bash
python3 nebius_client.py                 # mock demo: config, estimate, extraction
PYTHONPATH=src python3 -m unittest tests.test_nebius_client tests.test_proof_harness -v
```

## Next steps

1. 3 Jan: Builder Program claim (staggered), deploy minimal live
   extraction on AI Cloud with promo credits, confirm endpoint/model/
   pricing/quota for a no-card account, set env, run one real filing.
2. Wire results through `validator.py` → quarantine/repair-retry →
   `build_data.py`; persist the cache + spend ledger to disk.
3. 500-filing validation sample before scaling; 17 Jan A/B/C gate.
