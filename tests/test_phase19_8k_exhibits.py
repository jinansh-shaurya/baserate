import copy
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if not (HERE / "phase19_8k_exhibits.py").exists():
    sys.path.insert(0, str(HERE.parent / "scripts"))
import phase19_8k_exhibits as p19  # noqa: E402

INDEX = """<table>
<tr><td>1</td><td>8-K</td><td><a href="/ix?doc=/Archives/edgar/data/123/x/a.htm">a.htm</a></td><td>8-K</td><td>100</td></tr>
<tr><td>2</td><td>EX-99.1</td><td><a href="/Archives/edgar/data/123/x/er.htm">er.htm</a></td><td>EX-99</td><td>2000</td></tr>
<tr><td>3</td><td>EX-99.2</td><td><a href="/Archives/edgar/data/123/x/sup.htm">sup.htm</a></td><td>EX-99</td><td>3000</td></tr>
<tr><td>4</td><td></td><td><a href="/Archives/edgar/data/123/x/logo.jpg">logo.jpg</a></td><td>GRAPHIC</td><td>50</td></tr>
<tr><td>5</td><td>XBRL SCHEMA</td><td><a href="/Archives/edgar/data/123/x/a.xsd">a.xsd</a></td><td>EX-101.SCH</td><td>50</td></tr>
</table>"""

ROW = {"ticker": "TEST", "cik": 123,
       "accession": "0000000123-26-000001",
       "filing_date": "2026-12-19", "available_at": "2026-12-19T10:00:00Z",
       "items": ["2.02", "9.01"],
       "index_url": "https://www.sec.gov/Archives/edgar/data/123/x/i.html"}
EX = {"exhibit": "EX-99.1", "filename": "er.htm",
      "path": "/Archives/edgar/data/123/x/er.htm"}
TEXT = """<html><body>
<p>The company reaffirmed its guidance for the coming year and expects
demand to remain resilient across its major end markets.</p>
<p>Forward-looking statements involve uncertainty and risk and demand
may vary materially from current expectations over time.</p>
<p>Please join the conference call and webcast to discuss guidance
and demand trends with management this afternoon.</p>
<p>Page 3 - Selected Capital and Liquidity Information is a non-GAAP
financial measure presented for convenience only here.</p>
</body></html>"""


