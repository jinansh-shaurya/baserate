# BaseRate — integrated prototype

**Know the usual move before you read the filing.** Type an S&P 500 ticker, see
how much it usually moves over 1/5/20 trading days, whether its latest SEC
filing changes that picture (plain English, every claim cited verbatim), and
what happened in similar past periods. No price prediction, no buy/sell, no
CEO/employee scores. Historical ranges, not a forecast. Not financial advice.

Nebius AI Builder Hackathon · Jinansh Shah + Shaurya Sancheti · submit 11 Mar 2027
Milestones: credits/data/schema 3 Jan → A/B/C go/no-go 17 Jan → MVP 7 Feb →
freeze 21 Feb → submit 11 Mar. A = base rates only, B = + cited filing
extraction, C = + analogues (only if validation justifies it).

## The three prototypes (all verified present, 25 Dec 2026)

| Piece | Path | What it does | Verified |
|---|---|---|---|
| Frontend | `../baserate-prototype/` (`index.html`, `app.js`, `styles.css`, `data.json`) | Static page: ticker search/chips, beginner verdict card, 1/5/20-day range pills, "Show the numbers" table, filing card with citation chips, analogue cards, method/disclaimer. Sample data (NVDA/AAPL/JPM), clearly labelled. | `node --check app.js` OK; `data.json` parses |
| Quant | `../baserate-quant/` (`base_rates.py`, `test_base_rates.py`, `sample_prices.csv`, `README.md`) | Stdlib-only Python: 1/5/20-trading-day simple-return distributions from a prices CSV, point-in-time (`available_at`, fully-realised windows only). | 20 unittest tests pass |
| Extraction validator | `../baserate-extraction/` (`validator.py`, `samples.py`, `test_validator.py`, `README.md`) | Validates extracted filing-signals JSON against source text: verbatim quotes, citation presence, no directional/advice language. | 4 unittest tests pass (1 valid + 7 invalid cases) |

Run the frontend: `cd ../baserate-prototype && python3 -m http.server`
(it fetches `data.json`, so `file://` will not work).
Run quant demo: `cd ../baserate-quant && python3 base_rates.py --demo`.

## Integration plan

One offline **build step** produces the frontend's `data.json`; the browser
never computes statistics and never calls an LLM. That keeps beginner and
advanced numbers identical, makes the demo cacheable/offline-safe, and means
Nebius credits are spent in batch, not per page view.

```
prices CSV ──► base_rates.py ──► quant JSON ──┐
                                              ├─► build_data.py ──► data.json ──► frontend (static)
SEC filing ──► extraction (Nebius AI Cloud) ──► signals JSON
                    │                              ▲
                    └──► validator.py ── pass ─────┘   fail ──► quarantine / 1 repair retry
analogues.py ──► --analogues JSON ──► analogues[] + analogueSummary + filingVerdict
```

`build_data.py` is the only glue code: deterministic, template-based
verdict text (no free-form LLM in the request/build path for numbers),
quarantines tickers whose signals failed validation, and maps
analogue-engine output to frontend cards (see §3). Tests:
`python3 -m unittest test_build_data -v` (21 tests, incl. QA honesty
checks, real-engine end-to-end and CLI `--analogues`).

### 1. Quant output → frontend `data.json` schema

Quant CLI output (fractions, e.g. `typical_abs_move: 0.0512` = 5.12%):

```json
{ "ticker": "DEMO", "as_of": "2025-02-24", "last_close": 166.8023,
  "windows": { "1":  {"n":299,"p10":-0.0178,"p25":-0.0078,"p50":0.0022,"p75":0.0106,"p90":0.0211,
                      "mean":0.0018,"stdev":0.0150,"typical_abs_move":0.0092,"min":-0.0388,"max":0.0505},
               "5":  { "...": "..." }, "20": { "...": "..." } },
  "disclaimer": "Historical ranges, not a forecast. Not financial advice." }
```

Frontend `data.json` (percents, 1 decimal — `app.js` prints them directly):

