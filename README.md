# BaseRate

**Know the usual move before you read the filing.**

Type an S&P 500 ticker, see how much it usually moves over 1/5/20 trading
days, whether its latest SEC filing changes that picture (plain English,
every claim cited verbatim), and what happened in similar past periods.

No price prediction, no buy/sell recommendations, no CEO/employee scores.
Historical ranges, not a forecast. **Not financial advice.**

Built for the Nebius AI Builder Hackathon by Jinansh Shah + Shaurya Sancheti
(submission deadline 11 Mar 2027). Core AI workload is designed to run on
Nebius AI Cloud (batch extraction, promo credits only, no paid billing);
Token Factory is not required.

> **Real demo data (NVDA/AAPL/JPM), mock extraction pilot — not Nebius yet.**
> `frontend/data.json` carries real 1/5/20-day base rates as of 24 Dec 2026
> (Yahoo Finance chart API adjusted close, 10y daily — unofficial free
> source, licence/terms check still needed before submission; Stooq
> returned a bot-check) and 4 signals per ticker from its real SEC filing
> (NVDA 10-Q `0001045810-26-000101` filed 2026-12-09; AAPL 10-K
> `0000320193-26-000026` and JPM 10-Q `0001628280-26-069523`, both filed
> 2026-11-03; EDGAR-linked, verbatim quotes) selected by
> `scripts/build_pilot_signals.py` from an offline **mock keyword pilot** —
> labelled `mock_keyword_pilot` in data and UI. No Nebius inference has run
> yet. Analogues are real same-ticker prior-filing events
> (`scripts/build_real_analogues.py`) matched by ticker/form/volatility
> only, not filing content: NVDA (n=29, 20d width ratio 0.945), AAPL
> (n=37, 1.0372) and JPM (n=29, 1.1553) all "no clear change" (width
> tested; paginated EDGAR history, 44 filings/ticker back to 2016).
> Sample fixtures (`DEMO`) remain in `tests/` only.

## Quick start

```bash
./run_tests.sh                 # all tests, offline, stdlib only
./build_demo.sh                # regenerate frontend/data.json (needs ../baserate-data; else keeps committed)
cd frontend && python3 -m http.server   # open http://localhost:8000
```

Python 3.10+; no third-party dependencies. The frontend fetches
`data.json`, so `file://` will not work — serve over http.

## How it works

```
prices CSV ──► base_rates.py ──► quant JSON ──┐
                                              ├─► build_data.py ──► frontend/data.json ──► static frontend
SEC filing ──► extraction (Nebius AI Cloud)   │
               ──► signals JSON ──────────────┤
                    └──► validator.py ─ pass ─┘   fail ─► quarantine (tier-A, base rates only)
sec_ingest.py ──► filing metadata + MD&A/Risk sections (feeds extraction)
analogues.py ───► similar-case retrieval + width-ratio verdict
                  (wired via --analogues; real same-ticker filing events,
                  ticker/form/vol matching only, disclosed in the summary)
eval_harness.py ► walk-forward A/B/C ablation (go/no-go evidence)
fetch_data.py ──► free public sources (Wikipedia / Stooq / SEC EDGAR), cached
nebius_client.py ► Nebius AI Cloud batch extraction client (mock default,
                   budget guardrails, env-only config, no secrets in repo)
```

Honesty rules baked into the code:

- Point-in-time everywhere: a computation "as of D" only uses records
  available by D; filings dated after as-of are quarantined.
- Every filing claim must carry a verbatim quote found in the source text
  (validator gate); uncited or directional/buy-sell language is rejected.
- A wider/narrower verdict is only emitted when the analogue width test
  passes; extracted signals alone are labelled "width effect untested".
- Typical move = median absolute move, shown with the asymmetric middle
  half (p25–p75); `n` counts overlapping windows, disclosed as such.
- Analogues refuse to claim a verdict below effective-sample thresholds.

## Layout

```
src/baserate/   base_rates, validator, build_data, analogues, sec_ingest,
                eval_harness, nebius_client, fetch_data
scripts/        build_pilot_signals.py, build_real_analogues.py (real demo)
data/           master_real.json (ticker name/sector/CIK for the demo)
frontend/       static demo page + generated real data.json (NVDA/AAPL/JPM)
tests/          unittest suites + fixtures (sample/synthetic, labelled)
docs/           per-module design notes
```

## Configuration

Copy `.env.example` to `.env` locally (never commit `.env`). Live Nebius
mode requires `NEBIUS_API_KEY`, `NEBIUS_BASE_URL`, `NEBIUS_MODEL` from the
environment and fails loudly without them; mock mode is the default and
runs fully offline. SEC live fetching requires a `BASERATE_USER_AGENT`
contact string per SEC fair-access rules.

## Status / roadmap

- Jan 3: Nebius AI Cloud credits + no-card deployment proof
- Jan 17: A/B/C go/no-go gate (does filing context beat base rates?)
- Feb 7: MVP · Feb 21: freeze · Mar 11: submit

## Licence

MIT — see `LICENSE`.