class TestPhase19(unittest.TestCase):
    def test_parse_index_only_ex99_documents(self):
        rows = p19.parse_filing_index(INDEX)
        self.assertEqual([r["exhibit"] for r in rows],
                         ["EX-99.1", "EX-99.2"])
        self.assertEqual(rows[0]["filename"], "er.htm")
        self.assertEqual(rows[0]["size"], 2000)

    def test_select_furnished_items(self):
        self.assertEqual(p19.select_furnished(ROW), ["2.02"])
        self.assertEqual(p19.select_furnished(
            {"items": ["5.02", "7.01", "2.02"]}), ["2.02", "7.01"])
        self.assertEqual(p19.select_furnished({"items": ["5.02"]}), [])

    def test_extraction_verbatim_and_boilerplate_filtered(self):
        r = p19.extract_exhibit(ROW, EX, TEXT)
        self.assertEqual(r["status"], "ok")
        self.assertTrue(r["validator"]["valid"], r["validator"])
        sigs = r["extraction"]["signals"]
        self.assertEqual([s["category"] for s in sigs], ["guidance"])
        self.assertEqual(sigs[0]["section"],
                         "8-K Item 2.02 Exhibit 99.1")
        self.assertEqual(r["citations_verbatim"], 1)
        self.assertEqual(r["extraction"]["extraction_method"],
                         "mock_keyword_8k_exhibit")

    def test_insufficient_when_no_keyword(self):
        r = p19.extract_exhibit(
            ROW, EX, "<p>The board appointed a new director effective "
                     "immediately following the annual meeting today.</p>")
        self.assertEqual(r["status"], "insufficient_evidence")
        self.assertTrue(r["validator"]["valid"])

    def test_update_demo_merges_tier_never_overwrites_periodic(self):
        tier = {"tier": "current_8k", "status": "insufficient_evidence",
                "widthTested": False,
                "filing": {"type": "8-K", "items": ["2.02", "9.01"],
                           "accession": ROW["accession"],
                           "extractionNote": "old"},
                "signals": [{"summary": "p", "quote": "q",
                             "extractionMethod": "mock_keyword_8k",
                             "citationNote": "exhibits not fetched"}]}
        data = {"asOf": "2026-12-24", "tickers": {"TEST": {
            "filing": {"type": "10-Q", "accession": "P1"},
            "signals": [{"quote": "periodic"}], "filingVerdict": "V",
            "evidenceTiers": [{"tier": "periodic_10k_q"},
                              copy.deepcopy(tier)],
            "latest8k": tier}}}
        info = {"TEST": {"status": "ok",
                         "exhibits": [{"exhibit": "EX-99.1"}],
                         "demo_signals": [{
                             "summary": "e", "quote": "eq",
                             "extractionMethod":
                                 "mock_keyword_8k_exhibit",
                             "sourceDocument": "EX-99.1"}]}}
        before = copy.deepcopy(data["tickers"]["TEST"])
        out = p19.update_demo(data, info)
        t = out["tickers"]["TEST"]
        self.assertEqual(t["filing"], before["filing"])
        self.assertEqual(t["signals"], before["signals"])
        self.assertEqual(t["filingVerdict"], "V")
        self.assertEqual([s["extractionMethod"]
                          for s in t["latest8k"]["signals"]],
                         ["mock_keyword_8k_exhibit", "mock_keyword_8k"])
        self.assertEqual(t["latest8k"]["status"], "ok")
        self.assertEqual(t["evidenceTiers"][1], t["latest8k"])
        self.assertNotIn("exhibits not fetched",
                         json.dumps(t["latest8k"]))
        # idempotent: second run replaces, not duplicates
        out2 = p19.update_demo(copy.deepcopy(out), info)
        self.assertEqual(len(out2["tickers"]["TEST"]
                             ["latest8k"]["signals"]), 2)

    def test_live_demo_data_exhibit_tier(self):
        for rel in ("baserate-repo/frontend/data.json",
                    "baserate-end-product/frontend/data.json"):
            p = HERE.parent / rel
            if not p.exists():
                # repo layout: tests/ -> frontend/data.json
                p = HERE.parent / "frontend/data.json"
            if not p.exists():
                continue
            d = json.loads(p.read_text())
            self.assertEqual(len(d["tickers"]), 503)
            from collections import Counter
            self.assertEqual(Counter(t["latest8k"]["exhibitStatus"]
                                     for t in d["tickers"].values() if "latest8k" in t),
                             {"not_applicable": 30, "ok": 28,
                              "insufficient_evidence": 5})
            self.assertEqual(Counter(t["latest8k"]["status"]
                                     for t in d["tickers"].values() if "latest8k" in t),
                             {"ok": 41, "insufficient_evidence": 22})
            sigs = [s for t in d["tickers"].values() if "latest8k" in t
                    for s in t["latest8k"]["signals"]]
            self.assertEqual(Counter(s["extractionMethod"] for s in sigs),
                             {"mock_keyword_8k_exhibit": 109,
                              "mock_keyword_8k": 27})
            for sym, t in d["tickers"].items():
                if "latest8k" not in t: continue
                k = t["latest8k"]
                self.assertFalse(k["widthTested"], sym)
                self.assertEqual(t["evidenceTiers"][1], k, sym)
                for s in k["signals"]:
                    self.assertEqual(s["accession"],
                                     k["filing"]["accession"], sym)
                    self.assertTrue(s["quote"], sym)
                    if s["extractionMethod"] == "mock_keyword_8k_exhibit":
                        self.assertTrue(s["sourceDocument"]
                                        .startswith("EX-99"), sym)
                        self.assertIn("/Archives/edgar/data/",
                                      s["documentUrl"], sym)
                        self.assertIn("Exhibit 99", s["section"], sym)


if __name__ == "__main__":
    unittest.main()
