"""Phase 16 tests: pack structure, blinding, gate, pre-registered scoring."""
import copy, json, os, sys, unittest
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "baserate-groundtruth"))
sys.path.insert(0, os.path.join(HERE, "..", "groundtruth"))
import agreement, make_pack60, scoring  # noqa: E402

load = lambda p: json.load(open(os.path.join(HERE, p)))  # noqa: E731
SAMPLE = os.path.join(HERE, "..", "baserate-extraction",
                      "output_phase14", "sample_500.json")
LEDGER = os.path.join(HERE, "..", "baserate-extraction",
                      "output_phase14", "ledger.jsonl")


def fake_labelled(sheet_data, overall="wider", n_signals=1):
    d = copy.deepcopy(sheet_data)
    d["labelled_at"] = "2026-12-26"
    for f in d["filings"]:
        f["minutes_spent"] = 9
        f["overall_uncertainty"] = overall if n_signals else \
            "insufficient_evidence"
        f["signals"] = [{
            "category": "demand", "change_vs_prior": "increased",
            "uncertainty_effect": "wider", "section": "MD&A",
            "evidence_quote": "demand uncertainty increased materially",
            "summary": "Demand uncertainty increased"}] * n_signals
    return d


class TestPackStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = load("pack60_manifest.json")
        cls.sheets = {n: load(n) for n in (
            "labels_jinansh_stageA.json", "labels_shaurya_stageA.json",
            "labels_jinansh_stageB.json", "labels_shaurya_stageB.json")}

    def test_60_filings_20_core_40_split_disjoint(self):
        rows = self.manifest["filings"]
        self.assertEqual(len(rows), 60)
        self.assertEqual(len({r["accession"] for r in rows}), 60)
        core = [r for r in rows if r["stage"] == "A"]
        split = [r for r in rows if r["stage"] == "B"]
        self.assertEqual((len(core), len(split)), (20, 40))
        self.assertEqual(Counter(r["assigned_labeller"] for r in split),
                         {"jinansh": 20, "shaurya": 20})
        self.assertFalse({r["accession"] for r in core}
                         & {r["accession"] for r in split})

    def test_ticker_caps_and_sector_spread(self):
        rows = self.manifest["filings"]
        core = [r for r in rows if r["stage"] == "A"]
        self.assertEqual(len({r["ticker"] for r in core}), 20)
        self.assertEqual(len({r["sector"] for r in core}), 11)
        for lab in ("jinansh", "shaurya"):
            mine = [r for r in rows if r["stage"] == "B"
                    and r["assigned_labeller"] == lab]
            self.assertEqual(len({r["ticker"] for r in mine}), 20)
        self.assertEqual(len({r["ticker"] for r in rows}), 60)
        self.assertEqual(len({r["sector"] for r in rows}), 11)

    def test_stratification_bands_and_forms(self):
        core = [r for r in self.manifest["filings"] if r["stage"] == "A"]
        self.assertEqual(Counter(r["year_band"] for r in core),
                         {"2016-2018": 5, "2019-2021": 5,
                          "2022-2024": 6, "2025-2026": 4})
        self.assertEqual(Counter(r["form"] for r in core),
                         {"10-Q": 15, "10-K": 5})

    def test_sheets_match_manifest_and_each_other(self):
        core_acc = {r["accession"] for r in self.manifest["filings"]
                    if r["stage"] == "A"}
        a_j = [f["accession"] for f in
               self.sheets["labels_jinansh_stageA.json"]["filings"]]
        a_s = [f["accession"] for f in
               self.sheets["labels_shaurya_stageA.json"]["filings"]]
        self.assertEqual(set(a_j), core_acc)
        self.assertEqual(set(a_s), core_acc)
        self.assertNotEqual(a_j, a_s)  # different shuffled order
        for lab in ("jinansh", "shaurya"):
            want = {r["accession"] for r in self.manifest["filings"]
                    if r["stage"] == "B"
                    and r["assigned_labeller"] == lab}
            got = {f["accession"] for f in
                   self.sheets[f"labels_{lab}_stageB.json"]["filings"]}
            self.assertEqual(got, want)

    @unittest.skipUnless(os.path.exists(SAMPLE), "sample_500 not in repo copy")
    def test_drawn_only_from_sample_500(self):
        sample_acc = {r["accession"] for r in json.load(open(SAMPLE))}
        self.assertTrue({r["accession"] for r in self.manifest["filings"]}
                        <= sample_acc)

    @unittest.skipUnless(os.path.exists(SAMPLE), "sample_500 not in repo copy")
    def test_deterministic_redraw_identical(self):
        rows = json.load(open(SAMPLE))
        manifest2, sheets2 = make_pack60.build(rows)
        self.assertEqual([r["accession"] for r in manifest2["filings"]],
                         [r["accession"] for r in self.manifest["filings"]])
        for name, data in sheets2.items():
            self.assertEqual(data, self.sheets[name], name)


