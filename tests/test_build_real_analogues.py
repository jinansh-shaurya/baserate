#!/usr/bin/env python3
"""Tests for build_real_analogues.py: anchor/outcome math, point-in-time vol
percentile (no look-ahead), prior-filings-only same-ticker pool, and the
real JPM/NVDA/AAPL results on the paginated sibling filing history."""
import unittest
from datetime import date, timedelta
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_real_analogues as bra

HERE = Path(__file__).resolve().parent
DATA = HERE.parent.parent / "baserate-data" / "output"


def business_days(start, n):
    days, d = [], start
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


def synthetic_prices(n=220, start=date(2020, 1, 6)):
    """Deterministic closes with varying daily returns (vol regime shifts)."""
    days = business_days(start, n)
    closes, price = [], 100.0
    for i in range(n):
        if i:
            price *= 1.0 + 0.004 * ((i * 7) % 5 - 2) + (0.01 if i > 150 else 0.0)
        closes.append(price)
    return list(zip(days, closes))


def filing(ticker, filed, form="10-Q", accession=None):
    return {"ticker": ticker, "form": form, "filing_date": filed.isoformat(),
            "accession": accession or f"acc-{filed.isoformat()}"}


class TestAnchorAndOutcomes(unittest.TestCase):
    def test_anchor_is_last_trading_day_on_or_before_filing(self):
        prices = synthetic_prices()
        dates = [d for d, _ in prices]
        friday = next(d for d in dates if d.weekday() == 4)
        saturday = friday + timedelta(days=1)
        self.assertEqual(dates[bra.anchor_index(dates, saturday)], friday)
        self.assertEqual(dates[bra.anchor_index(dates, friday)], friday)
        self.assertIsNone(bra.anchor_index(dates, dates[0] - timedelta(days=1)))

    def test_outcome_math_exact(self):
        closes = [100.0] * 40
        closes[10], closes[11], closes[15], closes[30] = 100.0, 110.0, 90.0, 125.0
        out = bra.outcomes_at(closes, 10)
        self.assertAlmostEqual(out["1"], 0.10)
        self.assertAlmostEqual(out["5"], -0.10)
        self.assertAlmostEqual(out["20"], 0.25)

    def test_event_outcome_end_explicit_and_as_of_guard(self):
        prices = synthetic_prices()
        vols = bra.trailing_vols([c for _, c in prices])
        filed = prices[100][0]
        event, reason = bra.build_event(filing("TEST", filed), prices, vols,
                                        "Sector", prices[-1][0])
        self.assertIsNone(reason)
        self.assertEqual(event["outcome_end"], prices[120][0].isoformat())
        self.assertEqual(event["signals"], [])
        # Outcome window not yet realised by as_of -> excluded, not padded.
        event, reason = bra.build_event(filing("TEST", filed), prices, vols,
                                        "Sector", prices[110][0])
        self.assertIsNone(event)
        self.assertEqual(reason, "outcome_not_realised_by_as_of")


class TestVolPercentilePointInTime(unittest.TestCase):
    def test_no_lookahead_future_prices_do_not_change_percentile(self):
        prices = synthetic_prices()
        closes = [c for _, c in prices]
        idx = 180
        before = bra.vol_percentile(bra.trailing_vols(closes), idx)
        shocked = closes[:idx + 1] + [c * 3.0 for c in closes[idx + 1:]]
        after = bra.vol_percentile(bra.trailing_vols(shocked), idx)
        self.assertIsNotNone(before)
        self.assertEqual(before, after)

    def test_requires_60_prior_vol_observations(self):
        prices = synthetic_prices()
        vols = bra.trailing_vols([c for _, c in prices])
        # First defined vol is at index 20; index 50 has only 30 prior obs.
        self.assertIsNone(bra.vol_percentile(vols, 50))
        self.assertIsNotNone(bra.vol_percentile(vols, 100))


class TestPriorFilingsOnly(unittest.TestCase):
    def test_pool_is_prior_same_ticker_only_query_excluded(self):
        prices = synthetic_prices()
        as_of = prices[-1][0]
        filings = [filing("TEST", prices[i][0]) for i in (60, 90, 120, 150)]
        filings.append(filing("TEST", prices[190][0], accession="acc-query"))
        filings.append(filing("TEST", as_of + timedelta(days=30),
                              accession="acc-future"))  # after as_of: not query
        result = bra.build_ticker_analogues(
            "TEST", filings, prices, "Sector",
            {str(h): {"typical_abs_move": 0.02} for h in (1, 5, 20)}, as_of)
        self.assertEqual(result["query"]["accession"], "acc-query")
        self.assertEqual(result["query"]["signals"], [])
        self.assertEqual(result["event_pool"]["prior_filings_considered"], 4)
        self.assertTrue(result["event_pool"]["same_ticker_only"])
        self.assertTrue(all(c["ticker"] == "TEST" for c in result["cases"]))
        self.assertNotIn("acc-query", [c["accession"] for c in result["cases"]])
        self.assertEqual(result["method"],
                         "filing_event_vol_only_no_signal_matching")
        self.assertIn("not signal/content similarity", result["method_note"])


@unittest.skipUnless((DATA / "filings.jsonl").exists(),
                     "sibling baserate-data output not present")
class TestRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        master = json.loads((HERE.parent / "data" / "master_real.json").read_text())
        cls.results = bra.build_all(DATA, master, date(2026, 12, 24))

    def test_queries_are_latest_filings(self):
        expected = {"NVDA": "0001045810-26-000101",
                    "AAPL": "0000320193-26-000026",
                    "JPM": "0001628280-26-069523"}
        for ticker, accession in expected.items():
            self.assertEqual(self.results[ticker]["query"]["accession"], accession)

    def test_real_results_not_padded_with_other_tickers(self):
        # Paginated EDGAR history: 44 filings/ticker, 43 prior, 39 usable.
        expected = {  # ticker: (n, n_eff, 20d width_ratio)
            "NVDA": (29, 25.7, 0.9908),
            "AAPL": (37, 32.87, 1.0498),
            "JPM": (29, 27.26, 1.1387)}
        for ticker, (n, n_eff, ratio) in expected.items():
            r = self.results[ticker]
            self.assertEqual(r["status"], "ok", ticker)
            self.assertEqual(r["verdict"], "no_clear_change", ticker)
            self.assertEqual(r["n"], n, ticker)
            self.assertEqual(r["n_eff"], n_eff, ticker)
            self.assertEqual(r["horizons"]["20"]["width_ratio"], ratio, ticker)
            self.assertEqual(r["event_pool"]["prior_filings_considered"], 43, ticker)
            self.assertEqual(r["event_pool"]["events_usable"], 39, ticker)
            self.assertEqual(set(r["composition"]), {"same_ticker"}, ticker)
            self.assertTrue(all(c["ticker"] == ticker for c in r["cases"]), ticker)

    def test_all_cases_same_ticker_with_real_accessions(self):
        real = {row["accession"] for rows in bra.load_filings(
            DATA / "filings.jsonl").values() for row in rows}
        for ticker, result in self.results.items():
            self.assertEqual(set(result["composition"]), {"same_ticker"})
            for case in result["cases"]:
                self.assertEqual(case["ticker"], ticker)
                self.assertIn(case["accession"], real)
                self.assertEqual(case["signals"], [])


if __name__ == "__main__":
    unittest.main()
