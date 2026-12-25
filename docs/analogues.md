# BaseRate — analogue engine

Stdlib-only Python. Retrieves historically similar filing events and asks:
*were moves after similar filings wider, narrower, or not clearly different
from this ticker's usual move?* Never direction, price targets, or buy/sell.

## Files
- `analogues.py` — engine + synthetic demo (`python3 analogues.py --demo`)
- `test_analogues.py` — 15 synthetic-data tests (`python3 -m unittest test_analogues -v`)

## How it works
1. **Point-in-time guard** — an event counts only if filed before `as_of`
   and its 20-trading-day outcome window had fully realised by then
   (business-day approximation, or explicit `outcome_end`). Duplicate
   accession numbers are deduped.
2. **Distance** — weighted blend of volatility-regime difference
   (`vol_percentile`, else log `vol_20` ratio), signal-category Jaccard
   distance (`category:direction`), filing-type and sector mismatch, VIX
   difference. Components renormalise when data is missing.
3. **Tiered retrieval** — same ticker + same filing type → same ticker →
   sector peers → broader universe, expanding only until 15 cases are in
   the pool (max 50). Matches beyond `max_distance=0.65` are refused.
   Composition (`same_ticker` / `sector_peers` / `broader`) is disclosed.
4. **Weights** — kernel `exp(-2·distance)`, capped so no single filing
   date holds >25% and no single ticker >50% of total weight.
5. **Effective sample size** — `n_eff = (Σw)² / Σw²`.
   - `n < 10` or `n_eff < 8` → `insufficient_cases` (no verdict)
   - `n_eff < 15` → `exploratory` (distribution shown, no verdict)
   - otherwise verdict allowed; p10/p90 only when `n_eff ≥ 50`
6. **Width ratio** — conditional median |move| ÷ unconditional median
   |move| per horizon (1/5/20 days), with a deterministic weighted-bootstrap
   95% CI (seeded). `wider` needs ratio ≥ 1.15 and CI entirely > 1;
   `narrower` needs ratio ≤ 0.87 and CI entirely < 1; else
   `no_clear_change`.

## Input shape
Events are dicts (or `FilingEvent`): `ticker, sector, filing_type,
filed_at, accession, vol_percentile|vol_20, vix, signals, outcomes`
where `signals` is `["guidance:raised", ...]`, a list of
`{category, direction}` (extraction-validator output shape), or a dict,
and `outcomes` is `{"1": ret, "5": ret, "20": ret}` as fractions.
Unconditional base rates accept `{horizon: {median_abs_move}}` (quant
module's `typical_abs_move` also works) or `{horizon: [returns...]}`.

## Output
JSON-serialisable dict: `status, verdict, n, n_eff, composition,
distinct_tickers/dates, horizons{1,5,20:{median,p25,p75,iqr,
median_abs_move,pct_up,pct_exceed_typical,width_ratio,width_ratio_ci,
verdict}}, cases[]` with per-case `distance, weight, tier, reasons,
signals, outcomes` — ready for the frontend analogue cards and the
`build_data.py` adapter (replace its honest empty-analogues default).

## Honesty limits
Synthetic tests only so far; business-day calendar ignores holidays;
survivorship bias if the event universe is today's S&P 500; ship the
analogue layer (tier C) only if walk-forward evaluation beats base-rate
only (tier A) out of sample.

## Weighted stats, missing data, signal disclosure (25 Dec 2026)

Horizon statistics are **weighted** percentiles/medians (distance kernel +
group caps), and the width-ratio bootstrap resamples uniformly with a
weighted median (resampling proportional to weight and weighting again
would double-count). A distance component present on one side only
(vol/signals/form/sector/VIX) scores a neutral 0.5 — missing is unknown,
not a match — while both-missing components are dropped. Every result
carries `signal_matching.mode` (`signal_matched`,
`query_only_historical_not_extracted`, `events_only_query_not_extracted`,
`none_no_signal_matching`) so vol-only matching cannot masquerade as
signal-matched analogues. Without an explicit `outcome_end`, realised-by
uses business days + a 7-day buffer (holidays would otherwise leak).
