#!/usr/bin/env python3
import math
import unittest

from baserate.eval_harness import (Observation, evaluate, pinball_loss,
                          predict_quantiles, quantile,
                          synthetic_observations, weighted_quantile)


def obs(day, outcome, ticker="NVDA", horizon=5, signal="unchanged", regime="normal"):
    return Observation(date=day, ticker=ticker, horizon_days=horizon,
                       outcome=outcome, signal=signal, regime=regime)


class TestQuantilePinball(unittest.TestCase):
    def test_quantile_interpolation(self):
        self.assertEqual(quantile([0, 10], 0.5), 5)
        self.assertEqual(quantile([1, 2, 3, 4], 0.25), 1.75)
        self.assertEqual(quantile([42], 0.9), 42)

    def test_pinball_known_values(self):
        # outcome above q: tau * diff ; below: (1-tau) * |diff|
        self.assertAlmostEqual(pinball_loss(10, 8, 0.9), 1.8)
        self.assertAlmostEqual(pinball_loss(6, 8, 0.9), 0.2)
        self.assertAlmostEqual(pinball_loss(8, 8, 0.5), 0.0)

    def test_predict_quantiles_ordered(self):
        qs = predict_quantiles([0.05, -0.02, 0.01, 0.0, 0.10])
        vals = [qs[t] for t in sorted(qs)]
        self.assertEqual(vals, sorted(vals))


class TestWalkForward(unittest.TestCase):
    def test_no_lookahead_future_spike_excluded(self):
        # 40 calm training events, then a huge future outcome; the first
        # evaluated prediction must not use outcomes from its own future.
        data = [obs(d * 10, 0.01) for d in range(40)]
        data.append(obs(1000, 5.0))          # extreme, far future
        data.append(obs(1010, 0.01))
        result = evaluate(data, min_train=10, min_conditional=5)
        first = result["predictions"][0]
        self.assertLess(first["tiers"]["A"]["quantiles"]["0.9"], 0.1)

    def test_purge_overlapping_horizon(self):
        # Training event at day 100 with 20d horizon must not train a
        # test event at day 110 (outcome window not yet realised).
        data = [obs(d, 0.0, horizon=20) for d in range(0, 100, 5)]
        data.append(obs(100, 9.0, horizon=20))   # overlapping poison
        data.append(obs(110, 0.0, horizon=20))
        result = evaluate(data, min_train=5, min_conditional=3)
        at_110 = [p for p in result["predictions"] if p["date"] == 110][0]
        self.assertLess(at_110["tiers"]["A"]["quantiles"]["0.9"], 1.0)

    def test_warmup_skipped_and_counts(self):
        data = [obs(d * 10, 0.01 * ((d % 3) - 1)) for d in range(50)]
        result = evaluate(data, min_train=30, min_conditional=5)
        self.assertEqual(result["n_observations"], 50)
        self.assertGreater(result["n_skipped_warmup"], 0)
        self.assertEqual(result["n_evaluated"] + result["n_skipped_warmup"], 50)
        for tier in "ABC":
            self.assertEqual(result["tiers"][tier]["n"], result["n_evaluated"])

    def test_coverage_perfect_when_outcome_inside(self):
        # Constant outcome 0: every interval is [0,0], coverage = 1.
        data = [obs(d * 10, 0.0) for d in range(60)]
        result = evaluate(data, min_train=10, min_conditional=5)
        for tier in "ABC":
            self.assertEqual(result["tiers"][tier]["coverage_50"], 1.0)
            self.assertEqual(result["tiers"][tier]["coverage_80"], 1.0)
            self.assertEqual(result["tiers"][tier]["pinball"], 0.0)

    def test_fallback_when_conditional_thin(self):
        data = [obs(d * 10, 0.01, signal="unchanged") for d in range(60)]
        data.append(obs(1000, 0.02, signal="wider", regime="high"))
        result = evaluate(data, min_train=10, min_conditional=8)
        last = result["predictions"][-1]
        self.assertTrue(last["tiers"]["B"]["fell_back"])
        self.assertTrue(last["tiers"]["C"]["fell_back"])


class TestSynthetic(unittest.TestCase):
    def test_synthetic_deterministic_and_signal_helps(self):
        a = synthetic_observations(seed=7)
        b = synthetic_observations(seed=7)
        self.assertEqual(a, b)
        result = evaluate(a, min_train=30, min_conditional=8)
        tiers = result["tiers"]
        # Signal/regime truly scale sigma in the generator, so B and C
        # should beat A on pinball given this much data.
        self.assertLess(tiers["B"]["pinball"], tiers["A"]["pinball"])
        self.assertLess(tiers["C"]["pinball"], tiers["A"]["pinball"])
        # Coverage should be in a sane band, not degenerate.
        for tier in "ABC":
            self.assertTrue(0.3 < tiers[tier]["coverage_50"] < 0.7, tier)
            self.assertTrue(0.6 < tiers[tier]["coverage_80"] < 0.95, tier)
        self.assertEqual(set(result["by_horizon"]), {"1", "5", "20"})

    def test_invalid_observation_rejected(self):
        with self.assertRaises(ValueError):
            obs(0, float("nan"))
        with self.assertRaises(ValueError):
            Observation(date=0, ticker="X", horizon_days=0, outcome=0.0)




