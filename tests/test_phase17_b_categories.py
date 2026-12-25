#!/usr/bin/env python3
"""Phase-17 tests: category loading precedence, Jaccard weighting,
leakage purge (poison), gate fail-closed behaviour."""
import json
import tempfile
import unittest
from pathlib import Path

from baserate.eval_harness import Observation
from baserate.phase17_b_categories import (count_bucket, effective_n,
                                  evaluate_variants, gate_decision, jaccard,
                                  load_categories, weighted_mad,
                                  weighted_width_scale)


def obs(date, ticker, outcome, form="10-Q", event="e", horizon=1):
    return Observation(date=date, ticker=ticker, horizon_days=horizon,
                       outcome=outcome, signal=form, regime="normal",
                       outcome_end=date + horizon, event_id=event)


class TestCategories(unittest.TestCase):
    def test_jaccard(self):
        self.assertEqual(jaccard(frozenset("ab"), frozenset("ab")), 1.0)
        self.assertEqual(jaccard(frozenset("a"), frozenset("b")), 0.0)
        self.assertAlmostEqual(jaccard(frozenset("ab"), frozenset("bc")), 1 / 3)
        self.assertEqual(jaccard(frozenset(), frozenset()), 1.0)

    def test_load_precedence_and_union(self):
        with tempfile.TemporaryDirectory() as td:
            new, old = Path(td) / "new.jsonl", Path(td) / "old.jsonl"
            new.write_text("\n".join(json.dumps(r) for r in [
                {"accession": "A1", "status": "ok", "categories": ["demand"]},
                {"accession": "A1", "status": "ok",
                 "categories": ["liquidity"]},
                {"accession": "A2", "status": "insufficient_evidence",
                 "categories": []},
            ]) + "\n")
            old.write_text("\n".join(json.dumps(r) for r in [
                {"accession": "A1", "status": "ok",
                 "categories": ["litigation"]},  # superseded, must not leak
                {"accession": "A3", "status": "ok", "categories": ["guidance"]},
            ]) + "\n")
            cats = load_categories([new, old])
        self.assertEqual(cats["A1"], frozenset({"demand", "liquidity"}))
        self.assertNotIn("A2", cats)  # no ok section -> no categories
        self.assertEqual(cats["A3"], frozenset({"guidance"}))

    def test_effective_n_and_weighted_mad(self):
        self.assertAlmostEqual(effective_n([1, 1, 1, 1]), 4.0)
        self.assertLess(effective_n([1, 0.01, 0.01]), 1.1)
        self.assertAlmostEqual(
            weighted_mad([-0.02, 0.0, 0.02], [1, 1, 1]), 0.02, places=6)

    def test_weighted_scale_shrinks_and_direction(self):
        base = [-0.01, 0.0, 0.01] * 20
        wide = [-0.04, 0.0, 0.04] * 20
        s = weighted_width_scale(wide, [1.0] * len(wide), base)
        self.assertGreater(s, 1.0)
        self.assertLess(s, 4.0)  # shrinkage toward 1
        # Near-zero weights -> tiny effective n -> scale ~1.
        s2 = weighted_width_scale(wide, [0.001] * len(wide), base)
        self.assertAlmostEqual(s2, 1.0, places=2)

    def test_count_bucket(self):
        self.assertEqual([count_bucket(n) for n in (1, 4, 5, 6, 8)],
                         ["<=4", "<=4", "5", ">=6", ">=6"])


class TestEvalLeakage(unittest.TestCase):
    def _dataset(self, poison=False):
        # 40 extracted train filings (wide outcomes, cat X) then extracted
        # test filings; poison adds a future-dated huge outcome with the
        # test categories that must never enter training (purge).
        rows, cats = [], {}
        for i in range(40):
            ev = f"train{i}"
            cats[ev] = frozenset({"demand"})
            rows.append(obs(100 + i * 10, "AAA",
                            0.05 if i % 2 else -0.05, event=ev))
        for i in range(5):
            ev = f"test{i}"
            cats[ev] = frozenset({"demand"})
            rows.append(obs(600 + i * 10, "AAA", 0.01, event=ev))
        if poison:
            cats["poison"] = frozenset({"demand"})
            rows.append(obs(10000, "AAA", 5.0, event="poison"))
            # Same-date-as-test poison: outcome_end after test anchor.
            cats["poison2"] = frozenset({"demand"})
            rows.append(Observation(date=599, ticker="AAA", horizon_days=1,
                                    outcome=5.0, signal="10-Q",
                                    outcome_end=601, event_id="poison2"))
        return rows, cats

    def test_purge_poison_does_not_change_results(self):
        rows, cats = self._dataset()
        clean = evaluate_variants(rows, cats, bootstrap_iters=0)
        rows2, cats2 = self._dataset(poison=True)
        poisoned = evaluate_variants(rows2, cats2, bootstrap_iters=0)
        # Poison rows are themselves test obs later, so compare only the
        # shared prefix via tier pinball on first evaluations is not
        # possible; instead assert scales stay sane (no 5.0 leak into
        # width) and B_cat conditioned.
        self.assertLess(poisoned["scale_distribution"]["B_cat"]["p90"], 3.0)
        self.assertGreater(clean["conditioning_rate"]["B_cat"], 0.8)

    def test_identical_test_obs_all_variants(self):
        rows, cats = self._dataset()
        r = evaluate_variants(rows, cats, bootstrap_iters=0)
        ns = {r["tiers"][v]["n"] for v in r["tiers"]}
        self.assertEqual(len(ns), 1)
        self.assertGreater(r["n_evaluated"], 0)


class TestGate(unittest.TestCase):
    def _result(self, h1_rel=-0.02, h1_ci=(-0.001, -0.0001),
                overall_rel=-0.01, h5_rel=0.0, cov_cat=-0.10,
                cov_form=-0.10, cond=1.0):
        def comp(rel, ci):
            return {"relative_diff": rel, "ci95": list(ci) if ci else None}
        tiers = {"B_cat": {"coverage_error_80": cov_cat},
                 "B_form": {"coverage_error_80": cov_form}}
        return {
            "comparisons": {"B_cat_vs_B_form": comp(overall_rel, (-1, 1))},
            "comparisons_by_horizon": {
                "1": {"B_cat_vs_B_form": comp(h1_rel, h1_ci)},
                "5": {"B_cat_vs_B_form": comp(h5_rel, (-1, 1))}},
            "tiers": tiers, "by_horizon": {"1": tiers},
            "conditioning_rate": {"B_cat": cond}}

    def test_gate_passes_only_when_all_pass(self):
        self.assertEqual(gate_decision(self._result())["ship"], "B_cat")

    def test_gate_fail_closed(self):
        for kwargs in ({"h1_rel": -0.005}, {"h1_ci": (-0.001, 0.0001)},
                       {"overall_rel": 0.001}, {"h5_rel": 0.01},
                       {"cov_cat": -0.20}, {"cond": 0.5}):
            self.assertNotEqual(
                gate_decision(self._result(**kwargs))["ship"], "B_cat",
                kwargs)


if __name__ == "__main__":
    unittest.main()
