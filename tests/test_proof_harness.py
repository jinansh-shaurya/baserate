"""Offline tests for the Nebius proof harness. No network, no secrets, no spend.

Run: python3 -m unittest test_proof_harness -v
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from baserate.nebius_client import (ExtractionRequest, NebiusClient, NebiusConfig,
                           mock_extract)
from baserate.proof_harness import (ManualBalanceProvider, ManualShutdownProvider,
                           PersistentLedger, PreflightError, ProofConfig,
                           ProofHarness, ProofItem, demo_items, load_manifest)

EXCERPT = ("Supply constraints continued to limit shipments of certain "
           "products during the quarter. Demand remained uncertain and "
           "margin pressure increased across several product lines.")


def item(ticker="DEMO", accession="0000000000-26-000001", section="MD&A",
         excerpt=EXCERPT):
    return ProofItem(request=ExtractionRequest(
        ticker=ticker, accession_number=accession, filing_type="10-Q",
        filed_at="2026-11-19T21:05:00Z", excerpt=excerpt, section=section,
        tier="latest"), source_text=excerpt)


def live_client(transport):
    cfg = NebiusConfig.from_env(
        {"NEBIUS_MODE": "live", "NEBIUS_API_KEY": "test-key",
         "NEBIUS_BASE_URL": "https://example.invalid/v1",
         "NEBIUS_MODEL": "test-model"})
    return NebiusClient(cfg, transport=transport)


def live_cfg(**kw):
    base = dict(confirm_no_payment_method=True, confirm_no_auto_charge=True,
                confirm_shutdown_path_known=True,
                confirm_demo_works_endpoint_down=True)
    return ProofConfig(**{**base, **kw})


class HarnessCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ledger_path = self.dir / "ledger.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def harness(self, client=None, cfg=None, **kw):
        return ProofHarness(client or NebiusClient(NebiusConfig.from_env({})),
                            PersistentLedger(self.ledger_path),
                            cfg or ProofConfig(), **kw)


class TestMockProofRun(HarnessCase):
    def test_mock_demo_3x2_passes_and_writes_outputs(self):
        report = self.harness().run(demo_items(), out_dir=self.dir / "out")
        self.assertEqual(report["overall"], "MOCK_PASS")
        self.assertEqual(report["validator_pass"], 6)
        self.assertEqual(report["extraction_method"], "mock_keyword_pilot")
        self.assertGreater(report["estimated_run_spend_usd"], 0)
        self.assertLess(report["estimated_run_spend_usd"], 2.50)
        for name in ("report.json", "results.json", "extractions.jsonl",
                     "report.md"):
            self.assertTrue((self.dir / "out" / name).exists(), name)
        rows = (self.dir / "out" / "extractions.jsonl").read_text().splitlines()
        self.assertEqual(len(rows), 6)
        self.assertIn("MOCK_PASS", (self.dir / "out" / "report.md").read_text())

    def test_resume_never_reextracts_or_recharges(self):
        first = self.harness().run(demo_items())
        spend = PersistentLedger(self.ledger_path).prior_spend_usd("jinansh")
        self.assertGreater(spend, 0)
        # Fresh process simulation: new client + ledger object, same file.
        second = self.harness().run(demo_items())
        self.assertEqual(second["overall"], "MOCK_PASS")
        self.assertEqual(second["estimated_run_spend_usd"], 0.0)
        self.assertEqual(second["status_counts"], {"resumed_valid": 6})
        self.assertEqual(
            PersistentLedger(self.ledger_path).prior_spend_usd("jinansh"), spend)
        self.assertEqual(first["validator_pass"], second["validator_pass"])

    def test_changed_excerpt_is_not_resumed(self):
        self.harness().run([item()])
        changed = item(excerpt=EXCERPT + " Liquidity and debt covenant "
                                         "compliance remained a focus.")
        report = self.harness().run([changed])
        self.assertEqual(report["status_counts"], {"valid": 1})
        self.assertGreater(report["estimated_run_spend_usd"], 0)

    def test_ledger_records_evidence_without_secrets(self):
        self.harness().run([item()])
        text = self.ledger_path.read_text()
        events = [json.loads(line) for line in text.splitlines()]
        kinds = [e["event"] for e in events]
        self.assertEqual(kinds[0], "run_started")
        self.assertIn("attempt", kinds)
        self.assertIn("balance_check", kinds)
        self.assertIn("shutdown_check", kinds)
        self.assertEqual(kinds[-1], "run_finished")
        attempt = next(e for e in events if e["event"] == "attempt")
        self.assertTrue(attempt["charged"])
        self.assertTrue(attempt["validator_valid"])
        self.assertNotIn("api_key\": \"", text.replace("api_key_set", ""))


class TestValidatorRepairRetry(HarnessCase):
    def _transport(self, contents, seen):
        def transport(url, headers, payload):
            seen.append(payload)
            content = contents[min(len(seen) - 1, len(contents) - 1)]
            return {"choices": [{"message": {"content": content}}]}
        return transport

    def test_invalid_then_repaired_with_validator_errors(self):
        bad = mock_extract(item().request)
        bad["signals"][0]["evidence_quote"] = "this quote is not in the filing"
        good = mock_extract(item().request)
        seen = []
        harness = self.harness(
            client=live_client(self._transport(
                [json.dumps(bad), json.dumps(good)], seen)),
            cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(25.0, 24.99, "2027-04-03"),
            shutdown_provider=ManualShutdownProvider(verified=True))
        report = harness.run([item()])
        self.assertEqual(report["overall"], "PASS")
        self.assertEqual(report["status_counts"], {"valid_after_repair": 1})
        self.assertEqual(len(seen), 2)  # exactly one repair retry
        repair_prompt = seen[1]["messages"][1]["content"]
        self.assertIn("FAILED validation", repair_prompt)
        self.assertIn("not verbatim", repair_prompt)
        attempts = PersistentLedger(self.ledger_path).attempts()
        self.assertEqual([a["status"] for a in attempts],
                         ["invalid_will_repair", "valid_after_repair"])
        self.assertTrue(all(a["charged"] for a in attempts))

    def test_still_invalid_after_repair_is_quarantined(self):
        bad = mock_extract(item().request)
        bad["signals"][0]["summary"] = "Investors should buy this stock now."
        seen = []
        harness = self.harness(
            client=live_client(self._transport([json.dumps(bad)], seen)),
            cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(25.0, 24.99),
            shutdown_provider=ManualShutdownProvider(verified=True))
        report = harness.run([item()])
        self.assertEqual(report["overall"], "FAIL")
        self.assertEqual(report["quarantined"], ["DEMO/MD&A"])
        self.assertEqual(len(seen), 2)  # initial + one repair, never more
        # Resume does not silently re-spend on the quarantined item.
        again = self.harness(
            client=live_client(self._transport([json.dumps(bad)], seen)),
            cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(25.0, 24.99),
            shutdown_provider=ManualShutdownProvider(verified=True)).run([item()])
        self.assertEqual(again["status_counts"], {"resumed_quarantined": 1})
        self.assertEqual(len(seen), 2)

    def test_bad_json_repaired_once(self):
        good = json.dumps(mock_extract(item().request))
        seen = []
        harness = self.harness(
            client=live_client(self._transport(["not json", good], seen)),
            cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(25.0, 24.99),
            shutdown_provider=ManualShutdownProvider(verified=True))
        report = harness.run([item()])
        self.assertEqual(report["status_counts"], {"valid_after_repair": 1})


class TestStopRulesAndCaps(HarnessCase):
    def test_live_preflight_blocks_without_confirmations(self):
        seen = []
        harness = self.harness(
            client=live_client(lambda *a: seen.append(a)),
            cfg=ProofConfig())  # no confirmations, no providers
        with self.assertRaises(PreflightError):
            harness.run([item()])
        self.assertEqual(seen, [])  # nothing spent
        self.assertFalse(self.ledger_path.exists())

    def test_token_factory_endpoint_rejected(self):
        cfg = NebiusConfig.from_env(
            {"NEBIUS_MODE": "live", "NEBIUS_API_KEY": "k",
             "NEBIUS_BASE_URL": "https://token-factory.example.invalid/v1",
             "NEBIUS_MODEL": "m"})
        harness = self.harness(
            client=NebiusClient(cfg, transport=lambda *a: {}), cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(25.0, 25.0),
            shutdown_provider=ManualShutdownProvider(verified=True))
        with self.assertRaises(PreflightError):
            harness.run([item()])

    def test_live_balance_invisible_blocks_before_extraction(self):
        seen = []
        harness = self.harness(
            client=live_client(lambda *a: seen.append(a)), cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(None, None),
            shutdown_provider=ManualShutdownProvider(verified=True))
        with self.assertRaises(PreflightError):
            harness.run([item()])
        self.assertEqual(seen, [])

    def test_shutdown_unverified_is_blocked_not_pass(self):
        good = json.dumps(mock_extract(item().request))
        harness = self.harness(
            client=live_client(lambda *a: {"choices": [{"message":
                                                         {"content": good}}]}),
            cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(25.0, 24.99),
            shutdown_provider=ManualShutdownProvider(
                verified=False, running_resources=["instance-1"]))
        report = harness.run([item()])
        self.assertEqual(report["overall"], "BLOCKED")
        self.assertFalse(report["gates"]["shutdown_verified"])

    def test_balance_delta_over_proof_cap_fails(self):
        good = json.dumps(mock_extract(item().request))
        harness = self.harness(
            client=live_client(lambda *a: {"choices": [{"message":
                                                         {"content": good}}]}),
            cfg=live_cfg(),
            balance_provider=ManualBalanceProvider(25.0, 22.0),  # $3 > $2.50 cap
            shutdown_provider=ManualShutdownProvider(verified=True))
        report = harness.run([item()])
        self.assertEqual(report["balance_delta_usd"], 3.0)
        self.assertFalse(report["gates"]["spend_within_proof_cap"])
        self.assertEqual(report["overall"], "FAIL")

    def test_proof_cap_stops_before_overspend(self):
        harness = self.harness(cfg=ProofConfig(proof_spend_cap_usd=0.000001))
        report = harness.run(demo_items())
        self.assertEqual(report["estimated_run_spend_usd"], 0.0)
        self.assertEqual(report["status_counts"], {"proof_cap_reached": 6})

    def test_wall_clock_aborts_and_records_rest(self):
        ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
        harness = self.harness(cfg=ProofConfig(max_wall_seconds=10),
                               clock=lambda: next(ticks, 100.0))
        report = harness.run(demo_items())
        self.assertIn("wall_clock_aborted", report["status_counts"])
        self.assertEqual(sum(report["status_counts"].values()), 6)
        self.assertFalse(report["gates"]["wall_clock_within_cap"])

    def test_manifest_over_max_requests_blocked(self):
        harness = self.harness(cfg=ProofConfig(max_requests=2))
        with self.assertRaises(PreflightError):
            harness.run(demo_items())


class TestManifest(HarnessCase):
    def test_load_manifest_jsonl_with_paths_and_dedupe(self):
        (self.dir / "excerpt.txt").write_text(EXCERPT)
        row = {"ticker": "NVDA", "accession_number": "0001045810-26-000101",
               "filing_type": "10-Q", "filed_at": "2026-12-09T21:05:00Z",
               "section": "MD&A", "tier": "latest",
               "excerpt_path": "excerpt.txt"}
        manifest = self.dir / "manifest.jsonl"
        manifest.write_text(json.dumps(row) + "\n")
        items = load_manifest(manifest)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].request.excerpt, EXCERPT)
        manifest.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n")
        with self.assertRaises(ValueError):
            load_manifest(manifest)


class TestCli(HarnessCase):
    def test_mock_demo_cli_end_to_end(self):
        # Regression: CLI must load the sibling client (with repair-retry),
        # not an older repo-package copy. Unit tests inject their client,
        # so only a real CLI run catches import-precedence bugs.
        import subprocess
        here = os.path.dirname(os.path.abspath(__file__))
        env = {**os.environ, "PYTHONPATH": os.path.join(
            os.path.dirname(here), "src")}
        proc = subprocess.run(
            [sys.executable, "-m", "baserate.proof_harness",
             "--mock-demo", "--ledger", str(self.ledger_path),
             "--out-dir", str(self.dir / "out")],
            capture_output=True, text=True, cwd=here, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("MOCK_PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
