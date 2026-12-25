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

> **Real demo data, all 503 S&P 500 tickers (phases 17–22): calibrated ranges + form/volatility analogues for every ticker (484 width-tested: 438 no clear change, 35 wider, 11 narrower; 9 exploratory, 10 insufficient); rich filing signals + latest-8-K tier for the original 63, latest-filing metadata only for the other 440, mock extraction labelled — not Nebius yet.**
> `frontend/data.json` carries real 1/5/20-day base rates as of 24 Dec 2026
> (Yahoo Finance chart API adjusted close, 10y daily — unofficial free
> source, licence/terms check still needed before submission; Stooq
> returned a bot-check) and 3–4 signals per ticker from its real SEC filing
> (NVDA 10-Q `0001045810-26-000101` filed 2026-12-09; AAPL 10-K
> `0000320193-26-000026` and JPM 10-Q `0001628280-26-069523`, both filed
> 2026-11-03; EDGAR-linked, verbatim quotes) selected by
> `scripts/build_pilot_signals.py` from an offline **mock keyword pilot** —
> labelled `mock_keyword_pilot` in data and UI. No Nebius inference has run
> yet. Analogues (phase 18, `src/baserate/phase18_analogues63.py`) are real
> same-ticker prior-filing events for all 63 tickers, matched by filing
> form + volatility only, not filing content, era-normalised width
> ratios with shrinkage + bootstrap CIs: 61 width-tested (55 no clear
> change, 5 wider, 1 narrower at 20d; median ratio 1.002), TKO
> exploratory and XOM insufficient (thin histories, no verdict).
> NVDA/AAPL/JPM all "no clear change". A separate latest-8-K tier
> (phases 18–19) shows each ticker's most recent 8-K with mock keyword
> signals from the primary document plus furnished Item 2.02/7.01
> exhibits (EX-99.x) where present: 41/63 tickers have ≥1 cited 8-K
> signal (109 exhibit + 27 primary, all verbatim-quoted), 22 are
> honestly `insufficient_evidence`. The 8-K tier never changes the
> verdict or ranges — its width effect is untested and labelled so.
> Sample fixtures (`DEMO`) remain in `tests/` only.

## Quick start

```bash
./run_tests.sh                 # all tests, offline, stdlib only
./build_demo.sh                # regenerate frontend/data.json (needs ../baserate-data; else keeps committed)
cd frontend && python3 -m http.server   # open http://localhost:8000
docker compose up demo                  # or containerised (docs/deploy.md)
docker compose --profile batch run --rm batch   # mock proof batch, exits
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
proof_harness.py ► Jan 3 proof job: ledger, validator gate, spend caps
extraction_pipeline.py ► 500-filing validation sample -> mock extraction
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
                eval_harness, nebius_client, proof_harness,
                extraction_pipeline, fetch_data,
                phase16_calibration, gate_jan17, phase15_prices_ab
Dockerfile      static demo image + batch job (command override)
docker-compose.yml  demo service + profile-gated batch, scale-to-zero
scripts/        build_pilot_signals.py, build_real_analogues.py (real demo),
                phase18_latest_8k.py, phase19_8k_exhibits.py (8-K tier)
data/           master_real.json (ticker name/sector/CIK for the demo)
frontend/       static demo page + generated real data.json (503 tickers, phases 17–23)
label-pack-60/  60-filing blind label pack (stage A/B sheets, scoring)
tests/          unittest suites + fixtures (sample/synthetic, labelled)
docs/           per-module design notes + per-phase reports
.github/        CI: offline test suite on Python 3.10 + 3.12 (no secrets)
```

## Configuration

Copy `.env.example` to `.env` locally (never commit `.env`). Live Nebius
mode requires `NEBIUS_API_KEY`, `NEBIUS_BASE_URL`, `NEBIUS_MODEL` from the
environment and fails loudly without them; mock mode is the default and
runs fully offline. SEC live fetching requires a `BASERATE_USER_AGENT`
contact string per SEC fair-access rules.

## Status / roadmap

- Done (25 Dec 2026): 503-ticker calibrated demo (conformal factors
  63-fit, not re-fit at scale), real analogues with width verdicts for
  all 503, rich signals + latest-8-K/furnished-exhibit tier for 63,
  60-filing label pack, 288 offline tests + CI. Extraction is still
  mock keyword (63) / none yet (440), labelled in data and UI; no
  Nebius inference yet.
- Jan 3: Nebius AI Cloud credits + no-card deployment proof
- Jan 17: A/B/C go/no-go gate (does filing context beat base rates?)
- Feb 7: MVP · Feb 21: freeze · Mar 11: submit

## Licence

MIT — see `LICENSE`.
