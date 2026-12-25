#!/usr/bin/env python3
"""Offline tests for sec_ingest. Run: python3 -m unittest test_sec_ingest -v"""

import copy
import json
import unittest
from pathlib import Path

from baserate import sec_ingest as si

HERE = Path(__file__).parent
FIXTURE = HERE / "fixtures" / "sec" / "submissions_sample.json"
SAMPLE_TEXT = HERE / "fixtures" / "sec" / "sample_filing.txt"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class ParseSubmissionsTest(unittest.TestCase):
    def setUp(self):
        self.filings = si.parse_submissions(FIXTURE)

    def test_parses_fixture_and_filters_forms(self):
        forms = [f.filing_type for f in self.filings]
        self.assertNotIn("8-K", forms)  # default filter: 10-K/10-Q + amendments
        self.assertEqual(forms, ["10-Q", "10-Q/A", "10-Q", "10-K"])

    def test_dedupes_by_accession(self):
        accessions = [f.accession_number for f in self.filings]
        self.assertEqual(len(accessions), len(set(accessions)))
        self.assertEqual(accessions.count("0001045810-26-000123"), 1)

    def test_sorted_newest_first(self):
        filed = [f.filed_at for f in self.filings]
        self.assertEqual(filed, sorted(filed, reverse=True))

    def test_identity_fields_and_url(self):
        latest = self.filings[0]
        self.assertEqual(latest.ticker, "SAMP")
        self.assertEqual(latest.cik, "0001045810")
        self.assertEqual(latest.period_end, "2026-10-25")
        self.assertEqual(
            latest.edgar_url,
            "https://www.sec.gov/Archives/edgar/data/1045810/"
            "000104581026000123/samp-20261025.htm",
        )

    def test_filed_at_from_acceptance_datetime(self):
        latest = self.filings[0]
        self.assertEqual(latest.filed_at, "2026-11-19T21:05:12Z")
        self.assertEqual(latest.available_at, latest.filed_at)

    def test_missing_acceptance_is_conservative_end_of_day(self):
        amendment = next(f for f in self.filings if f.is_amendment)
        self.assertEqual(amendment.filing_type, "10-Q/A")
        self.assertEqual(amendment.filed_at, "2026-08-28T23:59:59Z")

    def test_all_forms_keeps_8k(self):
        filings = si.parse_submissions(FIXTURE, forms=None)
        self.assertIn("8-K", [f.filing_type for f in filings])
        self.assertEqual(len(filings), 5)  # 6 rows - 1 duplicate accession

    def test_accepts_dict_and_json_string(self):
        payload = load_fixture()
        self.assertEqual(len(si.parse_submissions(payload)), 4)
        self.assertEqual(len(si.parse_submissions(json.dumps(payload))), 4)

    def test_column_length_mismatch_rejected(self):
        payload = load_fixture()
        payload["filings"]["recent"]["form"] = ["10-Q"]
        with self.assertRaises(ValueError):
            si.parse_submissions(payload)

    def test_missing_availability_rejected(self):
        payload = load_fixture()
        recent = payload["filings"]["recent"]
        recent["acceptanceDateTime"][0] = ""
        recent["filingDate"][0] = ""
        with self.assertRaises(ValueError):
            si.parse_submissions(payload)

    def test_merge_dedupes_across_payloads(self):
        again = si.parse_submissions(FIXTURE)
        merged = si.merge_filings(self.filings, again)
        self.assertEqual(len(merged), len(self.filings))


class AvailabilityTest(unittest.TestCase):
    def setUp(self):
        self.filings = si.parse_submissions(FIXTURE)
        self.latest = self.filings[0]  # filed 2026-11-19T21:05:12Z

    def test_not_available_before_acceptance(self):
        # Period ended 2026-10-25, but the filing was not public then.
        self.assertFalse(si.is_available(self.latest, "2026-10-26"))
        self.assertFalse(si.is_available(self.latest, "2026-11-19"))
        self.assertFalse(si.is_available(self.latest, "2026-11-19T21:05:11Z"))

    def test_available_at_and_after_acceptance(self):
        self.assertTrue(si.is_available(self.latest, "2026-11-19T21:05:12Z"))
        self.assertTrue(si.is_available(self.latest, "2026-11-20"))

    def test_latest_as_of_uses_availability_not_period(self):
        as_of_oct = si.latest_filing(self.filings, as_of="2026-11-01")
        self.assertEqual(as_of_oct.accession_number, "0001045810-26-000087")
        self.assertEqual(si.latest_filing(self.filings).accession_number,
                         "0001045810-26-000123")
        self.assertIsNone(si.latest_filing(self.filings, as_of="2020-01-01"))