class TestWidthOnlyAndGate(unittest.TestCase):
    def test_bc_never_move_median(self):
        # Signal groups have opposite drifts; B/C must not chase direction.
        data = []
        for d in range(0, 400, 5):
            data.append(obs(d, 0.05, signal="wider", regime="high"))
            data.append(obs(d, -0.05, signal="narrower", regime="low"))
            data.append(obs(d, 0.0, signal="unchanged", regime="normal"))
        result = evaluate(data, min_train=10, min_conditional=5,
                          bootstrap_iters=50)
        for p in result["predictions"]:
            medians = {p["tiers"][t]["quantiles"]["0.5"] for t in "ABC"}
            self.assertEqual(len(medians), 1, p)

    def test_outcome_end_purge_beats_horizon_approximation(self):
        # Calendar dates: train at day 100, horizon 5, but outcome actually
        # closes day 130 (weekends/holidays). Test at 120 must not use it.
        data = [obs(d, 0.0, horizon=5) for d in range(0, 100, 5)]
        data.append(Observation(date=100, ticker="NVDA", horizon_days=5,
                                outcome=9.0, outcome_end=130))
        data.append(obs(120, 0.0, horizon=5))
        result = evaluate(data, min_train=5, min_conditional=3,
                          bootstrap_iters=0)
        at_120 = [p for p in result["predictions"] if p["date"] == 120][0]
        self.assertLess(at_120["tiers"]["A"]["quantiles"]["0.9"], 1.0)

    def test_duplicate_event_id_dropped(self):
        data = [Observation(date=d * 10, ticker="NVDA", horizon_days=5,
                            outcome=0.01, event_id=f"acc-{d}")
                for d in range(40)]
        data.append(Observation(date=5, ticker="NVDA", horizon_days=5,
                                outcome=9.0, event_id="acc-0"))  # amendment
        result = evaluate(data, min_train=10, min_conditional=5,
                          bootstrap_iters=0)
        self.assertEqual(result["n_duplicates_dropped"], 1)
        self.assertEqual(result["n_observations"], 40)

    def test_comparisons_and_gate_on_synthetic(self):
        result = evaluate(synthetic_observations(seed=7), min_train=30,
                          min_conditional=8, bootstrap_iters=200)
        comp = result["comparisons"]
        # Negative = improvement; B truly helps in the generator.
        self.assertLess(comp["B_vs_A"]["mean_pinball_diff"], 0)
        self.assertLess(comp["B_vs_A"]["ci95"][1], 0)
        self.assertIn(result["gate"]["ship_tier"], ("B", "C"))
        # Width-only: median MAE identical across tiers.
        maes = {result["tiers"][t]["mae_median"] for t in "ABC"}
        self.assertEqual(len(maes), 1)
        # Coverage error + fallback rate reported.
        self.assertIsNotNone(result["tiers"]["B"]["coverage_error_80"])
        self.assertGreater(result["tiers"]["C"]["fallback_rate"], 0)
        self.assertGreater(result["conditional_only"]["B"]["n"], 0)

    def test_gate_ships_a_when_no_signal_effect(self):
        # Pure noise: signal labels carry no information.
        import random
        rng = random.Random(3)
        data = []
        for d in range(0, 600, 5):
            for ticker in ("NVDA", "AAPL", "JPM"):
                signal = rng.choice(["wider", "unchanged", "narrower"])
                regime = rng.choice(["low", "normal", "high"])
                for h in (1, 5, 20):
                    data.append(obs(d, rng.gauss(0, 0.02 * (h ** 0.5)),
                                    ticker=ticker, horizon=h,
                                    signal=signal, regime=regime))
        result = evaluate(data, min_train=30, min_conditional=8,
                          bootstrap_iters=200)
        self.assertEqual(result["gate"]["ship_tier"], "A", result["gate"])

    def test_weighted_quantile_and_recency_option(self):
        self.assertAlmostEqual(weighted_quantile([0, 10], [9, 1], 0.5), 1.0)
        self.assertAlmostEqual(weighted_quantile([0, 10], [1, 1], 0.5), 5.0)
        data = [obs(d * 10, 0.01 * ((d % 3) - 1)) for d in range(60)]
        r = evaluate(data, min_train=10, min_conditional=5,
                     bootstrap_iters=0, recency_half_life_days=365)
        self.assertEqual(r["config"]["recency_half_life_days"], 365)
        self.assertEqual(r["tiers"]["A"]["n"], r["n_evaluated"])

if __name__ == "__main__":
    unittest.main()