class TestBlinding(unittest.TestCase):
    def test_no_mock_leak_in_any_sheet(self):
        for name in ("labels_jinansh_stageA.json",
                     "labels_shaurya_stageA.json",
                     "labels_jinansh_stageB.json",
                     "labels_shaurya_stageB.json"):
            raw = open(os.path.join(HERE, name)).read()
            make_pack60.assert_no_leak(json.loads(raw))
            for forbidden in ("mock", "section_missing", '"extraction":',
                              "sector", "stage", "categories",
                              "insufficient_evidence\"") :
                if forbidden == "insufficient_evidence\"":
                    continue  # blank default overall_uncertainty, allowed
                self.assertNotIn(forbidden, raw, f"{forbidden} in {name}")

    def test_leak_detector_catches_mock_status(self):
        sheet_data = load("labels_jinansh_stageA.json")
        bad = copy.deepcopy(sheet_data)
        bad["filings"][0]["status"] = "section_missing"
        with self.assertRaises(AssertionError):
            make_pack60.assert_no_leak(bad)
        bad2 = copy.deepcopy(sheet_data)
        bad2["filings"][0]["signals"] = [{"category": "demand"}]
        with self.assertRaises(AssertionError):
            make_pack60.assert_no_leak(bad2)

    def test_blank_sheets_valid_per_schema(self):
        for name in ("labels_jinansh_stageA.json",
                     "labels_shaurya_stageA.json",
                     "labels_jinansh_stageB.json",
                     "labels_shaurya_stageB.json"):
            self.assertEqual(agreement.validate_labels(load(name)), [], name)

    @unittest.skipUnless(os.path.exists(LEDGER), "ledger not in repo copy")
    def test_failure_strata_not_oversampled(self):
        # Coordinator-only check: pack's mock section_missing share must
        # not exceed the 500-sample share by more than sampling noise.
        manifest = load("pack60_manifest.json")
        pack_acc = {r["accession"] for r in manifest["filings"]}
        rows = [json.loads(l) for l in open(LEDGER)]
        pop = [r for r in rows]
        in_pack = [r for r in rows if r["accession"] in pack_acc]
        pop_rate = sum(r["status"] == "section_missing" for r in pop) / len(pop)
        pack_rate = (sum(r["status"] == "section_missing" for r in in_pack)
                     / len(in_pack))
        self.assertLessEqual(pack_rate, pop_rate + 0.05)


class TestGateAndScoring(unittest.TestCase):
    def test_gate_pass_and_fail(self):
        a = fake_labelled(load("labels_jinansh_stageA.json"))
        b = fake_labelled(load("labels_shaurya_stageA.json"))
        r = scoring.stage_a_gate(a, b)
        self.assertEqual(r["n"], 20)
        self.assertTrue(r["gate_pass"])
        self.assertEqual(r["decision"], "RELEASE_STAGE_B")
        # Flip half of B to narrower -> kappa collapses below gate.
        b2 = copy.deepcopy(b)
        for f in b2["filings"][:10]:
            f["overall_uncertainty"] = "narrower"
            f["signals"][0]["uncertainty_effect"] = "narrower"
        r2 = scoring.stage_a_gate(a, b2)
        self.assertFalse(r2["gate_pass"])
        self.assertIn("STOP", r2["decision"])

    def test_gate_refuses_blank_sheets(self):
        with self.assertRaises(ValueError):
            scoring.stage_a_gate(load("labels_jinansh_stageA.json"),
                                 load("labels_shaurya_stageA.json"))

    def test_wilson_interval(self):
        lo, hi = scoring.wilson(50, 100)
        self.assertAlmostEqual(lo, 0.4038, places=3)
        self.assertAlmostEqual(hi, 0.5962, places=3)
        self.assertEqual(scoring.wilson(0, 0), (None, None))

    @unittest.skipUnless(os.path.exists(LEDGER), "ledger not in repo copy")
    def test_gold_assembly_and_mock_floor_scoring(self):
        manifest = load("pack60_manifest.json")
        gold_a = fake_labelled(load("labels_jinansh_stageA.json"))
        gold_a["labeller"] = "adjudicated"
        b_j = fake_labelled(load("labels_jinansh_stageB.json"))
        b_s = fake_labelled(load("labels_shaurya_stageB.json"))
        gold = scoring.assemble_gold(gold_a, [b_j, b_s], manifest)
        self.assertEqual(len(gold), 60)
        rows = [json.loads(l) for l in open(LEDGER)]
        r = scoring.score_model(gold, rows, "mock_keyword_pipeline")
        self.assertEqual(r["filings_scored"], 60)
        self.assertEqual(r["gold_signals"], 60)
        self.assertGreater(r["model_signals"], 60)  # pooled <=10/filing
        self.assertIsNotNone(r["f1"])
        self.assertLessEqual(r["f1_bootstrap95"][0], r["f1"])
        self.assertGreaterEqual(r["f1_bootstrap95"][1], 0)
        self.assertEqual(r["spec_sha256"], scoring.SPEC_SHA256)
        self.assertIn("single-labelled", r["disclosure"])
        # Wrong-labeller Stage B sheet must be rejected.
        wrong = copy.deepcopy(b_j); wrong["labeller"] = "shaurya"
        with self.assertRaises(ValueError):
            scoring.assemble_gold(gold_a, [wrong, b_s], manifest)

    def test_derive_overall_frozen_rule(self):
        sig = lambda e: {"uncertainty_effect": e}  # noqa: E731
        self.assertEqual(scoring.derive_overall([]),
                         "insufficient_evidence")
        self.assertEqual(scoring.derive_overall([sig("unclear")]),
                         "unchanged")
        self.assertEqual(scoring.derive_overall(
            [sig("wider"), sig("narrower")]), "unchanged")
        self.assertEqual(scoring.derive_overall(
            [sig("wider"), sig("wider"), sig("narrower")]), "wider")


if __name__ == "__main__":
    unittest.main()
