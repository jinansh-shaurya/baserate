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



class Phase15HeadingVariantsTest(unittest.TestCase):
    """FDX/WFC/PPL/KEYS/ICE/MCD/WSM patterns from the 500 sample."""

    BODY = ("Demand and margins moved during the period as supply "
            "constraints eased and competition intensified across our "
            "principal markets and product lines in the quarter.\n\n")

    def _mdna(self, heading):
        text = (heading + "\n\n" + self.BODY * 3
                + "ITEM 3. QUANTITATIVE DISCLOSURES\n\nNone.")
        return si.extract_sections(text)["mdna"]

    def test_fdx_reversed_order(self):
        mdna = self._mdna(
            "ITEM 7. MANAGEMENT'S DISCUSSION AND ANALYSIS OF RESULTS "
            "OF OPERATIONS AND FINANCIAL CONDITION")
        self.assertIn("Demand and margins", mdna["text"])

    def test_ppl_combined_and_wrapped(self):
        mdna = self._mdna(
            "Item 2. Combined Management's Discussion and Analysis of "
            "Financial Condition and\n\nResults of Operations")
        self.assertIn("Demand and margins", mdna["text"])

    def test_keys_unaudited_and_wsm_forward_looking_suffix(self):
        for heading in (
            "Item 2. Management's Discussion and Analysis of Financial "
            "Condition and Results of Operations (Unaudited)",
            "ITEM 2. MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL "
            "CONDITION AND RESULTS OF OPERATIONS FORWARD-LOOKING STATEMENTS",
        ):
            self.assertIn("Demand and margins", self._mdna(heading)["text"])

    def test_wfc_financial_review_alias_not_toc(self):
        toc = ("Item 2.\n\nManagement's Discussion and Analysis of "
               "Financial Condition and Results of Operations "
               "(Financial Review)\n\nSummary Financial Data\n\n2\n\n"
               "Overview\n\n3\n\nEarnings Performance\n\n5\n\n"
               "Balance Sheet Analysis\n\n16\n\nITEM 3. QUANTITATIVE\n\n"
               "Market risk text that is not MD&A at all here.\n\n")
        body = "Financial Review1\n\nOverview\n\n" + self.BODY * 60
        mdna = si.extract_sections(toc + body)["mdna"]
        self.assertIn("Demand and margins", mdna["text"])
        self.assertNotIn("Summary Financial Data", mdna["text"])

    def test_ice_item_1_paren_a_and_mcd_cautionary_suffix(self):
        for heading in (
            "ITEM 1(A). RISK FACTORS",
            "ITEM 1A. Risk Factors and Cautionary Statement Regarding "
            "Forward-Looking Statements",
        ):
            text = (heading + "\n\n" + self.BODY * 3
                    + "ITEM 2. PROPERTIES\n\nHeadquarters.")
            risk = si.extract_sections(text)["risk_factors"]
            self.assertIn("Demand and margins", risk["text"], heading)

    def test_toc_fragment_not_a_section(self):
        text = ("ITEM 1A. RISK FACTORS\n\n46\n\nItem 2\n\nUnregistered "
                "Sales\n\n46\n\nItem 6\n\nExhibits\n\n47\n\n"
                "Signatures\n\n48\n\nITEM 2. PROPERTIES\n\nHQ.")
        self.assertIsNone(si.extract_sections(text)["risk_factors"])

    def test_short_no_material_change_section_kept(self):
        text = ("ITEM 1A. RISK FACTORS\n\nThere have been no material "
                "changes to the risk factors disclosed in our Annual "
                "Report on Form 10-K for the year then ended.\n\n"
                "ITEM 2. UNREGISTERED SALES\n\nNone.")
        risk = si.extract_sections(text)["risk_factors"]
        self.assertIn("no material changes", risk["text"])

    def test_jpm_contents_page_mdna_and_split_risk_heading(self):
        prose = ("The following discussion explains our results and "
                 "financial condition for the quarter in considerable "
                 "detail for investors.\n\n")
        text = ("Item 2.\n\nManagement's Discussion and Analysis of "
                "Financial Condition and Results of Operations.\n\n"
                "Executive Overview\n\n5\n\nLiquidity Risk\n\n40\n\n"
                "Item 3.\n\nQuantitative Disclosures.\n\n181\n\n"
                "Item 4.\n\nControls\n\n181\n\n"
                + prose * 200
                + "Item 3.\n\nQuantitative and Qualitative Disclosures "
                  "About Market Risk.\n\nSee MD&A.\n\n"
                  "Item 1A.\n\nRisk Factors.\n\nRefer to the risk "
                  "factors in our Annual Report on Form 10-K.\n\n"
                  "Item 2.\n\nUnregistered Sales\n\nNone.")
        sections = si.extract_sections(text)
        self.assertIn("following discussion explains",
                      sections["mdna"]["text"])
        self.assertNotIn("Executive Overview", sections["mdna"]["text"])
        self.assertIn("Refer to the risk factors",
                      sections["risk_factors"]["text"])

    def test_classify_missing(self):
        no_item = "PART II\n\nITEM 2. UNREGISTERED SALES\n\nNone."
        self.assertEqual(
            si.classify_missing_section(no_item, "risk_factors", "10-Q"),
            "absent_no_item")
        self.assertEqual(
            si.classify_missing_section(no_item, "risk_factors", "10-K/A"),
            "amendment_partial")
        unparsed = "ITEM 1A. RISK FACTORS\n\nITEM 2. PROPERTIES\n\nHQ."
        self.assertEqual(
            si.classify_missing_section(unparsed, "risk_factors", "10-Q"),
            "heading_unparsed")

