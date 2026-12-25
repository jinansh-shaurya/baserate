"""Offline tests for the Nebius AI Cloud stub. No network, no secrets.

Run: python3 -m unittest test_nebius_client -v
"""
import json
import os
import sys
import unittest


from baserate.nebius_client import (  # noqa: E402
    BudgetExceeded, ConfigError, ExtractionRequest, NebiusClient,
    NebiusConfig, estimate_tokens, mock_extract, parse_model_json)
from baserate import validator  # noqa: E402

EXCERPT = ("Supply constraints continued to limit shipments of certain "
           "products during the quarter. Demand remained uncertain and "
           "margin pressure increased across several product lines. "
           "The company updated its guidance for the coming year.")


def req(**kw):
    base = dict(ticker="DEMO", accession_number="0000000000-26-000001",
                filing_type="10-Q", filed_at="2026-11-19T21:05:00Z",
                excerpt=EXCERPT, section="MD&A", tier="latest")
    return ExtractionRequest(**{**base, **kw})


class TestConfig(unittest.TestCase):
    def test_defaults_mock_no_key(self):
        cfg = NebiusConfig.from_env({})
        self.assertEqual(cfg.mode, "mock")
        self.assertIsNone(cfg.api_key)
        self.assertEqual(cfg.budget_usd, 25.0)

    def test_invalid_mode_rejected(self):
        with self.assertRaises(ConfigError):
            NebiusConfig.from_env({"NEBIUS_MODE": "token-factory"})

    def test_live_requires_key_url_model(self):
        with self.assertRaises(ConfigError):
            NebiusConfig.from_env({"NEBIUS_MODE": "live"})
        with self.assertRaises(ConfigError):
            NebiusConfig.from_env({"NEBIUS_MODE": "live", "NEBIUS_API_KEY": "x"})

    def test_secret_never_in_repr_or_summary(self):
        cfg = NebiusConfig.from_env({"NEBIUS_MODE": "live", "NEBIUS_API_KEY": "sekret-123",
                                     "NEBIUS_BASE_URL": "https://example.invalid/v1/",
                                     "NEBIUS_MODEL": "some-model"})
        self.assertNotIn("sekret-123", repr(cfg))
        self.assertNotIn("sekret-123", json.dumps(cfg.summary()))
        self.assertTrue(cfg.summary()["api_key_set"])
        self.assertEqual(cfg.base_url, "https://example.invalid/v1")

    def test_batch_cap_cannot_exceed_budget(self):
        with self.assertRaises(ConfigError):
            NebiusConfig.from_env({"BASERATE_BUDGET_USD": "10",
                                   "BASERATE_MAX_BATCH_USD": "20"})

    def test_bad_numbers_rejected(self):
        with self.assertRaises(ConfigError):
            NebiusConfig.from_env({"BASERATE_BUDGET_USD": "lots"})


class TestMockExtraction(unittest.TestCase):
    def test_mock_output_passes_validator(self):
        extraction = mock_extract(req())
        result = validator.validate(extraction, EXCERPT)
        self.assertTrue(result["valid"], result["errors"])
        self.assertGreaterEqual(len(extraction["signals"]), 1)
        self.assertLessEqual(len(extraction["signals"]), 5)

    def test_mock_insufficient_evidence(self):
        r = req(excerpt="The weather was pleasant. Lunch was served at noon today.")
        extraction = mock_extract(r)
        self.assertEqual(extraction["signals"], [])
        self.assertEqual(extraction["overall_uncertainty"], "insufficient_evidence")
        self.assertTrue(validator.validate(extraction, r.excerpt)["valid"])

    def test_mock_quotes_verbatim_and_capped(self):
        for signal in mock_extract(req())["signals"]:
            self.assertIn(signal["evidence_quote"], EXCERPT)
            self.assertLessEqual(len(signal["evidence_quote"].split()), 40)


