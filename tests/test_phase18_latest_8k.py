import copy
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# repo layout: tests/ -> scripts/phase18_latest_8k.py
if not (HERE / "phase18_latest_8k.py").exists():
    sys.path.insert(0, str(HERE.parent / "scripts"))
import phase18_latest_8k as p18  # noqa: E402

PAYLOAD = {"cik": 123, "filings": {"recent": {
    "accessionNumber": ["0000000123-26-000003", "0000000123-26-000002",
                        "0000000123-26-000001", "0000000123-25-000009"],
    "filingDate": ["2026-12-26", "2026-12-20", "2026-12-19", "2025-01-01"],
    "reportDate": ["2026-12-26", "2026-12-18", "2026-12-18", "2025-01-01"],
    "acceptanceDateTime": ["2026-12-26T10:00:00.000Z",
                           "2026-12-20T10:00:00.000Z",
                           "2026-12-19T10:00:00.000Z",
                           "2025-01-01T10:00:00.000Z"],
    "form": ["8-K", "8-K/A", "8-K", "8-K"],
    "primaryDocument": ["a.htm", "b.htm", "c.htm", "d.htm"],
    "primaryDocDescription": ["8-K", "8-K/A", "8-K", "8-K"],
    "items": ["8.01", "8.01", "2.02,9.01", "5.02"],
}}}

ROW = {"ticker": "TEST", "cik": 123, "accession": "0000000123-26-000001",
       "filing_date": "2026-12-19", "available_at": "2026-12-19T10:00:00Z",
       "report_date": "2026-12-18", "items": ["2.02", "9.01"],
       "url": "https://www.sec.gov/Archives/edgar/data/123/x/c.htm",
       "index_url": "https://www.sec.gov/Archives/edgar/data/123/x/i.html"}

TEXT = """<html><body>
<p>Item 2.02 Results of Operations and Financial Condition.</p>
<p>The company reaffirmed its guidance for the coming year in the release.</p>
<p>Forward-looking statements involve uncertainty and risk and demand may vary.</p>
<p>Item 9.01 Financial Statements and Exhibits.</p>
<p>Exhibit 99.1 press release about liquidity and debt covenant matters here.</p>
</body></html>"""


class TestPhase18(unittest.TestCase):
    def test_latest_pit_excludes_future_and_amendment(self):
        row = p18.parse_latest_8k(PAYLOAD, "TEST", "2026-12-24")
        self.assertEqual(row["accession"], "0000000123-26-000001")
        self.assertEqual(row["items"], ["2.02", "9.01"])
        self.assertEqual(row["amendments_on_or_before_asof"], 1)
        self.assertIn("/123/000000012326000001/c.htm", row["url"])

    def test_extraction_verbatim_boilerplate_and_item901_filtered(self):
        r = p18.extract_8k(ROW, TEXT)
        self.assertEqual(r["status"], "ok")
        self.assertTrue(r["validator"]["valid"], r["validator"])
        sigs = r["extraction"]["signals"]
        self.assertEqual([s["category"] for s in sigs], ["guidance"])
        self.assertEqual(sigs[0]["section"], "8-K Item 2.02")
        self.assertIn("reaffirmed its guidance", sigs[0]["evidence_quote"])
        self.assertEqual(r["extraction"]["extraction_method"],
                         "mock_keyword_8k")

    def test_insufficient_when_no_keyword(self):
        r = p18.extract_8k(ROW, "<p>Item 5.02 Departure of Directors.</p>"
                                "<p>A director resigned from the board "
                                "effective immediately today.</p>")
        self.assertEqual(r["status"], "insufficient_evidence")
        self.assertTrue(r["validator"]["valid"])

    def test_demo_tier_distinct_and_never_overwrites_periodic(self):
        ledger = {"status": "ok",
                  "extraction": p18.extract_8k(ROW, TEXT)["extraction"]}
        tier = p18.demo_tier(ROW, ledger)
        data = {"asOf": "2026-12-24", "tickers": {"TEST": {
            "filing": {"type": "10-Q", "accession": "P1",
                       "filed": "2026-11-01"},
            "signals": [{"quote": "q"}], "filingVerdict": "V",
            "extractionMethod": "mock_keyword_pipeline",
            "widthTested": False}}}
        before = copy.deepcopy(data["tickers"]["TEST"])
        out = p18.update_demo(data, {"TEST": tier})
        t = out["tickers"]["TEST"]
        self.assertEqual(t["filing"], before["filing"])
        self.assertEqual(t["signals"], before["signals"])
        self.assertEqual(t["filingVerdict"], "V")
        self.assertEqual([x["tier"] for x in t["evidenceTiers"]],
                         ["periodic_10k_q", "current_8k"])
        self.assertFalse(t["latest8k"]["widthTested"])
        self.assertIn("separate", t["latest8k"]["label"])

    def test_fetcher_rejects_non_sec_host_and_fast_rate(self):
        with self.assertRaises(ValueError):
            p18.PoliteFetcher(min_interval=0.1)
        with self.assertRaises(ValueError):
            p18.PoliteFetcher().get("https://example.com/x")

    def test_live_demo_data_tiers(self):
        for rel in ("baserate-repo/frontend/data.json",
                    "baserate-end-product/frontend/data.json"):
            p = HERE.parent / rel
            if not p.exists():
                continue
            d = json.loads(p.read_text())
            self.assertEqual(len(d["tickers"]), 503)
            for sym, t in d["tickers"].items():
                if "latest8k" not in t: continue
                self.assertEqual([x["tier"] for x in t["evidenceTiers"]],
                                 ["periodic_10k_q", "current_8k"], sym)
                k = t["latest8k"]
                self.assertEqual(k["filing"]["type"], "8-K", sym)
                self.assertLessEqual(k["filing"]["filed"], d["asOf"], sym)
                self.assertFalse(k["widthTested"], sym)
                self.assertNotEqual(k["filing"]["accession"],
                                    t["filing"]["accession"], sym)
                for s in k["signals"]:
                    self.assertEqual(s["accession"],
                                     k["filing"]["accession"], sym)
                    self.assertIn(s["extractionMethod"],
                                  ("mock_keyword_8k",
                                   "mock_keyword_8k_exhibit"), sym)


if __name__ == "__main__":
    unittest.main()
