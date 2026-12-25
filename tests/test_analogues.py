import unittest
from datetime import date, timedelta

from baserate.analogues import (AnalogueConfig, FilingEvent, distance,
                       effective_sample_size, find_analogues,
                       normalise_signals, percentile, synthetic_events,
                       weighted_percentile)

QUERY = {"ticker": "NVDA", "sector": "Semiconductors", "filing_type": "10-Q",
         "filed_at": "2026-11-19", "vol_percentile": 72, "vix": 22,
         "signals": ["supply_constraints:increased", "guidance:maintained"]}
BASE = {"1": {"median_abs_move": 0.00843}, "5": {"median_abs_move": 0.01686},
        "20": {"median_abs_move": 0.03372}}  # median|N(0,sigma)| = 0.6745*sigma


class TestHelpers(unittest.TestCase):
    def test_percentile_and_n_eff(self):
        self.assertEqual(percentile([0, 10], 50), 5)
        self.assertAlmostEqual(effective_sample_size([1, 1, 1, 1]), 4.0)
        self.assertLess(effective_sample_size([10, 1, 1]), 3)

    def test_signal_normalisation_forms(self):
        a = normalise_signals([{"category": "guidance", "direction": "raised"}])
        b = normalise_signals({"guidance": "raised"})
        self.assertEqual(a, b)


class TestVerdicts(unittest.TestCase):
    def test_wider_than_usual(self):
        r = find_analogues(QUERY, synthetic_events(scale=2.0), BASE)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["verdict"], "wider")
        self.assertGreater(r["horizons"]["20"]["width_ratio"], 1.15)
        self.assertGreater(r["horizons"]["20"]["width_ratio_ci"][0], 1.0)
        self.assertEqual(r["composition"], {"same_ticker": r["n"]})

    def test_narrower_than_usual(self):
        r = find_analogues(QUERY, synthetic_events(scale=0.4), BASE)
        self.assertEqual(r["verdict"], "narrower")
        self.assertLess(r["horizons"]["20"]["width_ratio_ci"][1], 1.0)

    def test_no_clear_change_when_like_usual(self):
        r = find_analogues(QUERY, synthetic_events(scale=1.0), BASE)
        self.assertEqual(r["verdict"], "no_clear_change")

    def test_insufficient_cases_few_events(self):
        r = find_analogues(QUERY, synthetic_events(n=4), BASE)
        self.assertEqual(r["status"], "insufficient_cases")
        self.assertEqual(r["verdict"], "insufficient_cases")

    def test_insufficient_when_no_similar_events(self):
        far = [dict(e, ticker="XOM", sector="Energy", filing_type="10-K",
                    vol_percentile=2, signals=["litigation:new"])
               for e in synthetic_events()]
        r = find_analogues(QUERY, far, BASE)
        self.assertEqual(r["status"], "insufficient_cases")

    def test_exploratory_band_no_verdict(self):
        # 12 similar events: enough to show, n_eff < 15 so no verdict.
        r = find_analogues(QUERY, synthetic_events(n=12, scale=2.0), BASE)
        self.assertEqual(r["status"], "exploratory")
        self.assertEqual(r["verdict"], "exploratory")


class TestPointInTimeAndRetrieval(unittest.TestCase):
    def test_future_and_unrealised_events_excluded(self):
        events = synthetic_events()
        future = dict(events[0], accession="future", filed_at="2027-01-01")
        recent = dict(events[0], accession="recent",
                      filed_at=(date(2026, 11, 19) - timedelta(days=5)).isoformat())
        r = find_analogues(QUERY, events + [future, recent], BASE)
        accs = {c["accession"] for c in r["cases"]}
        self.assertNotIn("future", accs)
        self.assertNotIn("recent", accs)  # 20d outcome not realised by as_of

    def test_duplicate_accession_deduped(self):
        events = synthetic_events()
        r = find_analogues(QUERY, events + [dict(events[0])], BASE)
        accs = [c["accession"] for c in r["cases"]]
        self.assertEqual(len(accs), len(set(accs)))

    def test_sector_peers_disclosed_in_composition(self):
        few_own = synthetic_events(n=6)
        peers = [dict(e, ticker=f"PEER{i % 6}", accession=f"peer-{i}")
                 for i, e in enumerate(synthetic_events(n=30, seed=11))]
        r = find_analogues(QUERY, few_own + peers, BASE)
        self.assertIn("sector_peers", r["composition"])
        self.assertGreater(r["distinct_tickers"], 1)

    def test_cases_carry_reasons_and_outcomes(self):
        r = find_analogues(QUERY, synthetic_events(), BASE)
        case = r["cases"][0]
        self.assertIn("same ticker", case["reasons"])
        self.assertTrue(any("shared signals" in x for x in case["reasons"]))
        self.assertIn("20", case["outcomes"])

    def test_unconditional_as_return_list(self):
        base_list = {"20": [0.05, -0.05] * 50, "5": [0.025, -0.025] * 50,
                     "1": [0.0125, -0.0125] * 50}
        r = find_analogues(QUERY, synthetic_events(scale=2.0), base_list)
        self.assertEqual(r["verdict"], "wider")

    def test_no_unconditional_no_width_claim(self):
        r = find_analogues(QUERY, synthetic_events(), unconditional=None)
        self.assertIsNone(r["horizons"]["20"]["width_ratio"])
        self.assertEqual(r["verdict"], "no_clear_change")

    def test_deterministic_bootstrap(self):
        a = find_analogues(QUERY, synthetic_events(), BASE)
        b = find_analogues(QUERY, synthetic_events(), BASE)
        self.assertEqual(a["horizons"]["20"]["width_ratio_ci"],
                         b["horizons"]["20"]["width_ratio_ci"])



