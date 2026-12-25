import copy, json, os, unittest
import agreement, make_pack

HERE = os.path.dirname(os.path.abspath(__file__))
load = lambda p: json.load(open(os.path.join(HERE, p)))

class TestValidate(unittest.TestCase):
    def setUp(self):
        self.a = load("examples/labels_demo_a.json")
    def test_demo_valid(self):
        self.assertEqual(agreement.validate_labels(self.a), [])
        self.assertEqual(agreement.validate_labels(load("examples/labels_demo_b.json")), [])
    def test_blank_sheets_valid_but_unlabelled(self):
        for lab in ("jinansh", "shaurya"):
            sheet = load(f"labels_{lab}.json")
            self.assertEqual(agreement.validate_labels(sheet), [], lab)
            self.assertTrue(all(not f["signals"] for f in sheet["filings"]))
    def test_bad_enum_and_banned_and_number(self):
        bad = copy.deepcopy(self.a)
        s = bad["filings"][0]["signals"][0]
        s["category"] = "vibes"; s["summary"] = "buy now, up 99%"
        errs = agreement.validate_labels(bad)
        self.assertTrue(any("category" in e for e in errs))
        self.assertTrue(any("directional" in e for e in errs))
        self.assertTrue(any("99" in e for e in errs))
    def test_empty_signals_rule_both_ways(self):
        bad = copy.deepcopy(self.a)
        bad["filings"][0]["signals"] = []
        self.assertTrue(any("insufficient_evidence" in e
                            for e in agreement.validate_labels(bad)))
        bad2 = copy.deepcopy(self.a)
        bad2["filings"][0]["overall_uncertainty"] = "insufficient_evidence"
        self.assertTrue(any("signals present" in e
                            for e in agreement.validate_labels(bad2)))
    def test_duplicate_accession_and_too_many_signals(self):
        bad = copy.deepcopy(self.a)
        bad["filings"][1]["accession"] = bad["filings"][0]["accession"]
        bad["filings"][0]["signals"] *= 3
        errs = agreement.validate_labels(bad)
        self.assertTrue(any("duplicate" in e for e in errs))
        self.assertTrue(any("too many" in e for e in errs))

class TestMetrics(unittest.TestCase):
    def test_kappa_perfect_and_chance(self):
        self.assertEqual(agreement.cohen_kappa([("wider","wider"),("narrower","narrower")]), 1.0)
        self.assertAlmostEqual(
            agreement.cohen_kappa([("w","w"),("w","n"),("n","w"),("n","n")]), 0.0)
        self.assertIsNone(agreement.cohen_kappa([]))
    def test_jaccard(self):
        self.assertEqual(agreement.jaccard([], []), 1.0)
        self.assertAlmostEqual(agreement.jaccard({"a","b"}, {"b","c"}), 1/3)
    def test_demo_agreement_numbers(self):
        r = agreement.agreement(load("examples/labels_demo_a.json"),
                                load("examples/labels_demo_b.json"))
        self.assertEqual(r["filings_common"], 3)
        self.assertAlmostEqual(r["overall_uncertainty"]["exact_agreement"], 2/3)
        self.assertAlmostEqual(r["overall_uncertainty"]["cohen_kappa"], 4/7)
        self.assertEqual(r["signals"]["matched"], 2)
        self.assertAlmostEqual(r["signals"]["f1"], 2/3)
        self.assertEqual(r["matched_field_agreement"]["category"], 1.0)
        self.assertTrue(any(d["kind"] == "unmatched_signal_a" for d in r["disagreements"]))
    def test_identical_sheets_perfect(self):
        a = load("examples/labels_demo_a.json")
        r = agreement.agreement(a, copy.deepcopy(a))
        self.assertEqual(r["overall_uncertainty"]["cohen_kappa"], 1.0)
        self.assertEqual(r["signals"]["f1"], 1.0)
        self.assertEqual(r["disagreements"], [])

class TestPack(unittest.TestCase):
    def test_manifest_stratified_15(self):
        m = load("pack_manifest.json")
        self.assertEqual(m["n"], 15)
        from collections import Counter
        tickers = Counter(f["ticker"] for f in m["filings"])
        forms = Counter(f["form"] for f in m["filings"])
        self.assertEqual(set(tickers), {"NVDA", "AAPL", "JPM"})
        self.assertTrue(all(v == 5 for v in tickers.values()), tickers)
        self.assertEqual(set(forms), {"10-K", "10-Q"})
        self.assertEqual(len({f["accession"] for f in m["filings"]}), 15)
    def test_sheets_same_set_different_order_no_leak(self):
        j, s = load("labels_jinansh.json"), load("labels_shaurya.json")
        aj = [f["accession"] for f in j["filings"]]
        as_ = [f["accession"] for f in s["filings"]]
        self.assertEqual(set(aj), set(as_))
        self.assertNotEqual(aj, as_)
        for sheet in (j, s):  # blind: no extraction/model fields anywhere
            blob = json.dumps(sheet).lower()
            for leak in ("evidence_quote", "summary", "category", "mock", "nebius"):
                self.assertNotIn(leak, blob)
    def test_select_deterministic(self):
        manifest = os.path.join(HERE, "..", "baserate-data", "output", "filings.jsonl")
        if not os.path.exists(manifest):
            self.skipTest("local filings manifest not in repo (cache excluded)")
        rows = [json.loads(l) for l in open(manifest)]
        p1 = [r["accession"] for r in make_pack.select(rows, 15, 20261225)]
        p2 = [r["accession"] for r in make_pack.select(rows, 15, 20261225)]
        self.assertEqual(p1, p2)
        self.assertEqual(set(p1), {f["accession"] for f in load("pack_manifest.json")["filings"]})

if __name__ == "__main__":
    unittest.main()
