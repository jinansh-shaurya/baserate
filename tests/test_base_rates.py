#!/usr/bin/env python3
"""Tests for base_rates.py — synthetic data only, stdlib unittest.

Run:  python3 -m unittest test_base_rates -v
  or: python3 -m pytest test_base_rates.py   (if pytest is installed)
"""
import csv
import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from baserate.base_rates import (
    PriceRow,
    base_rates,
    distribution_stats,
    forward_returns,
    load_prices_csv,
    percentile,
    ticker_prices,
)


def make_rows(prices, ticker="TEST", start=date(2026, 1, 5)):
    """Consecutive trading-day rows (skips weekends) from a price list."""
    rows, d = [], start
    for p in prices:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        rows.append(PriceRow(d, ticker, float(p)))
        d += timedelta(days=1)
    return rows


class TestPercentile(unittest.TestCase):
    def test_endpoints_and_median(self):
        s = [0.0, 10.0, 20.0, 30.0, 40.0]
        self.assertEqual(percentile(s, 0), 0.0)
        self.assertEqual(percentile(s, 50), 20.0)
        self.assertEqual(percentile(s, 100), 40.0)

    def test_linear_interpolation(self):
        # rank = 0.25 * 3 = 0.75 -> 0*0.25 + 10*0.75
        self.assertAlmostEqual(percentile([0.0, 10.0, 20.0, 30.0], 25), 7.5)

    def test_single_value_and_errors(self):
        self.assertEqual(percentile([3.5], 90), 3.5)
        with self.assertRaises(ValueError):
            percentile([], 50)
        with self.assertRaises(ValueError):
            percentile([1.0], 101)


class TestForwardReturns(unittest.TestCase):
    def test_known_returns(self):
        rows = make_rows([100, 110, 99, 99])
        r1 = forward_returns(rows, 1)
        self.assertEqual(len(r1), 3)
        self.assertAlmostEqual(r1[0], 0.10)
        self.assertAlmostEqual(r1[1], -0.10)
        self.assertAlmostEqual(r1[2], 0.0)

    def test_window_counts(self):
        rows = make_rows([100 + i for i in range(30)])
        self.assertEqual(len(forward_returns(rows, 1)), 29)
        self.assertEqual(len(forward_returns(rows, 5)), 25)
        self.assertEqual(len(forward_returns(rows, 20)), 10)
        self.assertEqual(forward_returns(rows, 30), [])

    def test_constant_growth(self):
        # +1% every day -> 5-day return is 1.01**5 - 1 for every window.
        rows = make_rows([100 * 1.01 ** i for i in range(40)])
        for r in forward_returns(rows, 5):
            self.assertAlmostEqual(r, 1.01 ** 5 - 1, places=12)

    def test_bad_window(self):
        with self.assertRaises(ValueError):
            forward_returns(make_rows([100, 101]), 0)


class TestDistributionStats(unittest.TestCase):
    def test_empty(self):
        stats = distribution_stats([])
        self.assertEqual(stats["n"], 0)
        self.assertIsNone(stats["p50"])

    def test_symmetric(self):
        stats = distribution_stats([-0.02, -0.01, 0.0, 0.01, 0.02])
        self.assertEqual(stats["n"], 5)
        self.assertAlmostEqual(stats["p50"], 0.0)
        self.assertAlmostEqual(stats["mean"], 0.0)
        self.assertAlmostEqual(stats["typical_abs_move"], 0.01)
        self.assertAlmostEqual(stats["min"], -0.02)
        self.assertAlmostEqual(stats["max"], 0.02)
        self.assertGreater(stats["stdev"], 0)


