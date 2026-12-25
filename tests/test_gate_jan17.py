"""Tests for the pre-registered Jan-17 C-vs-B gate + identity ledger."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

try:
    import gate_jan17 as g
except ImportError:  # repo layout
    from baserate import gate_jan17 as g  # type: ignore


def result(h1_rel=-0.02, h1_ci=(-0.004, -0.001), h5_rel=0.0,
           cov_c=-0.06, cov_b=-0.08, fallback=0.3, n=89, n_dates=86):
    tier = lambda cov, fb: {"n": 267, "coverage_error_80": cov,
                            "fallback_rate": fb, "pinball": 0.01}
    comp = lambda rel, ci: {"n": n, "n_dates": n_dates,
                            "relative_diff": rel, "ci95": list(ci) if ci else None,
                            "mean_pinball_diff": -0.0002}
    return {
        "tiers": {"A": tier(-0.05, 0.0), "B": tier(cov_b, 0.2),
                  "C": tier(cov_c, fallback)},
        "by_horizon": {h: {"B": tier(cov_b, 0.2), "C": tier(cov_c, fallback)}
                       for h in ("1", "5", "20")},
        "comparisons_by_horizon": {
            "1": {"C_vs_B": comp(h1_rel, h1_ci)},
            "5": {"C_vs_B": comp(h5_rel, (-0.001, 0.001))},
            "20": {"C_vs_B": comp(0.0, (-0.001, 0.001))}},
        "n_observations": 357, "n_evaluated": 267,
        "config": dict(g.MODEL_IDENTITY["config"],
                       taus=list(g.MODEL_IDENTITY["taus"])),
    }


class GateRule(unittest.TestCase):
    def test_ship_c_only_when_all_pass(self):
        self.assertEqual(g.jan17_gate(result())["decision"], "SHIP_C")

    def test_improvement_under_1pct_ships_b(self):
        r = g.jan17_gate(result(h1_rel=-0.009))
        self.assertEqual(r["decision"], "SHIP_B")
        self.assertIn("primary_h1_crps_improvement_ge_1pct", r["failed_checks"])

    def test_ci_upper_at_or_above_zero_ships_b(self):
        for ci in [(-0.004, 0.0), (-0.004, 0.0001), None]:
            r = g.jan17_gate(result(h1_ci=ci))
            self.assertEqual(r["decision"], "SHIP_B", ci)
            self.assertIn("primary_h1_ci95_upper_below_0", r["failed_checks"])

    def test_h5_guard(self):
        self.assertEqual(g.jan17_gate(result(h5_rel=0.005))["decision"], "SHIP_C")
        r = g.jan17_gate(result(h5_rel=0.006))
        self.assertEqual(r["decision"], "SHIP_B")
        self.assertIn("guard_h5_not_materially_worse", r["failed_checks"])

    def test_coverage_guard(self):
        self.assertEqual(
            g.jan17_gate(result(cov_c=-0.13, cov_b=-0.08))["decision"], "SHIP_C")
        r = g.jan17_gate(result(cov_c=-0.131, cov_b=-0.08))
        self.assertEqual(r["decision"], "SHIP_B")
        self.assertTrue(any(c.startswith("guard_coverage80")
                            for c in r["failed_checks"]))

    def test_fallback_and_sample_guards(self):
        self.assertEqual(g.jan17_gate(result(fallback=0.8))["decision"], "SHIP_B")
        self.assertEqual(g.jan17_gate(result(n=29))["decision"], "SHIP_B")
        self.assertEqual(g.jan17_gate(result(n_dates=19))["decision"], "SHIP_B")

    def test_missing_metrics_fail_closed(self):
        self.assertEqual(g.jan17_gate({})["decision"], "SHIP_B")


class IdentityAndLedger(unittest.TestCase):
    def _ledger(self, tmp, entries):
        path = Path(tmp) / "ledger.jsonl"
        for e in entries:
            g.append_ledger(path, e)
        return path

    def test_entry_verifies_and_chains(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._ledger(tmp, [
                g.make_ledger_entry(result(), "fp1", "run1"),
                g.make_ledger_entry(result(h1_rel=0.004), "fp2", "run2")])
            v = g.verify_ledger(path)
            self.assertTrue(v["valid"], v)
            self.assertEqual(v["decisions"], ["SHIP_C", "SHIP_B"])

    def test_tampered_decision_or_metrics_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._ledger(tmp, [g.make_ledger_entry(result(), "fp", "r")])
            lines = path.read_text().splitlines()
            for mutate in (
                    lambda e: e.update(decision="SHIP_B"),
                    lambda e: e["metrics"]["comparisons_by_horizon"]["1"]
                              ["C_vs_B"].update(relative_diff=0.05)):
                e = json.loads(lines[0]); mutate(e)
                path.write_text(json.dumps(e) + "\n")
                self.assertFalse(g.verify_ledger(path)["valid"])

    def test_broken_chain_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._ledger(tmp, [
                g.make_ledger_entry(result(), "fp1", "run1"),
                g.make_ledger_entry(result(), "fp2", "run2")])
            lines = path.read_text().splitlines()
            path.write_text(lines[1] + "\n" + lines[0] + "\n")  # reorder
            self.assertFalse(g.verify_ledger(path)["valid"])

    def test_identity_mismatch_forces_ship_b(self):
        bad = result(); bad["config"]["shrinkage_k"] = 5.0  # different C
        entry = g.make_ledger_entry(bad, "fp", "sneaky")
        self.assertEqual(entry["decision"], "SHIP_B")
        self.assertTrue(entry["identity_problems"])
        with tempfile.TemporaryDirectory() as tmp:
            path = self._ledger(tmp, [entry])
            v = g.verify_ledger(path)
            self.assertFalse(v["valid"])  # flagged, never silently accepted
            self.assertEqual(v["decisions"], ["SHIP_B"])

    def test_wrong_data_fingerprint_flagged(self):
        entry = g.make_ledger_entry(result(), "fp-real", "r")
        self.assertTrue(g.identity_problems(entry, "fp-other"))
        self.assertFalse(g.identity_problems(entry, "fp-real"))

    def test_spec_and_identity_hashes_are_stable(self):
        self.assertEqual(g.SPEC_HASH, g.sha256_of(copy.deepcopy(g.GATE_SPEC)))
        self.assertEqual(g.MODEL_IDENTITY_HASH,
                         g.sha256_of(copy.deepcopy(g.MODEL_IDENTITY)))


if __name__ == "__main__":
    unittest.main()
