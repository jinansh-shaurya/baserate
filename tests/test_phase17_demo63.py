"""Phase 17/21/24 QA: 503-ticker demo, filing/8-K tiers honest."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_demo_63 import quantile, widen  # noqa: E402

DATA = json.loads((ROOT / "frontend/data.json").read_text())
APP = (ROOT / "frontend/app.js").read_text()
INDEX = (ROOT / "frontend/index.html").read_text()
CURATED = {"NVDA", "AAPL", "JPM"}


class TestDemo63(unittest.TestCase):
    def test_503_tickers(self):
        self.assertEqual(len(DATA["tickers"]), 503)
        self.assertEqual(DATA["tickerCount"], 503)
        rich = [t for t in DATA["tickers"].values() if t.get("latest8k")]
        self.assertEqual(len(rich), DATA.get("richTickerCount", len(rich)))
        self.assertGreaterEqual(len(rich), 63)
        self.assertIn("BF.B", DATA["tickers"])
        self.assertNotIn("sample", DATA)

    def test_calibrated_ranges_all(self):
        for sym, t in DATA["tickers"].items():
            self.assertEqual([r["days"] for r in t["ranges"]],
                             [1, 5, 20], sym)
            for r in t["ranges"]:
                c = r["calibrated"]
                self.assertEqual(c["method"],
                                 "alldays_rolling5y_conformal", sym)
                self.assertGreater(c["nWindows"], 0, sym)  # short-history tickers thinner
                lo80, hi80 = c["range80"]
                lo50, hi50 = c["middleHalf"]
                self.assertLessEqual(lo80, lo50, sym)
                self.assertLessEqual(lo50, hi50, sym)
                self.assertLessEqual(hi50, hi80, sym)
                self.assertGreater(c["typical"], 0, sym)
                # NB calibrated is rolling-5y based; raw p25/p75 are
                # full-history, so widths are not directly comparable.

    def test_latest_filing_signals_mock_labelled(self):
        for sym, t in DATA["tickers"].items():
            if t["extractionMethod"] == "none_yet":  # metadata-only
                self.assertEqual(t["signals"], [], sym)
                self.assertFalse(t.get("latest8k"), sym)
                self.assertIn("no signals extracted yet",
                              t["filing"]["extractionNote"], sym)
                continue
            f = t["filing"]
            self.assertLessEqual(f["filed"], DATA["asOf"], sym)
            self.assertIn(f["accession"].replace("-", ""),
                          f["edgarUrl"].replace("-", ""), sym)
            expected = ("mock_keyword_pilot" if sym in CURATED
                        else "mock_keyword_pipeline")
            self.assertEqual(t["extractionMethod"], expected, sym)
            self.assertIn("mock", f["extractionNote"].lower(), sym)
            self.assertIn("not Nebius", f["extractionNote"], sym)
            # Original 63 have 3-4; phase-24 tickers may honestly
            # have fewer (insufficient sections), never padded.
            self.assertLessEqual(len(t["signals"]), 4, sym)
            for s in t["signals"]:
                self.assertEqual(s["accession"], f["accession"], sym)
                self.assertTrue(s["quote"].strip(), sym)
                self.assertLessEqual(len(s["quote"].split()), 60, sym)
                self.assertIn("mock", s["summary"].lower()
                              if sym not in CURATED else "mock", sym)

    def test_width_honesty(self):
        # Analogues computed subset: widthTested iff ok; rest honest.
        for sym, t in DATA["tickers"].items():
            meta = t["analogueMeta"]
            if meta["status"] == "not_computed_yet":
                self.assertFalse(t["widthTested"], sym)
                self.assertEqual(t["analogues"], [], sym)
                continue
            self.assertEqual(meta["method"],
                             "filing_event_form_vol_phase18", sym)
            self.assertEqual(t["widthTested"], meta["status"] == "ok", sym)
            self.assertIn("not by filing content",
                          t["analogueSummary"], sym)
            if meta["verdict"] not in ("wider", "narrower"):
                self.assertEqual(meta["appliedScale"], 1.0, sym)
        self.assertFalse(DATA["tickers"]["XOM"]["widthTested"])
        self.assertFalse(DATA["tickers"]["TKO"]["widthTested"])

    def test_frontend_search_all_503(self):
        # datalist populated from data (all tickers), name search,
        # mock pipeline badge, honest index copy
        self.assertIn("Object.values(data.tickers)", APP)
        self.assertIn("x.name.toUpperCase().includes(key)", APP)
        self.assertIn("mock keyword pipeline (not Nebius)", APP)
        self.assertIn("503 tickers", INDEX)
        self.assertIn("not Nebius", INDEX)

    def test_quantile_and_widen(self):
        self.assertEqual(quantile([1.0, 2.0, 3.0], 0.5), 2.0)
        qs = {0.10: -0.10, 0.25: -0.05, 0.50: 0.01,
              0.75: 0.06, 0.90: 0.12}
        out = widen(qs, adj50=0.2, adj80=0.5)
        self.assertEqual(out[0.50], 0.01)  # median unchanged
        self.assertLess(out[0.25], qs[0.25])
        self.assertGreater(out[0.90], qs[0.90])


if __name__ == "__main__":
    unittest.main()