```json
{ "asOf": "2026-12-25", "sample": true, "disclaimer": "…",
  "tickers": { "NVDA": {
    "ticker": "NVDA", "name": "NVIDIA", "sector": "Information Technology",
    "lastClose": 131.2,
    "verdict": "NVIDIA usually moves about ±3% in a day and ±9% in a month. …",
    "ranges": [ {"days":1,"typical":3.1,"p25":-2.1,"p75":2.4,"n":2480},
                {"days":5,"typical":5.8,"p25":-4.0,"p75":4.6,"n":2476},
                {"days":20,"typical":9.4,"p25":-6.1,"p75":9.4,"n":2461} ],
    "filing": {"type":"10-Q","filed":"2025-02-19","periodEnd":"2024-12-31","accession":"0001-25-000001","cik":null,"edgarUrl":null,"citationNote":"Sample citation — fictional accession, no EDGAR filing.","badge":"10-Q · filed 19 Feb 2025"},
    "filingVerdict": "Signals extracted — width effect untested", "widthTested": false,
    "nDisclosure": "n counts overlapping windows, not independent observations.",
    "signals": [ {"summary":"…","quote":"…","section":"MD&A","accession":"0001-25-000001","edgarUrl":null,"filed":"2025-02-19","form":"10-Q"} ],
    "analogueSummary": "In 14 similar sample cases: 8 moved more than usual, 4 about usual, 2 less",
    "analogues": [ {"date":"Mar 2023","label":"…","outcome20":11.2,"typical":8.7} ]
  } } }
```