class SectionExtractionTest(unittest.TestCase):
    def setUp(self):
        self.raw = SAMPLE_TEXT.read_text(encoding="utf-8")
        self.sections = si.extract_sections(self.raw)

    def test_extracts_mdna_body_not_toc(self):
        mdna = self.sections["mdna"]
        self.assertIsNotNone(mdna)
        self.assertIn("Revenue increased compared with the prior quarter",
                      mdna["text"])
        self.assertNotIn("QUANTITATIVE", mdna["text"])  # stops at Item 3
        self.assertNotIn("TABLE OF CONTENTS", mdna["text"])

    def test_extracts_risk_factors_body_not_toc(self):
        risk = self.sections["risk_factors"]
        self.assertIsNotNone(risk)
        self.assertIn("supply chain remains concentrated", risk["text"])
        self.assertNotIn("UNRESOLVED STAFF COMMENTS", risk["text"])
        self.assertNotIn("Revenue increased", risk["text"])

    def test_offsets_point_into_normalized_text(self):
        normalized = si.normalize_text(self.raw)
        for section in self.sections.values():
            self.assertEqual(
                normalized[section["char_start"]:section["char_end"]],
                section["text"],
            )

    def test_curly_apostrophe_heading_matched(self):
        # Sample MD&A heading uses a curly apostrophe (MANAGEMENT’S).
        self.assertIn("MANAGEMENT", self.sections["mdna"]["heading"].upper())

    def test_missing_sections_are_none_not_fabricated(self):
        sections = si.extract_sections("ITEM 1. BUSINESS\n\nWe make widgets "
                                       "and sell them to customers worldwide.")
        self.assertIsNone(sections["mdna"])
        self.assertIsNone(sections["risk_factors"])

    def test_html_input_is_stripped(self):
        html_doc = (
            "<html><body><p>ITEM 1A. RISK FACTORS</p>"
            "<p>Our business depends on a small number of suppliers and any "
            "disruption could materially harm our results of operations "
            "and financial condition in future periods.</p>"
            "<p>ITEM 2. PROPERTIES</p><p>Headquarters.</p></body></html>"
        )
        risk = si.extract_sections(html_doc)["risk_factors"]
        self.assertIsNotNone(risk)
        self.assertIn("small number of suppliers", risk["text"])
        self.assertNotIn("<p>", risk["text"])
        self.assertNotIn("Headquarters", risk["text"])

    def test_10k_item_numbering(self):
        text = (
            "ITEM 1A. RISK FACTORS\n\n"
            "Competition is intense and larger rivals may outspend us on "
            "research, marketing, and acquisitions, which could reduce our "
            "market share and profitability over time.\n\n"
            "ITEM 1B. UNRESOLVED STAFF COMMENTS\n\nNone.\n\n"
            "ITEM 7. MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL "
            "CONDITION AND RESULTS OF OPERATIONS\n\n"
            "Net sales grew during the year as demand recovered in our core "
            "markets, and we expect to continue investing in capacity and "
            "product development during the coming fiscal year.\n\n"
            "ITEM 7A. QUANTITATIVE AND QUALITATIVE DISCLOSURES\n\nMarket risk."
        )
        sections = si.extract_sections(text)
        self.assertIn("Competition is intense", sections["risk_factors"]["text"])
        self.assertIn("Net sales grew", sections["mdna"]["text"])
        self.assertNotIn("Market risk", sections["mdna"]["text"])

    def test_attach_sections_sets_hash(self):
        filing = si.parse_submissions(FIXTURE)[0]
        si.attach_sections(filing, self.raw)
        self.assertEqual(len(filing.text_hash), 64)
        self.assertIsNotNone(filing.sections["mdna"])
        # Deterministic: same text, same hash.
        other = copy.deepcopy(filing)
        si.attach_sections(other, self.raw)
        self.assertEqual(filing.text_hash, other.text_hash)


if __name__ == "__main__":
    unittest.main()
