#!/usr/bin/env python3
"""
BaseRate quant prototype — 1/5/20-trading-day return distributions.

No external / paid APIs. Standard library only.

Point-in-time rules (enforced here, tested in test_base_rates.py):
  1. A distribution "as of D" uses only price rows with date <= D and,
     when supplied, available_at <= D.
  2. A forward-return window counts only if it is fully realised by D:
     both its start and end trading days are <= D. No partial windows,
     no future outcomes leaking into a historical distribution.
  3. Windows are trading-day windows over the rows present for that
     ticker (weekends/holidays simply have no rows), never calendar days.
  4. Returns are simple returns on adjusted close:
         r = adj_close[t + window] / adj_close[t] - 1
     Simple (not log) returns, for beginner-readable display.

CSV format (header required):
    date,ticker,adj_close[,available_at]
    2026-12-22,NVDA,131.20
    2026-12-23,NVDA,133.05,2026-12-23T21:00:00Z

`close` is accepted as an alias for `adj_close` (adjusted preferred).
`available_at` may be a date or ISO-8601 datetime; only its date part
is compared against as_of (conservative: same-day availability counts).
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Optional, Sequence

DEFAULT_WINDOWS = (1, 5, 20)


@dataclass(frozen=True, order=True)
class PriceRow:
    date: date
    ticker: str
    adj_close: float
    available_at: Optional[date] = None

    def is_available_by(self, as_of: date) -> bool:
        if self.date > as_of:
            return False
        if self.available_at is not None and self.available_at > as_of:
            return False
        return True


def _parse_date(value: str) -> date:
    value = value.strip()
    # Accept YYYY-MM-DD and ISO datetimes (take the date part).
    return date.fromisoformat(value[:10])


def load_prices_csv(path: str | Path) -> list[PriceRow]:
    """Load and validate a prices CSV. Raises ValueError on bad data."""
    rows: list[PriceRow] = []
    seen: set[tuple[str, date]] = set()
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise ValueError("CSV has no header row")
        fields = {f.strip().lower() for f in reader.fieldnames if f}
        price_col = "adj_close" if "adj_close" in fields else (
            "close" if "close" in fields else None
        )
        if price_col is None or "date" not in fields or "ticker" not in fields:
            raise ValueError(
                "CSV must have date,ticker,adj_close columns "
                f"(got: {sorted(fields)})"
            )
        for lineno, raw in enumerate(reader, start=2):
            row = {(k or "").strip().lower(): (v or "").strip()
                   for k, v in raw.items()}
            if not any(row.values()):
                continue  # skip blank lines
            try:
                d = _parse_date(row["date"])
                ticker = row["ticker"].upper()
                price = float(row[price_col])
            except (ValueError, KeyError) as exc:
                raise ValueError(f"line {lineno}: bad row {raw!r}") from exc
            if not ticker:
                raise ValueError(f"line {lineno}: empty ticker")
            if not math.isfinite(price) or price <= 0:
                raise ValueError(
                    f"line {lineno}: adj_close must be positive, got {price}"
                )
            avail = row.get("available_at") or None
            available_at = _parse_date(avail) if avail else None
            key = (ticker, d)
            if key in seen:
                raise ValueError(f"line {lineno}: duplicate {ticker} {d}")
            seen.add(key)
            rows.append(PriceRow(d, ticker, price, available_at))
    rows.sort(key=lambda r: (r.ticker, r.date))
    return rows


def ticker_prices(
    rows: Iterable[PriceRow], ticker: str, as_of: date
) -> list[PriceRow]:
    """Rows for one ticker available by as_of, sorted by date."""
    ticker = ticker.upper()
    out = [r for r in rows
           if r.ticker == ticker and r.is_available_by(as_of)]
    out.sort(key=lambda r: r.date)
    return out


def forward_returns(prices: Sequence[PriceRow], window: int) -> list[float]:
    """
    Simple forward returns over `window` trading days.

    `prices` must already be point-in-time filtered (see ticker_prices):
    every window returned here ends on a row in `prices`, so if the last
    row is <= as_of, every outcome was realised by as_of. That is the
    leakage guard — do not pass unfiltered future rows in.
    """
    if window < 1:
        raise ValueError("window must be >= 1 trading day")
    return [
        prices[i + window].adj_close / prices[i].adj_close - 1.0
        for i in range(len(prices) - window)
    ]


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile, q in [0, 100]."""
    if not sorted_values:
        raise ValueError("percentile of empty sequence")
    if not 0.0 <= q <= 100.0:
        raise ValueError("q must be in [0, 100]")
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (q / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_values[int(rank)]
    frac = rank - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def distribution_stats(returns: Sequence[float]) -> dict:
    """Summary stats for one return distribution. n=0 -> all None."""
    n = len(returns)
    if n == 0:
        return {"n": 0, "p10": None, "p25": None, "p50": None,
                "p75": None, "p90": None, "mean": None, "stdev": None,
                "typical_abs_move": None, "min": None, "max": None}
    s = sorted(returns)
    return {
        "n": n,
        "p10": percentile(s, 10),
        "p25": percentile(s, 25),
        "p50": percentile(s, 50),
        "p75": percentile(s, 75),
        "p90": percentile(s, 90),
        "mean": statistics.fmean(s),
        # Sample stdev; undefined for n=1 -> 0.0 (single observation).
        "stdev": statistics.stdev(s) if n > 1 else 0.0,
        # Median absolute move: the beginner "usually moves about ±X%".
        "typical_abs_move": percentile(sorted(abs(r) for r in s), 50),
        "min": s[0],
        "max": s[-1],
    }


def base_rates(
    rows: Iterable[PriceRow],
    ticker: str,
    as_of: date,
    windows: Sequence[int] = DEFAULT_WINDOWS,
    lookback_rows: Optional[int] = None,
) -> dict:
    """
    Base-rate distributions for `ticker` as of `as_of`.

    lookback_rows: if set, only the most recent N price rows (by as_of)
    feed the distributions. None = all available history.
    """
    prices = ticker_prices(rows, ticker, as_of)
    if lookback_rows is not None:
        if lookback_rows < 1:
            raise ValueError("lookback_rows must be >= 1")
        prices = prices[-lookback_rows:]
    return {
        "ticker": ticker.upper(),
        "as_of": as_of.isoformat(),
        "price_rows_used": len(prices),
        "first_date": prices[0].date.isoformat() if prices else None,
        "last_date": prices[-1].date.isoformat() if prices else None,
        "last_close": prices[-1].adj_close if prices else None,
        "windows": {
            str(w): distribution_stats(forward_returns(prices, w))
            for w in windows
        },
        "disclaimer": "Historical ranges, not a forecast. Not financial advice.",
    }


def _demo_rows() -> list[PriceRow]:
    """Deterministic synthetic series for a no-data smoke run."""
    import random
    from datetime import timedelta

    rng = random.Random(42)
    rows, price, d = [], 100.0, date(2024, 1, 2)
    while len(rows) < 300:
        if d.weekday() < 5:  # trading days only
            price *= 1.0 + rng.gauss(0.0005, 0.015)
            rows.append(PriceRow(d, "DEMO", round(price, 4)))
        d += timedelta(days=1)
    return rows


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("csv", nargs="?", help="prices CSV (omit with --demo)")
    ap.add_argument("ticker", nargs="?", default="DEMO")
    ap.add_argument("--as-of", help="YYYY-MM-DD (default: last date in data)")
    ap.add_argument("--windows", default="1,5,20",
                    help="comma-separated trading-day windows")
    ap.add_argument("--lookback-rows", type=int, default=None)
    ap.add_argument("--demo", action="store_true",
                    help="run on built-in synthetic data")
    args = ap.parse_args(argv)

    if args.demo:
        rows = _demo_rows()
    elif args.csv:
        rows = load_prices_csv(args.csv)
    else:
        ap.error("give a prices CSV or --demo")

    ticker = args.ticker.upper()
    if args.as_of:
        as_of = _parse_date(args.as_of)
    else:
        dates = [r.date for r in rows if r.ticker == ticker]
        if not dates:
            print(f"no rows for ticker {ticker}", file=sys.stderr)
            return 1
        as_of = max(dates)
    windows = tuple(int(w) for w in args.windows.split(",") if w.strip())
    result = base_rates(rows, ticker, as_of, windows, args.lookback_rows)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