Field mapping (the adapter's whole job for ranges):

| Frontend field | Source | Transform |
|---|---|---|
| `asOf` | quant `as_of` | as-is (build date if tickers differ; per-ticker as-of is a schema upgrade) |
| `tickers[T].ticker` | quant `ticker` | as-is; also the dict key |
| `tickers[T].lastClose` | quant `last_close` | round 2dp |
| `ranges[].days` | quant `windows` keys `"1"/"5"/"20"` | `int(key)`, sort ascending |
| `ranges[].typical` | `windows[d].typical_abs_move` | `round(x*100, 1)` — median \|return\|, the "±X%" pill |
| `ranges[].p25` / `p75` | `windows[d].p25` / `p75` | `round(x*100, 1)` (signed) |
| `ranges[].n` | `windows[d].n` | as-is — always displayed with "overlapping windows" disclosure (`overlapping`, `nNote`) |
| `ranges[].middleHalf` | `[p25, p75]` percents | asymmetric middle half shown beside typical move |
| `filing.accession/edgarUrl` | extraction `accession_number` + CIK | EDGAR index URL only for real filings with CIK; sample → `null` + fictional-accession note |
| `filingVerdict` | analogue width test | wider/narrower only from a width test (engine `--analogues` result, or `analogue_verdict`); otherwise "Signals extracted — width effect untested" |
| `verdict` | template from `ranges` | e.g. f"{name} usually moves about ±{typical_1d}% in a day and ±{typical_20d}% in a month." + filing sentence (below) |
| `name`, `sector` | ticker master (not in quant output) | join from S&P 500 constituent list; quant CSV carries only ticker/prices |
| `disclaimer` | quant `disclaimer` | as-is; drop `sample: true` only when data is real |

Not yet surfaced in the frontend (available for "Show the numbers" v2):
`p10/p50/p90/mean/stdev/min/max`, `price_rows_used`, `first_date/last_date`.
Add them to `ranges[]` as extra percent fields; `app.js` ignores unknown keys.

Adapter sketch:

```python
def to_frontend_ranges(quant):  # quant = parsed base_rates.py JSON
    return [{"days": int(d), "typical": round(w["typical_abs_move"]*100, 1),
             "p25": round(w["p25"]*100, 1), "p75": round(w["p75"]*100, 1),
             "n": w["n"]}
            for d, w in sorted(quant["windows"].items(), key=lambda kv: int(kv[0]))]
```

### 2. Validator in the extraction pipeline

Extraction output contract (what the model on Nebius AI Cloud must return):

```json
{ "ticker":"NVDA", "accession_number":"0001045810-26-000123", "filing_type":"10-Q",
  "filed_at":"2026-11-19T21:05:00Z", "period_end":"2026-10-25",
  "signals":[ {"category":"supply_chain","change_vs_prior":"unchanged",
               "summary":"Supply constraints continued to limit shipments of certain products.",
               "uncertainty_effect":"wider",
               "evidence_quote":"Supply constraints continued to limit shipments of certain products during the quarter.",
               "section":"MD&A"} ],
  "overall_uncertainty":"wider", "overall_rationale":"…" }
```

Pipeline gate — **no signal reaches `data.json` unless `validator.validate()`
passes** (`../baserate-extraction/validator.py`):

1. Section the filing (MD&A + Risk Factors), dedupe by accession number,
   diff vs prior filing. Deterministic, no model cost.
2. Extract on Nebius AI Cloud: max 5 signals, ≤250–400 output tokens,
   targeted excerpts (≤3k input tokens historical; richer 8–12k only for the
   latest filing per ticker). Cache by
   `accession + model + prompt_version + schema_version`; never re-extract.
3. Validate: required fields; ≤5 signals; `evidence_quote` verbatim in source
   (whitespace-normalized, ≤40 words); summary ≤30 words; citation present
   (quote + section + accession); no buy/sell/directional/advice language;
   every number in a summary must appear in its quote;
   `overall_uncertainty` enum, and `insufficient_evidence` if no signals.
4. Fail → one repair retry with the validator's error list → still failing:
   quarantine the filing (ticker falls back to base-rates-only, tier A view).
   Never hand-"fix" by inventing content.
5. Pass → map to frontend:
   `signals[] = {summary, quote: evidence_quote, section}` (drop
   category/change/uncertainty from display v1, keep in build artefacts);
   `filing = {type: filing_type, filed: filed_at[:10], badge: f"{filing_type} · filed {date}"}`.
   `overall_uncertainty` (`wider|narrower|unchanged|insufficient_evidence`)
   seeds the filing sentence in `verdict`, but the displayed
   `filingVerdict` chip ("Moves were bigger in similar times" / "No clear
   change" / "Not enough similar cases") must ultimately come from the
   analogue layer's width test, not the model's say-so — until analogues
   exist, label it as filing-signal based.
6. Validation before scale: 500-filing labelled sample; ship tier B only if
   verbatim-citation validity ≥98% and citation-supports-claim ≥95%
   (17 Jan A/B/C gate).

### 3. Analogues — wired into build_data.py (25 Dec 2026)

Engine: `analogues.py` (`find_analogues()`; tiered retrieval same-ticker →
sector peers → broader, `n_eff < 8` = insufficient, `n_eff < 15` =
exploratory/no verdict, wider/narrower only if width ratio ≥1.15 / ≤0.87
with bootstrap CI excluding 1.0). `build_data.py` accepts it per ticker —
`build_data(..., analogues={"NVDA": result})` or CLI
`--analogues analogues.json` (`{TICKER: find_analogues() result}`; fixture:
`golden_analogues.json`) — and maps it to the frontend:

- `analogues[]`: closest ≤6 cases by engine distance (never cherry-picked
  by outcome; cases without a 20-day outcome skipped) as
  `{date: "Aug 2024", label, outcome20: %, typical: quant 20d typical %}`
  plus provenance (`ticker/filed/accession/distance/tier/reasons/signals`);
  sector-peer cases are labelled with their ticker.
- `analogueSummary`: template text disclosing n, effective sample,
  composition (same ticker / sector peers / broader), median primary-horizon
  |move| vs typical, width ratio + 95% CI.
- `filingVerdict` + verdict sentence: **superseded by the analogue width
  test** when engine output is present ("Moves were bigger/smaller in
  similar times" / "No clear change", `widthTested: true`); without it the
  QA wording stays ("Signals extracted — width effect untested").
  `exploratory` shows cards with no wider/narrower verdict;
  `insufficient_cases` emits no cards and the honest "Not enough similar
  cases" state. `analogueMeta` carries status/verdict/n/nEff/composition/
  width ratio for QA.
- Mismatched ticker or unknown status/verdict in the analogue input raises
  `ValueError` rather than attaching another ticker's evidence. A plain
  pre-built card list is still passed through (backwards compatible).

Ship tier C only if walk-forward evaluation beats A/B out-of-sample
(17 Jan gate); until then the honest UI state remains available and no
lean is fabricated.

## Nebius AI Cloud deployment (no card, no paid billing)

Decided 25 Dec 2026 by both Jinansh and Shaurya: **no bank card, AI Cloud
promo credits only.** Token Factory billing requires a card with auto-charge
even with a promo code, so Token Factory is out unless that decision changes.
AI Cloud promo ≥$25 activates without a card, and AI Cloud alone satisfies
the hackathon tech requirement if the core AI workload (filing
extraction/inference) genuinely runs there — not a logo slide.

Facts driving the plan: Builder Program = $25 AI Cloud (+ $25 Token Factory,
$25 Tavily) per eligible member, approval up to 2 business days,
Belgium/Netherlands/India eligible; **credits expire 90 days after issuance
and are non-transferable** (no pooling — split workloads across the two
accounts); an always-on judging endpoint alone was estimated ~$43, more than
one member's $25.

Steps:

1. **Apply early, claim staggered.** Both apply to the Builder Program now
   (approval takes days), but time activation so expiry covers judging
   (ends 9 Apr 2027): one claims ~3 Jan, the other ~8–10 Jan. Record amount,
   activation date, expiry date, balance in `docs/decisions.md`; check
   balance weekly.
2. **Prove it by 3 Jan (biggest blocker).** Deploy a minimal "hello
   BaseRate" extraction job/endpoint on AI Cloud with promo credits, no card
   anywhere in the stack. Confirm quota/service limits for a no-card account
   before designing around GPU capacity.
3. **Batch, don't serve.** Extraction is an offline batch job on AI Cloud
   (tiered excerpts, cached, plan extraction spend against ~$35 of the
   combined envelope, reserve ~$10 demo/hosting + ~$5 retries/embeddings).
   Output is static `data.json`; the frontend is static files that work with
   the Nebius endpoint down (cached demo path for the ≤3-min video).
4. **Scale to zero / scheduled shutdown.** Any live endpoint runs only for
   demo + judging windows, smallest viable instance, shut down outside them.
   No always-on burn against $25 credits.
5. **Guardrails.** No card entry, no trial activation, no paid API anywhere;
   spending alerts/manual balance checks; if projected burn exceeds credits,
   cut historical extraction context before cutting citation quality; if
   Token Factory ever becomes essential, flag it as a blocker for a human
   decision — do not add a card.
6. **Submission hygiene.** Public repo (`jinansh-shaurya/baserate`, MIT,
   nobody pushes to `main` — branch → PR → approval), README with live demo
   link + Nebius architecture, ≤3-min public video, working demo link,
   submit before 11 Mar, not on the day. Never commit API keys, credit
   codes, `.env`, or full datasets.

## Build order from here

1. `build_data.py` adapter (quant JSON + validated signals → `data.json`),
   golden test on NVDA/AAPL/JPM sample + DEMO quant output.
2. Real price CSV for S&P 500 → real `ranges` (drop `sample: true` per ticker
   only when ranges + filing are both real).
3. AI Cloud hello-extraction proof (by 3 Jan) → 500-filing validation sample
   → 17 Jan A/B/C decision recorded in `docs/decisions.md`.
4. Analogue engine behind the width-ratio gate; frontend "insufficient
   cases" state until it passes.
5. Frontend v2: p10/p50/p90 in "Show the numbers", EDGAR links on citations,
   price chart with filing markers, accessibility pass (WCAG 2.2 AA).

## Honesty / limits

Survivorship bias (current S&P 500 constituents), filing lag (availability =
EDGAR acceptance timestamp, never period-end), analogue sparsity, extraction
can miss material signals. Every filing claim cites a verbatim excerpt or it
does not render. If the filing/analogue layers don't improve calibration over
base rates alone, we report that — credible negative results over inflated
alpha claims.

*Phase-3 specs behind this plan: `../baserate-phase3-jinansh-side.md`.*
