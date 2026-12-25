import copy, json, sys, tempfile, unittest
from pathlib import Path
from baserate.build_data import build_data, main, to_frontend_analogues, to_frontend_ranges

HERE = Path(__file__).parent / "fixtures"
load = lambda n: json.loads((HERE / n).read_text())

class TestBuildData(unittest.TestCase):
    def setUp(self):
        self.quant = load("golden_quant.json")
        self.master, self.signals, self.sources = (load("golden_master.json"),
                                                   load("golden_signals.json"), load("golden_sources.json"))

    def test_golden(self):
        data = build_data([self.quant], self.master, self.signals, self.sources, sample=True)
        self.assertEqual(data, load("golden_data.json"))

    def test_ranges_percent_and_sorted(self):
        r = to_frontend_ranges(self.quant)
        self.assertEqual([x["days"] for x in r], [1, 5, 20])
        self.assertEqual(r[0]["typical"], 0.9); self.assertEqual(r[0]["n"], 299)

    def test_invalid_signals_quarantined_tier_a(self):
        bad = copy.deepcopy(self.signals)
        bad["DEMO"]["signals"][0]["evidence_quote"] = "Invented quote not in filing."
        data = build_data([self.quant], self.master, bad, self.sources)
        t = data["tickers"]["DEMO"]
        self.assertEqual(t["signals"], []); self.assertIsNone(t["filing"])
        self.assertIn("quarantined", t)

    def test_invalid_signals_strict_raises(self):
        bad = copy.deepcopy(self.signals)
        bad["DEMO"]["signals"][0]["summary"] = "Investors should buy now."
        with self.assertRaises(ValueError):
            build_data([self.quant], self.master, bad, self.sources, strict=True)

    def test_future_filing_quarantined_point_in_time(self):
        bad = copy.deepcopy(self.signals); bad["DEMO"]["filed_at"] = "2026-11-19T21:05:00Z"
        t = build_data([self.quant], self.master, bad, self.sources, sample=True)["tickers"]["DEMO"]
        self.assertEqual(t["signals"], []); self.assertIsNone(t["filing"])
        self.assertTrue(any("point-in-time" in e for e in t["quarantined"]))

    def test_verdict_softened_until_width_tested(self):
        t = build_data([self.quant], self.master, self.signals, self.sources, sample=True)["tickers"]["DEMO"]
        self.assertIn("untested", t["filingVerdict"]); self.assertFalse(t["widthTested"])
        self.assertNotIn("point to wider", t["verdict"])
        tested = build_data([self.quant], self.master, self.signals, self.sources,
                            analogue_verdicts={"DEMO": "wider"})["tickers"]["DEMO"]
        self.assertTrue(tested["widthTested"]); self.assertIn("wider", tested["filingVerdict"])

    def test_accession_and_edgar_fields(self):
        t = build_data([self.quant], self.master, self.signals, self.sources, sample=True)["tickers"]["DEMO"]
        self.assertEqual(t["filing"]["accession"], "0001-25-000001")
        self.assertIsNone(t["filing"]["edgarUrl"])  # never fake a link for sample data
        self.assertIn("fictional accession", t["signals"][0]["citationNote"])
        real = copy.deepcopy(self.signals); real["DEMO"]["cik"] = 1045810
        real["DEMO"]["accession_number"] = "0001045810-25-000001"
        t2 = build_data([self.quant], self.master, real, self.sources)["tickers"]["DEMO"]
        self.assertEqual(t2["filing"]["edgarUrl"],
            "https://www.sec.gov/Archives/edgar/data/1045810/000104581025000001/0001045810-25-000001-index.html")
        self.assertEqual(t2["signals"][0]["accession"], "0001045810-25-000001")

    def test_asymmetry_and_overlapping_n_disclosed(self):
        t = build_data([self.quant], self.master, self.signals, self.sources, sample=True)["tickers"]["DEMO"]
        r20 = [r for r in t["ranges"] if r["days"] == 20][0]
        self.assertEqual(r20["middleHalf"], [r20["p25"], r20["p75"]])
        self.assertTrue(r20["overlapping"]); self.assertIn("overlapping", r20["nNote"])
        self.assertIn("middle half", t["verdict"]); self.assertIn("not symmetric", t["verdict"])
        self.assertLessEqual(t["filing"]["filed"], t["asOf"])

    def test_real_rates_with_sample_signals_labelled(self):
        data = build_data([self.quant], self.master, self.signals, self.sources,
                          sample_signals=True, price_source="Yahoo Finance chart API adjusted close")
        self.assertFalse(data["sample"]); self.assertTrue(data["sampleSignals"])
        self.assertIn("Yahoo Finance", data["priceSource"])
        t = data["tickers"]["DEMO"]
        self.assertTrue(t["sampleSignals"]); self.assertTrue(t["filing"]["sample"])
        self.assertTrue(t["signals"][0]["sample"]); self.assertIsNone(t["filing"]["edgarUrl"])
        self.assertIn("Sample filing", t["filing"]["badge"])
        self.assertIn("not from this company's filing", t["signals"][0]["citationNote"])

    def test_no_extraction_base_only(self):
        # Tier-A honesty: no extraction is "not extracted yet", not an
        # analogue verdict and not a sample filing.
        data = build_data([self.quant], self.master)
        t = data["tickers"]["DEMO"]
        self.assertEqual(t["filingVerdict"], "Filing not extracted yet")
        self.assertIsNone(t["filing"]); self.assertEqual(t["signals"], [])
        self.assertFalse(t["sampleSignals"]); self.assertFalse(t["widthTested"])
        self.assertIn("has not been extracted yet", t["verdict"])
        self.assertIn("base rates only", t["verdict"])
        self.assertEqual(t["analogues"], [])
        self.assertNotIn("analogueMeta", t)
        self.assertNotIn("sample", data)
        self.assertNotIn("sampleSignals", data)

    def test_mixed_real_mock_pilot_and_sample_signals_per_ticker(self):
        # NVDA-style real filing via mock pilot + DEMO sample signals in one
        # build: labelling must stay per ticker, never global.
        quant_nvda = copy.deepcopy(self.quant); quant_nvda["ticker"] = "NVDA"
        real = copy.deepcopy(self.signals["DEMO"])
        real.update(ticker="NVDA", cik=1045810,
                    accession_number="0001045810-26-000101",
                    overall_uncertainty="insufficient_evidence",
                    extraction_method="mock_keyword_pilot",
                    extraction_note="Real EDGAR filing; mock keyword pilot, not Nebius AI Cloud.",
                    sample_signals=False)
        real["signals"][0].update(change_vs_prior="unclear", uncertainty_effect="unclear")
        sample_ext = copy.deepcopy(self.signals["DEMO"]); sample_ext["sample_signals"] = True
        data = build_data([quant_nvda, self.quant],
                          {**self.master, "NVDA": {"name": "NVIDIA", "sector": "Information Technology", "cik": 1045810}},
                          {"NVDA": real, "DEMO": sample_ext},
                          {"NVDA": self.sources["DEMO"], "DEMO": self.sources["DEMO"]},
                          price_source="Yahoo Finance chart API adjusted close")
        self.assertFalse(data["sample"]); self.assertTrue(data["sampleSignals"])
        self.assertEqual(data["sampleSignalTickers"], ["DEMO"])
        nvda, demo = data["tickers"]["NVDA"], data["tickers"]["DEMO"]
        self.assertFalse(nvda["sampleSignals"])
        self.assertNotIn("sample", nvda["filing"]); self.assertNotIn("sample", nvda["signals"][0])
        self.assertEqual(nvda["filing"]["accession"], "0001045810-26-000101")
        self.assertEqual(nvda["filing"]["edgarUrl"],
            "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000101/0001045810-26-000101-index.html")
        self.assertEqual(nvda["extractionMethod"], "mock_keyword_pilot")
        self.assertEqual(nvda["filing"]["extractionMethod"], "mock_keyword_pilot")
        self.assertEqual(nvda["signals"][0]["extractionMethod"], "mock_keyword_pilot")
        self.assertIn("not Nebius", nvda["filing"]["extractionNote"])
        self.assertIn("not Nebius", nvda["signals"][0]["citationNote"])
        self.assertNotIn("Sample filing", nvda["filing"]["badge"])
        # Mock pilot makes no width claim.
        self.assertEqual(nvda["filingVerdict"], "Filing change: insufficient evidence")
        self.assertFalse(nvda["widthTested"])
        self.assertTrue(demo["sampleSignals"]); self.assertTrue(demo["filing"]["sample"])
        self.assertIsNone(demo["filing"]["edgarUrl"])

    def test_sample_signals_collection_and_cli_tickers(self):
        data = build_data([self.quant], self.master, self.signals, self.sources,
                          sample_signals={"OTHER"})
        self.assertNotIn("sampleSignals", data)  # DEMO not in the sample set
        self.assertFalse(data["tickers"]["DEMO"]["sampleSignals"])
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "data.json")
            rc = main(["--quant", str(HERE / "golden_quant.json"),
                       "--master", str(HERE / "golden_master.json"),
                       "--signals", str(HERE / "golden_signals.json"),
                       "--sources", str(HERE / "golden_sources.json"),
                       "--sample-signals-tickers", "DEMO", "--out", out])
            self.assertEqual(rc, 0)
            t = json.loads(Path(out).read_text())["tickers"]["DEMO"]
            self.assertTrue(t["sampleSignals"]); self.assertTrue(t["filing"]["sample"])