class TestWeightedAndMissing(unittest.TestCase):
    def test_weighted_percentile_respects_weights(self):
        # Heavy weight on 0 pulls the median to 0; equal weights give 5.
        self.assertAlmostEqual(weighted_percentile([0, 10], [9, 1], 50), 1.0)
        self.assertAlmostEqual(weighted_percentile([0, 10], [1, 1], 50), 5)

    def test_missing_vol_is_not_a_match(self):
        cfg = AnalogueConfig()
        q = FilingEvent(ticker="NVDA", filed_at=date(2026, 11, 19),
                        filing_type="10-Q", sector="Semiconductors",
                        vol_percentile=72, signals=frozenset({"guidance:maintained"}))
        known = FilingEvent(ticker="NVDA", filed_at=date(2025, 1, 1),
                            filing_type="10-Q", sector="Semiconductors",
                            vol_percentile=72, signals=frozenset({"guidance:maintained"}))
        unknown = FilingEvent(ticker="NVDA", filed_at=date(2025, 1, 1),
                              filing_type="10-Q", sector="Semiconductors",
                              vol_percentile=None, signals=frozenset())
        self.assertLess(distance(q, known, cfg), distance(q, unknown, cfg))
        # Unknown similarity is neutral, not maximal distance.
        self.assertLess(distance(q, unknown, cfg), 0.65)

    def test_signal_matching_disclosed_when_not_extracted(self):
        events = [dict(e, signals=[]) for e in synthetic_events()]
        r = find_analogues(QUERY, events, BASE)
        self.assertEqual(r["signal_matching"]["mode"],
                         "query_only_historical_not_extracted")
        self.assertEqual(r["signal_matching"]["cases_sharing_signal"], 0)
        r2 = find_analogues(dict(QUERY, signals=[]), events, BASE)
        self.assertEqual(r2["signal_matching"]["mode"],
                         "none_no_signal_matching")

    def test_query_accession_excluded_and_future_duplicate_no_block(self):
        events = synthetic_events()
        # Same accession as a usable event but filed in the future: the
        # usable earlier disclosure must survive dedupe.
        future_dup = dict(events[0], filed_at="2027-06-01")
        r = find_analogues(QUERY, [future_dup] + events, BASE)
        self.assertIn(events[0]["accession"],
                      {c["accession"] for c in r["cases"]})
        # An event carrying the query's own accession is never an analogue.
        q = dict(QUERY, accession="query-acc")
        own = dict(events[0], accession="query-acc", filed_at="2020-01-01")
        r2 = find_analogues(q, events + [own], BASE)
        self.assertNotIn("query-acc", {c["accession"] for c in r2["cases"]})

    def test_unrealised_without_outcome_end_uses_buffer(self):
        # Filed 25 calendar days before as_of: 20 business days have passed
        # on paper, but holidays mean the window may not have closed.
        ev = FilingEvent(ticker="NVDA", filed_at=date(2026, 10, 25))
        self.assertFalse(ev.realised_by(date(2026, 11, 19), 20))
        ev2 = FilingEvent(ticker="NVDA", filed_at=date(2026, 10, 25),
                          outcome_end=date(2026, 11, 18))
        self.assertTrue(ev2.realised_by(date(2026, 11, 19), 20))

if __name__ == "__main__":
    unittest.main()
