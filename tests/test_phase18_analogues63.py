"""Phase 18 tests: strict anchor, PIT typical, shrinkage/verdict honesty,
thin-history insufficient state. Offline, synthetic only."""
import math
import unittest
from datetime import date, timedelta

from baserate import phase18_analogues63 as p18


def business_days(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class TestPrimitives(unittest.TestCase):
    def test_anchor_intraday_uses_prior_close(self):
        dates = business_days(date(2026, 11, 2), 10)  # Mon 2026-11-02
        # Filed Wed 2026-11-04 15:00 UTC = 10:00 ET (EST): Wed close not public.
        idx = p18.anchor_index(dates, p18.parse_available("2026-11-04T15:00:00Z"))
        self.assertEqual(dates[idx], date(2026, 11, 3))
        # Filed Wed 22:00 UTC = 17:00 ET, after close: Wed anchor.
        idx = p18.anchor_index(dates, p18.parse_available("2026-11-04T22:00:00Z"))
        self.assertEqual(dates[idx], date(2026, 11, 4))

    def test_anchor_dst_summer(self):
        dates = business_days(date(2026, 7, 6), 10)
        # 20:30 UTC = 16:30 EDT, after close -> same day.
        idx = p18.anchor_index(dates, p18.parse_available("2026-07-08T20:30:00Z"))
        self.assertEqual(dates[idx], date(2026, 7, 8))
        # 19:30 UTC = 15:30 EDT, before close -> prior day.
        idx = p18.anchor_index(dates, p18.parse_available("2026-07-08T19:30:00Z"))
        self.assertEqual(dates[idx], date(2026, 7, 7))

    def test_rolling_typical_ignores_future_prices(self):
        dates = business_days(date(2020, 1, 1), 400)
        prices = [(d, 100.0 * (1.001 ** i)) for i, d in enumerate(dates)]
        base = p18.rolling_typical(prices, 300, 20)
        poisoned = prices[:301] + [(d, c * 10) for d, c in prices[301:]]
        self.assertEqual(base, p18.rolling_typical(poisoned, 300, 20))
        self.assertAlmostEqual(base, 1.001 ** 20 - 1, places=9)

    def test_shrinkage_and_verdict_gate(self):
        self.assertAlmostEqual(p18.shrink_ratio(2.0, 20), math.sqrt(2))
        self.assertLess(p18.shrink_ratio(2.0, 5), p18.shrink_ratio(2.0, 50))
        # Raw ratio big but shrunk below threshold -> no claim.
        self.assertEqual(p18.verdict_for("ok", 1.10, [1.2, 2.0]),
                         "no_clear_change")
        # CI crosses 1 -> no claim even if shrunk passes.
        self.assertEqual(p18.verdict_for("ok", 1.30, [0.9, 1.8]),
                         "no_clear_change")
        self.assertEqual(p18.verdict_for("ok", 1.30, [1.05, 1.8]), "wider")
        self.assertEqual(p18.verdict_for("ok", 0.80, [0.6, 0.95]), "narrower")
        # Thin pool never verdicts.
        self.assertEqual(p18.verdict_for("exploratory", 2.0, [1.5, 3.0]),
                         "exploratory")
        self.assertEqual(p18.verdict_for("insufficient_cases", 2.0, [1.5, 3.0]),
                         "insufficient_cases")


def synthetic(n_filings, vol=0.01):
    dates = business_days(date(2015, 1, 1), 3000)
    closes, px = [], 100.0
    for i in range(len(dates)):
        px *= 1 + (vol if i % 2 else -vol)
        closes.append(px)
    prices = list(zip(dates, closes))
    filings = []
    for k in range(n_filings):
        d = dates[400 + 60 * k]
        filings.append({
            "ticker": "TEST", "accession": f"acc-{k}", "form": "10-Q",
            "is_amendment": False, "filing_date": d.isoformat(),
            "available_at": f"{d.isoformat()}T22:00:00Z",
        })
    return filings, prices


class TestBuildTicker(unittest.TestCase):
    def test_thin_history_insufficient_not_width_tested(self):
        filings, prices = synthetic(3)
        b = p18.build_ticker("TEST", filings, prices, sector="Tech")
        self.assertEqual(b["status"], "insufficient_cases")
        self.assertFalse(b["widthTested"])
        self.assertEqual(b["meta"]["appliedScale"], 1.0)
        self.assertIn("not by filing content", p18.summary_text("TEST", b))

    def test_enough_history_ok_and_cards_real(self):
        filings, prices = synthetic(40)
        b = p18.build_ticker("TEST", filings, prices, sector="Tech")
        self.assertEqual(b["status"], "ok")
        self.assertTrue(b["widthTested"])
        self.assertGreaterEqual(b["meta"]["n"], 15)
        self.assertTrue(b["cards"])
        self.assertTrue(all(c["ticker"] == "TEST" for c in b["cards"]))
        self.assertEqual(b["meta"]["signalMatching"], "none_no_signal_matching")
        # Query itself never in pool.
        self.assertNotIn("acc-39", [c["accession"] for c in b["cards"]])

    def test_amendments_and_future_excluded(self):
        filings, prices = synthetic(40)
        filings.append({**filings[-1], "accession": "acc-amend",
                        "form": "10-Q/A", "is_amendment": True})
        b = p18.build_ticker("TEST", filings, prices, sector="Tech",
                             query_accession="acc-39")
        self.assertNotIn("acc-amend", [c["accession"] for c in b["cards"]])
        self.assertEqual(b["meta"]["query"]["accession"], "acc-39")


if __name__ == "__main__":
    unittest.main()
