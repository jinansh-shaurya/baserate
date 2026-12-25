import json, tempfile, unittest
from pathlib import Path
from baserate.extraction_pipeline import (assign_tiers, fetch_queue, find_local_texts,
                      load_filings, run_pipeline, stratified_sample,
                      targeted_excerpt)

FILING_TEXT = """ACME CORP FORM 10-Q
ITEM 1A. RISK FACTORS
Supply constraints and uncertain demand could adversely affect shipments
and margins in future periods. Competition remains intense across our
markets and regulatory compliance costs continue to rise each year.
ITEM 2. MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION
AND RESULTS OF OPERATIONS
Demand increased during the quarter as orders and backlog grew steadily.
Margin pressure continued from cost increase in components and freight.
Liquidity remained adequate with cash flow from operations funding debt
service and capital spending. The company updated its guidance and
outlook for the coming year. Litigation matters are described in the
notes to the financial statements in this report.
ITEM 3. QUANTITATIVE DISCLOSURES
None.
"""

def manifest(tmp, n_tickers=3, per=4):
    rows = []
    for t in range(n_tickers):
        for i in range(per):
            rows.append({"ticker": f"T{t}", "accession": f"000000000{t}-2{i}-00000{i}",
                         "form": "10-Q" if i % 2 else "10-K",
                         "filing_date": f"202{i}-03-01",
                         "available_at": f"202{i}-03-01T21:00:00Z",
                         "report_date": f"202{i}-01-31",
                         "url": "https://www.sec.gov/example"})
    p = Path(tmp) / "filings.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return p, rows

