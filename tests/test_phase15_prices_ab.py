#!/usr/bin/env python3
"""Phase-15 tests: Yahoo parse, anchor leakage rules, purge, regime PIT."""
import unittest
from datetime import date, datetime, timezone

from baserate.phase15_prices_ab import (anchor_index, build_observations,
                              close_time, parse_yahoo_chart, vol_regime,
                              yahoo_symbol)


def payload(stamps, adj):
    return {"chart": {"result": [{"timestamp": stamps, "indicators": {
        "adjclose": [{"adjclose": adj}]}}], "error": None}}


class TestParse(unittest.TestCase):
    def test_nulls_dupes_and_symbol(self):
        # 2026-01-05/06/07 14:30 UTC = 09:30 ET
        base = int(datetime(2026, 1, 5, 14, 30,
                            tzinfo=timezone.utc).timestamp())
        rows, stats = parse_yahoo_chart(
            payload([base, base + 86400, base + 86400, base + 2 * 86400],
                    [100.0, None, 101.0, -1.0]), "BF.B")
        self.assertEqual([r["date"] for r in rows],
                         ["2026-01-05", "2026-01-06"])
        self.assertEqual(stats["dropped_null_or_bad"], 2)
        self.assertEqual(yahoo_symbol("BF.B"), "BF-B")

    def test_empty_chart_raises(self):
        with self.assertRaises(ValueError):
            parse_yahoo_chart({"chart": {"result": None,
                                         "error": {"code": "Not Found"}}},
                              "ZZZ")


class TestAnchorLeakage(unittest.TestCase):
    dates = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]  # Mon-Wed

    def test_after_close_filing_anchors_same_day(self):
        # Tue 2026-01-06 21:30 UTC = 16:30 ET, after close
        avail = datetime(2026, 1, 6, 21, 30, tzinfo=timezone.utc)
        self.assertEqual(anchor_index(self.dates, avail), 1)

    def test_intraday_filing_anchors_prior_day(self):
        # Tue 15:00 UTC = 10:00 ET, close not yet public -> Monday
        avail = datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(anchor_index(self.dates, avail), 0)

    def test_exactly_at_close_is_not_before(self):
        avail = close_time(date(2026, 1, 6))
        self.assertEqual(anchor_index(self.dates, avail), 0)

    def test_dst_summer_close_2000_utc(self):
        self.assertEqual(close_time(date(2026, 7, 6)).hour, 20)
        self.assertEqual(close_time(date(2026, 1, 6)).hour, 21)
        dates = [date(2026, 7, 6), date(2026, 7, 7)]
        # 20:30 UTC in July = 16:30 EDT after close -> same day
        avail = datetime(2026, 7, 6, 20, 30, tzinfo=timezone.utc)
        self.assertEqual(anchor_index(dates, avail), 0)

    def test_weekend_filing_anchors_friday(self):
        dates = [date(2026, 1, 2), date(2026, 1, 5)]  # Fri, Mon
        avail = datetime(2026, 1, 3, 15, 0, tzinfo=timezone.utc)  # Sat
        self.assertEqual(anchor_index(dates, avail), 0)


class TestBuildObservations(unittest.TestCase):
    def setUp(self):
        # 30 trading days from Mon 2026-01-05 (weekdays only)
        days, d = [], date(2026, 1, 5)
        while len(days) < 30:
            if d.weekday() < 5:
                days.append(d)
            d = date.fromordinal(d.toordinal() + 1)
        self.days = days
        self.prices = {"AAA": [(d, 100.0 + i) for i, d in enumerate(days)]}

    def filing(self, avail, form="10-Q", amend=False, acc="0001"):
        return {"ticker": "AAA", "form": form, "is_amendment": amend,
                "available_at": avail, "accession": acc}

    def test_outcome_and_purge_fields(self):
        # Filed after close on day index 5
        d5 = self.days[5]
        obs, excluded, audit = build_observations(
            self.prices,
            [self.filing(f"{d5.isoformat()}T22:00:00Z")])
        self.assertEqual(len(obs), 3)
        for o in obs:
            self.assertEqual(o.date, d5.toordinal())
            self.assertGreater(o.outcome_end, o.date)
            expected = (100 + 5 + o.horizon_days) / 105 - 1
            self.assertAlmostEqual(o.outcome, expected)
        self.assertEqual(audit["anchor_same_day_after_close_filing"], 1)

    def test_amendment_and_beyond_history_excluded(self):
        d5, dlast = self.days[5], self.days[-1]
        obs, excluded, _ = build_observations(self.prices, [
            self.filing(f"{d5.isoformat()}T22:00:00Z", amend=True),
            self.filing(f"{dlast.isoformat()}T22:00:00Z", acc="0002")])
        self.assertEqual(obs, [])
        self.assertEqual(excluded["amendment_excluded"], 1)
        self.assertEqual(excluded["outcome_beyond_price_history"], 1)

    def test_regime_uses_prior_only(self):
        vols = [0.01 + i * 0.0001 for i in range(100)] + [0.05]
        self.assertEqual(vol_regime(vols, 100), "high")  # spike at idx 100
        # Same spike in the future must not change an earlier regime:
        # idx 80: prior vols are the 80 smallest, current is the max
        # of those seen so far -> high, regardless of the future spike.
        self.assertEqual(vol_regime(vols, 80), "high")
        vols_flat = [0.02] * 61 + [0.01] + [0.09] * 10
        self.assertEqual(vol_regime(vols_flat, 61), "low")
        self.assertEqual(vol_regime([0.01] * 10, 9), "unknown")


if __name__ == "__main__":
    unittest.main()