class TestPointInTime(unittest.TestCase):
    def test_future_rows_excluded(self):
        rows = make_rows([100, 101, 102, 103, 1000])  # last = future spike
        as_of = rows[3].date
        result = base_rates(rows, "TEST", as_of, windows=(1,))
        self.assertEqual(result["price_rows_used"], 4)
        self.assertEqual(result["windows"]["1"]["n"], 3)
        # The +871% future move must not appear anywhere.
        self.assertLess(result["windows"]["1"]["max"], 0.02)

    def test_window_must_be_fully_realised(self):
        rows = make_rows([100 + i for i in range(25)])
        as_of = rows[20].date  # 21 rows available
        result = base_rates(rows, "TEST", as_of, windows=(20,))
        # Only the window rows[0] -> rows[20] ends by as_of.
        self.assertEqual(result["windows"]["20"]["n"], 1)

    def test_available_at_after_as_of_excluded(self):
        rows = make_rows([100, 101, 102])
        late = PriceRow(rows[2].date, "TEST", 102.0,
                        available_at=rows[2].date + timedelta(days=3))
        rows = rows[:2] + [late]
        prices = ticker_prices(rows, "TEST", rows[2].date)
        self.assertEqual(len(prices), 2)
        # ...but it is included once as_of reaches available_at.
        prices = ticker_prices(rows, "TEST", late.available_at)
        self.assertEqual(len(prices), 3)

    def test_as_of_before_any_data(self):
        rows = make_rows([100, 101])
        result = base_rates(rows, "TEST", date(2020, 1, 1))
        self.assertEqual(result["price_rows_used"], 0)
        self.assertIsNone(result["last_close"])
        self.assertEqual(result["windows"]["20"]["n"], 0)


class TestBaseRates(unittest.TestCase):
    def test_default_windows_and_shape(self):
        rows = make_rows([100 * math.exp(0.001 * i) for i in range(60)])
        result = base_rates(rows, "test", rows[-1].date)  # case-insensitive
        self.assertEqual(result["ticker"], "TEST")
        self.assertEqual(set(result["windows"]), {"1", "5", "20"})
        self.assertEqual(result["windows"]["1"]["n"], 59)
        self.assertEqual(result["windows"]["20"]["n"], 40)
        for w in ("1", "5", "20"):
            s = result["windows"][w]
            self.assertLessEqual(s["p10"], s["p25"])
            self.assertLessEqual(s["p25"], s["p50"])
            self.assertLessEqual(s["p50"], s["p75"])
            self.assertLessEqual(s["p75"], s["p90"])

    def test_other_tickers_ignored_and_unsorted_input(self):
        rows = make_rows([100, 102, 104], ticker="AAA")
        rows += make_rows([50, 25], ticker="BBB")
        shuffled = list(reversed(rows))
        result = base_rates(shuffled, "AAA", date(2027, 1, 1), windows=(1,))
        self.assertEqual(result["price_rows_used"], 3)
        self.assertAlmostEqual(result["windows"]["1"]["min"], 104 / 102 - 1)

    def test_lookback_rows(self):
        rows = make_rows([100 + i for i in range(50)])
        result = base_rates(rows, "TEST", rows[-1].date,
                            windows=(1,), lookback_rows=10)
        self.assertEqual(result["price_rows_used"], 10)
        self.assertEqual(result["windows"]["1"]["n"], 9)


class TestCsvLoading(unittest.TestCase):
    def _write_csv(self, rows, header=("date", "ticker", "adj_close")):
        fh = tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, newline="")
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
        fh.close()
        self.addCleanup(Path(fh.name).unlink, missing_ok=True)
        return fh.name

    def test_round_trip_with_available_at(self):
        path = self._write_csv(
            [["2026-01-05", "nvda", "100.5", "2026-01-05T21:00:00Z"],
             ["2026-01-06", "NVDA", "101.5", ""]],
            header=("date", "ticker", "adj_close", "available_at"))
        rows = load_prices_csv(path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].ticker, "NVDA")  # normalised upper
        self.assertEqual(rows[0].available_at, date(2026, 1, 5))
        self.assertIsNone(rows[1].available_at)

    def test_close_alias(self):
        path = self._write_csv([["2026-01-05", "AAA", "10"]],
                               header=("date", "ticker", "close"))
        self.assertEqual(load_prices_csv(path)[0].adj_close, 10.0)

    def test_rejects_bad_data(self):
        bad_cases = [
            [["2026-01-05", "AAA", "-5"]],                    # negative price
            [["2026-01-05", "AAA", "0"]],                     # zero price
            [["2026-01-05", "AAA", "10"],
             ["2026-01-05", "AAA", "11"]],                    # duplicate day
            [["not-a-date", "AAA", "10"]],                    # bad date
        ]
        for rows in bad_cases:
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    load_prices_csv(self._write_csv(rows))

    def test_rejects_missing_columns(self):
        path = self._write_csv([["2026-01-05", "10"]],
                               header=("date", "adj_close"))
        with self.assertRaises(ValueError):
            load_prices_csv(path)


if __name__ == "__main__":
    unittest.main()
