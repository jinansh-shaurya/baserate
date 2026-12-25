# BaseRate quant prototype

1/5/20-trading-day return distributions ("base rates") from a prices CSV.
Standard library only — no external or paid APIs.

## Run
```bash
python3 base_rates.py --demo                      # synthetic smoke run
python3 base_rates.py prices.csv NVDA             # JSON distributions
python3 base_rates.py prices.csv NVDA --as-of 2026-12-24 --lookback-rows 756
python3 -m unittest test_base_rates -v            # 20 tests
```

## CSV format
```csv
date,ticker,adj_close,available_at
2026-12-22,NVDA,131.20,2026-12-22T21:00:00Z
```
`available_at` optional; `close` accepted as alias for `adj_close`.

## Point-in-time rules
- As-of D uses only rows with `date <= D` and `available_at <= D`.
- A return window counts only if fully realised by D (no partial/future windows).
- Trading-day windows; simple returns on adjusted close.

## Output per window
`n, p10, p25, p50, p75, p90, mean, stdev, typical_abs_move` (median |return| —
the beginner "usually moves about ±X%"), `min, max`.

Historical ranges, not a forecast. Not financial advice.