class TestAnalogues(unittest.TestCase):
    def setUp(self):
        self.quant = load("golden_quant.json")
        self.master, self.signals, self.sources = (load("golden_master.json"),
                                                   load("golden_signals.json"), load("golden_sources.json"))
        self.analogues = load("golden_analogues.json")

    def build(self, analogues=None, signals=None, **kw):
        return build_data([self.quant], self.master,
                          self.signals if signals is None else signals, self.sources,
                          analogues=self.analogues if analogues is None else analogues,
                          **kw)["tickers"]["DEMO"]

    def test_engine_output_maps_to_cards_summary_and_chip(self):
        t = self.build()
        # analogue width test supersedes the filing-signal chip/sentence
        self.assertEqual(t["filingVerdict"], "Moves were bigger in similar times")
        self.assertIn("In similar past filings, moves were wider than usual.", t["verdict"])
        self.assertNotIn("not yet analogue-tested", t["verdict"])
        self.assertNotIn("untested", t["verdict"])  # QA wording gone once tested
        self.assertTrue(t["widthTested"])
        self.assertIn("In 18 similar cases (effective sample 16.4)", t["analogueSummary"])
        self.assertIn("14 same ticker, 4 sector peers", t["analogueSummary"])
        self.assertIn("median 20-day move ±6.8% vs typical ±4.5%", t["analogueSummary"])
        self.assertIn("width ratio 1.51, 95% CI 1.08–2.03", t["analogueSummary"])
        self.assertEqual(t["analogueMeta"]["status"], "ok")
        self.assertEqual(t["analogueMeta"]["widthRatio"], 1.51)

    def test_cards_closest_first_capped_and_frontend_shaped(self):
        cards = self.build()["analogues"]
        self.assertEqual(len(cards), 6)  # cap; 7 usable cases in fixture
        self.assertEqual([c["distance"] for c in cards],
                         sorted(c["distance"] for c in cards))
        first = cards[0]  # closest is the sector peer, disclosed in label
        self.assertEqual(first["date"], "Aug 2024")
        self.assertTrue(first["label"].startswith("PEER 10-Q"))
        self.assertEqual(first["outcome20"], 2.3)
        self.assertEqual(first["typical"], 4.5)  # quant 20d typical, percent
        for c in cards:  # prototype app.js contract
            self.assertIsInstance(c["date"], str)
            self.assertIsInstance(c["label"], str)
            self.assertIsInstance(c["outcome20"], (int, float))
            self.assertIsInstance(c["typical"], (int, float))
        # case without a 20d outcome is skipped, never fabricated
        self.assertNotIn("2021-06-01", [c["filed"] for c in cards])

    def test_insufficient_suppresses_cards_and_verdict(self):
        a = copy.deepcopy(self.analogues)
        a["DEMO"].update(status="insufficient_cases", verdict="insufficient_cases",
                         n=4, n_eff=3.5)
        t = self.build(a)
        self.assertEqual(t["analogues"], [])
        self.assertEqual(t["filingVerdict"], "Not enough similar cases")
        self.assertFalse(t["widthTested"])
        self.assertIn("Not enough similar cases to say (found 4", t["analogueSummary"])

    def test_exploratory_shows_cards_without_verdict(self):
        a = copy.deepcopy(self.analogues)
        a["DEMO"].update(status="exploratory", verdict="exploratory", n_eff=11.0)
        t = self.build(a)
        self.assertTrue(t["analogues"])
        self.assertEqual(t["filingVerdict"], "Similar cases: exploratory only")
        self.assertFalse(t["widthTested"])
        self.assertIn("Exploratory only", t["analogueSummary"])

    def test_narrower_and_no_clear_change_chips(self):
        for verdict, chip in (("narrower", "Moves were smaller in similar times"),
                              ("no_clear_change", "No clear change")):
            a = copy.deepcopy(self.analogues)
            a["DEMO"]["verdict"] = verdict
            t = self.build(a)
            self.assertEqual(t["filingVerdict"], chip)
            self.assertTrue(t["widthTested"])

    def test_ticker_mismatch_and_bad_status_raise(self):
        a = copy.deepcopy(self.analogues); a["DEMO"]["ticker"] = "OTHER"
        with self.assertRaises(ValueError):
            self.build(a)
        a = copy.deepcopy(self.analogues); a["DEMO"]["status"] = "great"
        with self.assertRaises(ValueError):
            self.build(a)

    def test_list_passthrough_backwards_compatible(self):
        cards = [{"date": "Mar 2023", "label": "x", "outcome20": 1.0, "typical": 4.5}]
        t = self.build({"DEMO": cards})
        self.assertEqual(t["analogues"], cards)
        self.assertNotIn("analogueMeta", t)

    def test_engine_supersedes_analogue_verdict_param(self):
        # Both width-test inputs present: the engine result is the authority,
        # including refusing a verdict the bare analogue_verdict would claim.
        a = copy.deepcopy(self.analogues)
        a["DEMO"].update(status="exploratory", verdict="exploratory", n_eff=11.0)
        t = self.build(a, analogue_verdicts={"DEMO": "wider"})
        self.assertEqual(t["filingVerdict"], "Similar cases: exploratory only")
        self.assertFalse(t["widthTested"])

    def test_quarantined_signals_still_show_analogues(self):
        bad = copy.deepcopy(self.signals)
        bad["DEMO"]["signals"][0]["evidence_quote"] = "Invented quote not in filing."
        t = self.build(signals=bad)
        self.assertEqual(t["signals"], []); self.assertIsNone(t["filing"])
        self.assertIn("quarantined", t)
        self.assertEqual(t["filingVerdict"], "Moves were bigger in similar times")
        self.assertTrue(t["analogues"]); self.assertTrue(t["widthTested"])

    def test_real_engine_end_to_end(self):
        from baserate.analogues import find_analogues, synthetic_events
        quant = copy.deepcopy(self.quant); quant["ticker"] = "NVDA"
        result = find_analogues(
            {"ticker": "NVDA", "sector": "Semiconductors", "filing_type": "10-Q",
             "filed_at": "2026-11-19", "vol_percentile": 72, "vix": 22,
             "signals": ["supply_constraints:increased", "guidance:maintained"]},
            synthetic_events(),
            {str(h): {"median_abs_move": m}
             for h, m in ((1, 0.00843), (5, 0.01686), (20, 0.03372))})
        t = build_data([quant], {"NVDA": {"name": "NVIDIA", "sector": "Semiconductors"}},
                       analogues={"NVDA": result})["tickers"]["NVDA"]
        self.assertEqual(result["verdict"], "wider")
        self.assertEqual(t["filingVerdict"], "Moves were bigger in similar times")
        self.assertTrue(t["analogues"])
        self.assertEqual(t["analogues"][0]["typical"], 4.5)

    def test_cli_analogues_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "data.json")
            rc = main(["--quant", str(HERE / "golden_quant.json"),
                       "--master", str(HERE / "golden_master.json"),
                       "--analogues", str(HERE / "golden_analogues.json"),
                       "--out", out])
            self.assertEqual(rc, 0)
            t = json.loads(Path(out).read_text())["tickers"]["DEMO"]
            self.assertEqual(t["filingVerdict"], "Moves were bigger in similar times")
            self.assertEqual(len(t["analogues"]), 6)

if __name__ == "__main__":
    unittest.main()