class TestBatchAndGuardrails(unittest.TestCase):
    def setUp(self):
        self.client = NebiusClient(NebiusConfig.from_env({}))

    def test_batch_ok_and_charged(self):
        results = self.client.extract_batch([req(), req(accession_number="acc-2")])
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        self.assertEqual(self.client.tracker.requests_made, 2)
        self.assertLess(self.client.tracker.remaining_usd, 25.0)

    def test_cache_never_re_extracts_or_recharges(self):
        first = self.client.extract_one(req())
        spent = self.client.tracker.spent_usd
        second = self.client.extract_one(req())
        self.assertTrue(second.from_cache)
        self.assertEqual(second.extraction, first.extraction)
        self.assertEqual(self.client.tracker.spent_usd, spent)

    def test_cache_key_includes_section_regression(self):
        risk_excerpt = ("Competition and regulatory compliance risks could "
                        "adversely affect results. Litigation and legal "
                        "proceeding exposure remains uncertain this year.")
        mdna, risk = req(section="MD&A"), req(section="Risk Factors", excerpt=risk_excerpt)
        self.assertNotEqual(mdna.cache_key("mock-extractor"), risk.cache_key("mock-extractor"))
        self.client.extract_one(mdna)
        second = self.client.extract_one(risk)
        self.assertFalse(second.from_cache)
        self.assertTrue(all(s["section"] == "Risk Factors" for s in second.extraction["signals"]))
        self.assertTrue(validator.validate(second.extraction, risk_excerpt)["valid"])

    def test_oversize_excerpt_rejected_not_truncated(self):
        big = req(excerpt="word " * 4000, tier="historical")  # ~5000 tokens > 3000 cap
        result = self.client.extract_one(big)
        self.assertEqual(result.status, "rejected_oversize")
        self.assertIsNone(result.extraction)
        self.assertEqual(self.client.tracker.requests_made, 0)

    def test_budget_exhaustion_skips(self):
        cfg = NebiusConfig.from_env({"BASERATE_BUDGET_USD": "0.0001",
                                     "BASERATE_MAX_BATCH_USD": "0.0001"})
        client = NebiusClient(cfg)
        # batch cap guard fires first at this scale
        with self.assertRaises(BudgetExceeded):
            client.extract_batch([req()])

    def test_per_request_budget_skip(self):
        cfg = NebiusConfig(mode="mock", budget_usd=0.0001, max_batch_usd=25.0)
        result = NebiusClient(cfg).extract_one(req())
        self.assertEqual(result.status, "skipped_budget")

    def test_batch_size_cap(self):
        cfg = NebiusConfig.from_env({"BASERATE_MAX_REQUESTS_PER_BATCH": "2"})
        with self.assertRaises(BudgetExceeded):
            NebiusClient(cfg).extract_batch([req(accession_number=str(i)) for i in range(3)])

    def test_estimate_batch_is_dry_run(self):
        est = self.client.estimate_batch([req(), req(accession_number="acc-2")])
        self.assertEqual(est["requests"], 2)
        self.assertGreater(est["estimated_total_usd"], 0)
        self.assertTrue(est["within_budget"])
        self.assertEqual(self.client.tracker.spent_usd, 0.0)  # nothing charged

    def test_cost_math(self):
        # 1M in @ $0.30 + 1M out @ $1.20 = $1.50
        self.assertAlmostEqual(self.client.estimate_cost(1_000_000, 1_000_000), 1.50)

    def test_unknown_tier_errors_per_item(self):
        result = self.client.extract_one(req(tier="everything"))
        self.assertEqual(result.status, "error")


class TestLiveModeOffline(unittest.TestCase):
    def _live_client(self, transport):
        cfg = NebiusConfig.from_env({"NEBIUS_MODE": "live", "NEBIUS_API_KEY": "test-key",
                                     "NEBIUS_BASE_URL": "https://example.invalid/v1",
                                     "NEBIUS_MODEL": "test-model"})
        return NebiusClient(cfg, transport=transport)

    def test_live_via_fake_transport(self):
        seen = {}

        def transport(url, headers, payload):
            seen.update(url=url, headers=headers, payload=payload)
            content = json.dumps(mock_extract(req()))
            return {"choices": [{"message": {"content": content}}]}

        result = self._live_client(transport).extract_one(req())
        self.assertEqual(result.status, "ok")
        self.assertEqual(seen["url"], "https://example.invalid/v1/chat/completions")
        self.assertEqual(seen["payload"]["model"], "test-model")
        self.assertEqual(seen["payload"]["temperature"], 0)
        self.assertLessEqual(seen["payload"]["max_tokens"], 400)
        self.assertTrue(validator.validate(result.extraction, EXCERPT)["valid"])

    def test_live_bad_json_is_per_item_error(self):
        def transport(url, headers, payload):
            return {"choices": [{"message": {"content": "not json at all"}}]}

        result = self._live_client(transport).extract_one(req())
        self.assertEqual(result.status, "error")
        self.assertIsNone(result.extraction)

    def test_parse_model_json_strips_fences(self):
        self.assertEqual(parse_model_json('```json\n{"a": 1}\n```'), {"a": 1})
        with self.assertRaises(ValueError):
            parse_model_json("[1, 2]")


class TestTokenEstimate(unittest.TestCase):
    def test_estimate_tokens(self):
        self.assertEqual(estimate_tokens(""), 1)
        self.assertEqual(estimate_tokens("abcd" * 100), 100)


if __name__ == "__main__":
    unittest.main()
