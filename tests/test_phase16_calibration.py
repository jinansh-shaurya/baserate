#!/usr/bin/env python3
"""Phase 16 calibration tests: conformal math + leakage guards."""
import unittest
from datetime import date, datetime, timezone

import phase16_calibration as p16


class TestConformal(unittest.TestCase):
    def test_score_covered_is_negative(self):
        self.assertLess(p16.conformity_score(0.0, -0.02, 0.02), 0)
        self.assertAlmostEqual(p16.conformity_score(0.03, -0.02, 0.02), 0.5)
        self.assertAlmostEqual(p16.conformity_score(-0.04, -0.02, 0.02), 1.0)

    def test_adjustment_needs_min_pool(self):
        self.assertIsNone(p16.conformal_adjustment([0.0] * 50, 0.80))

    def test_adjustment_quantile_index(self):
        scores = sorted(i / 100 for i in range(100))  # 0.00..0.99
        # ceil(101*0.8)=81st smallest = 0.80
        self.assertAlmostEqual(p16.conformal_adjustment(scores, 0.80), 0.80)
        # ceil(101*0.5)=51st smallest = 0.50
        self.assertAlmostEqual(p16.conformal_adjustment(scores, 0.50), 0.50)

    def test_apply_widens_and_keeps_median_monotone(self):
        qs = {0.10: -0.04, 0.25: -0.02, 0.50: 0.0, 0.75: 0.02, 0.90: 0.04}
        out = p16.apply_conformal(qs, adj50=0.5, adj80=0.25)
        self.assertEqual(out[0.50], 0.0)
        self.assertAlmostEqual(out[0.10], -0.05)
        self.assertAlmostEqual(out[0.90], 0.05)
        self.assertAlmostEqual(out[0.25], -0.03)
        vals = [out[t] for t in p16.TAUS]
        self.assertEqual(vals, sorted(vals))

    def test_apply_negative_adjustment_can_narrow_but_stays_monotone(self):
        qs = {0.10: -0.04, 0.25: -0.02, 0.50: 0.0, 0.75: 0.02, 0.90: 0.04}
        out = p16.apply_conformal(qs, adj50=-2.0, adj80=-2.0)
        vals = [out[t] for t in p16.TAUS]
        self.assertEqual(vals, sorted(vals))
        self.assertEqual(out[0.50], 0.0)


class TestQuantiles(unittest.TestCase):
    def test_weighted_recency_shifts_toward_recent(self):
        outcomes = [0.0] * 50 + [0.10] * 50
        weights = [0.01] * 50 + [1.0] * 50
        qs = p16.predict_qs(outcomes, weights)
        self.assertGreater(qs[0.50], 0.05)

    def test_unweighted_matches_plain_quantile(self):
        qs = p16.predict_qs([float(i) for i in range(101)])
        self.assertAlmostEqual(qs[0.10], 10.0)
        self.assertAlmostEqual(qs[0.90], 90.0)


class TestLeakage(unittest.TestCase):
    def _obs(self, anchor, end, outcome, ticker="AAA", h=1, eid="e"):
        return {"date": anchor, "ticker": ticker, "horizon": h,
                "outcome": outcome, "outcome_end": end,
                "event_id": eid, "form": "10-Q"}

    def test_filing_pool_excludes_unrealised(self):
        # 40 realised train obs outcome 0; one huge obs whose outcome
        # ends ON the anchor (not < anchor) must not enter the pool.
        base = date(2020, 1, 1).toordinal()
        train = [self._obs(base + i, base + i + 1, 0.0, eid=f"t{i}")
                 for i in range(40)]
        poison = self._obs(base + 100, base + 200, 5.0, eid="poison")
        test = self._obs(base + 200, base + 201, 0.0, eid="test")
        obs = train + [poison, test]
        cache = p16.precompute_raw(obs, [test], {})
        qs = cache[("filing", None, None)][0]
        self.assertEqual(qs[0.90], 0.0)  # poison excluded

    def test_alldays_window_end_strictly_before_anchor(self):
        base = date(2020, 1, 1).toordinal()
        wins = [(base + i, 0.0) for i in range(100)]
        wins.append((base + 200, 5.0))  # ends on anchor: excluded
        windows = {("AAA", 1): wins}
        test = self._obs(base + 200, base + 201, 0.0, eid="test")
        cache = p16.precompute_raw([test], [test], windows)
        qs = cache[("alldays", None, None)][0]
        self.assertEqual(qs[0.90], 0.0)

    def test_anchor_never_uses_unpublic_close(self):
        dates = [date(2026, 1, 5), date(2026, 1, 6)]  # Mon, Tue
        # Filed Tue 15:00 UTC = 10:00 ET intraday -> anchor Monday.
        avail = datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(p16.anchor_index(dates, avail), 0)
        # Filed Tue 22:00 UTC = 17:00 ET after close -> anchor Tuesday.
        avail = datetime(2026, 1, 6, 22, 0, tzinfo=timezone.utc)
        self.assertEqual(p16.anchor_index(dates, avail), 1)


class TestSelection(unittest.TestCase):
    def test_selects_eligible_lowest_pinball(self):
        def r(c50, c80, pin):
            return {"overall": {"coverage_error_50": c50 - 0.5,
                                "coverage_error_80": c80 - 0.8,
                                "pinball": pin}}
        results = {"a": r(0.50, 0.80, 0.020), "b": r(0.51, 0.79, 0.010),
                   "c": r(0.42, 0.70, 0.005)}
        chosen, eligible = p16.select_variant(results)
        self.assertEqual(chosen, "b")  # c ineligible despite pinball
        self.assertEqual(sorted(eligible), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