class TestManifest(unittest.TestCase):
    def test_dedupe_and_point_in_time_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, rows = manifest(tmp)
            with p.open("a") as fh:
                fh.write(json.dumps(rows[0]) + "\n")  # duplicate accession
                bad = {**rows[1], "accession": "0000000009-26-000001"}
                del bad["available_at"]
                fh.write(json.dumps(bad) + "\n")
            usable, rejected = load_filings(p)
            self.assertEqual(len(usable), 12)
            self.assertEqual(len(rejected), 2)

    def test_latest_tier_per_ticker_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, _ = manifest(tmp)
            filings = assign_tiers(load_filings(p)[0])
            latest = [f for f in filings if f["tier"] == "latest"]
            self.assertEqual(len(latest), 3)
            self.assertTrue(all(f["tier"] == "historical"
                                for f in filings if f not in latest))

    def test_stratified_sample_deterministic_no_padding(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, _ = manifest(tmp)
            filings = assign_tiers(load_filings(p)[0])
            a = stratified_sample(filings, n=500, seed=7)
            b = stratified_sample(filings, n=500, seed=7)
            self.assertEqual([f["accession"] for f in a],
                             [f["accession"] for f in b])
            self.assertEqual(len(a), 12)  # shortfall, never padded
            self.assertEqual(len({f["accession"] for f in a}), 12)
            small = stratified_sample(filings, n=6, seed=7)
            self.assertEqual({f["ticker"] for f in small}, {"T0", "T1", "T2"})

class TestExcerpt(unittest.TestCase):
    def test_historical_cap_3k_and_verbatim(self):
        text = " ".join(
            f"Demand and margin risk sentence number {i} discusses "
            f"uncertain supply constraints and competition effects."
            for i in range(400))
        ex = targeted_excerpt(text, tier="historical")
        self.assertLessEqual(ex["estimated_tokens"], 3000)
        self.assertTrue(ex["truncated"])
        for s in ex["excerpt"].split(". "):
            self.assertIn(s.strip().rstrip("."), text)

    def test_joined_excerpt_never_exceeds_cap_by_rounding(self):
        # Phase 21: 4 rejected_oversize at 3001-3002 tokens vs the
        # 3000 cap -- per-sentence token estimates fit individually
        # but the joined excerpt rounded over. The cap is unchanged;
        # the excerpt must trim to fit it.
        for width in (37, 53, 71, 97, 131):
            text = " ".join(
                "Demand margin risk " + "x" * width
                + f" sentence {i} discusses supply and competition."
                for i in range(400))
            ex = targeted_excerpt(text, tier="historical")
            self.assertLessEqual(ex["estimated_tokens"], 3000, width)
            self.assertGreater(ex["sentences_kept"], 0)

    def test_short_section_kept_whole(self):
        ex = targeted_excerpt("Demand rose strongly during this quarter. Margins held broadly steady overall this period.")
        self.assertFalse(ex["truncated"])
        self.assertEqual(ex["sentences_kept"], 2)

class TestRun(unittest.TestCase):
    def _setup(self, tmp):
        p, rows = manifest(tmp)
        texts = Path(tmp) / "texts"; texts.mkdir()
        # Only 2 of 12 filings have local text (pilot-style naming).
        for r in rows[:2]:
            (texts / f"{r['ticker'].lower()}_{r['accession']}.htm").write_text(FILING_TEXT)
        return p, texts, Path(tmp) / "out"

    def test_end_to_end_validator_gated_and_fetch_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, texts, out = self._setup(tmp)
            report = run_pipeline(p, texts, out, sample_n=500)
            self.assertEqual(report["sample_filings"], 12)
            self.assertEqual(report["sample_shortfall"], 488)
            self.assertEqual(report["texts_on_disk"], 2)
            self.assertEqual(report["fetch_queue_filings"], 10)
            self.assertEqual(report["validator_pass_rate"], 1.0)
            self.assertEqual(report["citation_validity"], 1.0)
            self.assertTrue(report["gates"]["citation_validity_ge_98pct"])
            self.assertFalse(report["gates"]["texts_cover_full_sample"])
            self.assertGreater(report["signals_total"], 0)
            self.assertIsNotNone(report["extrapolated_cost_500_filings_usd"])
            queue = json.loads((out / "fetch_queue.json").read_text())
            self.assertEqual(len(queue), 10)
            self.assertTrue(all(q["url"] for q in queue))

    def test_resume_no_re_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, texts, out = self._setup(tmp)
            run_pipeline(p, texts, out)
            first = (out / "ledger.jsonl").read_text()
            run_pipeline(p, texts, out)
            self.assertEqual((out / "ledger.jsonl").read_text(), first)

    def test_missing_section_recorded_not_fabricated(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, rows = manifest(tmp, n_tickers=1, per=1)
            texts = Path(tmp) / "texts"; texts.mkdir()
            (texts / f"{rows[0]['accession']}.txt").write_text("No items here at all.")
            report = run_pipeline(p, texts, Path(tmp) / "out")
            # Phase 15: no heading-like line at all -> genuinely absent,
            # not an extractor failure (section_missing).
            self.assertEqual(report["status_counts"].get("section_absent"), 2)
            self.assertNotIn("section_missing", report["status_counts"])
            self.assertEqual(report["signals_total"], 0)

    def test_find_local_texts_and_queue_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, texts, _ = self._setup(tmp)
            local = find_local_texts(texts)
            self.assertEqual(len(local), 2)
            filings = assign_tiers(load_filings(p)[0])
            queue = fetch_queue(stratified_sample(filings, 500), local)
            self.assertEqual([q["priority"] for q in queue],
                             sorted(q["priority"] for q in queue))


class TestPhase15Insufficient(unittest.TestCase):
    def test_insufficient_reason_taxonomy(self):
        from baserate.extraction_pipeline import insufficient_reason
        self.assertEqual(insufficient_reason(
            "There have been no material changes to our risk factors."),
            "no_material_change")
        self.assertEqual(insufficient_reason(
            "Incorporated by reference from our Annual Report."),
            "incorporated_by_reference")
        self.assertEqual(insufficient_reason("Short text here."),
                         "short_section_no_keyword")
        self.assertEqual(insufficient_reason("word " * 300),
                         "no_keyword_match")

    def test_short_section_excerpt_whole_verbatim(self):
        text = ("There have been no material changes to the risk "
                "factors previously disclosed in our Form 10-K.")
        ex = targeted_excerpt(text)
        self.assertTrue(ex["whole_section"])
        self.assertEqual(ex["excerpt"], text)

    def test_absent_vs_missing_and_no_change_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, rows = manifest(tmp, n_tickers=1, per=1)
            texts = Path(tmp) / "texts"; texts.mkdir()
            (texts / f"{rows[0]['accession']}.txt").write_text(
                "ITEM 1A. RISK FACTORS\n\nThere have been no material "
                "changes to the risk factors disclosed in our Annual "
                "Report on Form 10-K for the prior year.\n\n"
                "ITEM 2. UNREGISTERED SALES\n\nNone.\n")
            report = run_pipeline(p, texts, Path(tmp) / "out")
            # Risk present but no keyword signal -> insufficient, usable
            # as no-change; MD&A genuinely absent -> section_absent.
            self.assertEqual(
                report["insufficient_reason_counts"].get("no_material_change"), 1)
            self.assertEqual(report["usable_as_no_change_rows"], 1)
            self.assertEqual(report["status_counts"].get("section_absent"), 1)
            self.assertNotIn("section_missing", report["status_counts"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