class Phase23HeadingVariantsTest(unittest.TestCase):
    """Phase-21 2,000-filing sample: 49 section_missing patterns."""

    BODY = Phase15HeadingVariantsTest.BODY

    def _mdna(self, heading, tail="ITEM 3. QUANTITATIVE DISCLOSURES"):
        text = heading + "\n\n" + self.BODY * 3 + tail + "\n\nNone."
        return si.extract_sections(text)["mdna"]

    def _risk(self, heading, body=None):
        text = (heading + "\n\n" + (body or self.BODY * 3)
                + "ITEM 2. PROPERTIES\n\nHeadquarters.")
        return si.extract_sections(text)["risk_factors"]

    def test_item_separator_variants(self):
        for heading in (
            "Item 2 \u2013 Management's Discussion and Analysis of "
            "Financial Condition and Results of Operations",
            "ITEM 2 | Management's Discussion and Analysis of "
            "Financial Condition and Results of Operations",
            "ITEM 2 / MANAGEMENT'S DISCUSSION AND ANALYSIS OF "
            "FINANCIAL CONDITION AND RESULTS",
            "ITEM 2Management's Discussion and Analysis of Financial "
            "Condition and Results of Operations",
            "ITEM 7 MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL "
            "CONDITION AND RESULTS OF OPERATIONS",
            "Part I. Item 2. Management's Discussion and Analysis of "
            "Financial Condition and Results of Operations",
        ):
            self.assertIn("Demand and margins",
                          self._mdna(heading)["text"], heading)

    def test_mdna_title_variants(self):
        for heading in (
            "MANAGEMENT'S DISCUSSION & ANALYSIS",
            "ITEM 7. MANAGEMENT'S DISCUSSION AND ANALYSIS OF "
            "CONSOLIDATED FINANCIAL CONDITION AND RESULTS OF OPERATIONS",
            "Item 2.MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL "
            "CONDITION, AND RESULTS OF OPERATIONS",
            "Item 2. Management's Discussion and Analysis of Financial "
            "Condition and Result of Operations",
            "ITEM 2. MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL "
            "CONDITION AND RESULTS OF OPERATION",
            "Item 2. Management's Discussion and Analysis of Financial "
            "Condition and Results of Operations (dollars in millions, "
            "except per share data, unless otherwise indicated)",
            "Item 2. Management's Discussion and Analysis of Financial "
            "Condition and Results of Operations for the Three and Six "
            "Month Periods Ended June 30, 2018 and 2017",
        ):
            self.assertIn("Demand and margins",
                          self._mdna(heading)["text"], heading)

    def test_risk_heading_variants(self):
        for heading in (
            "ITEM 1A RISK FACTORS",
            "Item 1A \u2013 Risk Factors",
            "Item 1A -\nRisk Factors",
            "Item 1A.Risk\n Factors",
            "\ufeffItem 1A. Risk Factors",
            "Item 1A.\u2003 Risk Factors",
        ):
            self.assertIn("Demand and margins",
                          self._risk(heading)["text"], heading)

    def test_risk_heading_dash_prose_same_line(self):
        risk = self._risk(
            "Item 1A. Risk Factors \u2014 There are a number of "
            "factors that may adversely affect the Company's business, "
            "financial results or stock price in future periods.",
            body="")
        self.assertIn("adversely affect", risk["text"])

    def test_short_prose_risk_body_not_toc(self):
        # Incorporated-by-reference prose with short lines around it
        # (ECL/DE/ROL/GEV style) is a real section, not a TOC fragment.
        body = ("\u200b\n\nIn our report on Form 10-K for the year "
                "ended December 31, 2022, we identify under Item 1A "
                "important factors which could affect our financial "
                "performance in future periods.\n\n22\n\n")
        risk = self._risk("Item 1A. Risk Factors", body=body)
        self.assertIn("important factors", risk["text"])

    def test_prose_cross_reference_is_not_boundary(self):
        # DGX style: body opens with a line-start cross-reference.
        body = (" Item 1A. of our Annual Report on Form 10-K for the "
                "year ended December 31, 2025 includes a discussion of "
                "our risk factors. There have been no material changes "
                "in the risk factors since that report was filed.\n\n")
        risk = self._risk("Item 1A. Risk Factors", body=body)
        self.assertIn("no material changes", risk["text"])

    def test_own_item_subheading_does_not_end_section(self):
        # AIG style: in-MD&A subheading repeats the item number.
        text = ("ITEM 2 | Management's Discussion and Analysis of "
                "Financial Condition and Results of Operations\n\n"
                + self.BODY * 3
                + "ITEM 2 | Use of Non-GAAP Measures\n\n"
                + self.BODY * 3
                + "ITEM 3. QUANTITATIVE DISCLOSURES\n\nNone.")
        mdna = si.extract_sections(text)["mdna"]
        self.assertGreater(len(mdna["text"]), len(self.BODY) * 5)

    def test_contents_only_risk_heading_stays_missing(self):
        # GEV/GE style: heading only in the Part II contents list,
        # content incorporated by reference in a footnote. Never
        # fabricate a section from the contents list.
        text = ("Item 1.Legal Proceedings\n27-28\n\n"
                "Item 1A.Risk Factors(a)\n\n"
                "Item 2.Unregistered Sales of Equity Securities\n\n"
                "Item 6.Exhibits\n33-34\n\n"
                "(a) For a discussion of our risk factors, refer to "
                "the information statement furnished as an exhibit to "
                "a Current Report on Form 8-K earlier this year.\n")
        self.assertIsNone(si.extract_sections(text)["risk_factors"])


if __name__ == "__main__":
    unittest.main()
