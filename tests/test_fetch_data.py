#!/usr/bin/env python3
"""Offline tests: fixtures + fake opener/clock. No network ever."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from baserate import fetch_data as fd

FIX = Path(__file__).parent / "fixtures" / "data"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def fixture_opener(calls):
    def opener(url, headers):
        calls.append((url, headers))
        if "wikipedia" in url:
            return 200, {"ETag": '"wiki1"'}, (FIX / "constituents.html").read_bytes()
        if "stooq" in url:
            return 200, {}, (FIX / "prices_nvda_stooq.csv").read_bytes()
        if "company_tickers" in url:
            return 200, {}, (FIX / "sec_company_tickers.json").read_bytes()
        if "submissions" in url:
            return 200, {}, (FIX / "sec_submissions_nvda.json").read_bytes()
        return 404, {}, b"nope"
    return opener


class Parsers(unittest.TestCase):
    def test_constituents_html_dedupe_and_cik(self):
        rows = fd.parse_constituents_html(
            (FIX / "constituents.html").read_text(), NOW)
        self.assertEqual([r["ticker"] for r in rows], ["BRK.B", "NVDA"])
        nvda = rows[1]
        self.assertEqual((nvda["cik"], nvda["sector"]),
                         (1045810, "Information Technology"))
        self.assertEqual(nvda["snapshot_at"], "2026-12-25T12:00:00Z")

    def test_constituents_no_table_raises(self):
        with self.assertRaises(ValueError):
            fd.parse_constituents_html("<p>nothing</p>", NOW)

    def test_stooq_prices_point_in_time_and_cleaning(self):
        rows = fd.parse_stooq_prices(
            (FIX / "prices_nvda_stooq.csv").read_text(), "nvda")
        self.assertEqual([r["date"] for r in rows],
                         ["2026-12-22", "2026-12-23"])  # dup/zero/bad dropped
        self.assertEqual(rows[0]["available_at"], "2026-12-22T23:59:59Z")
        self.assertEqual(rows[0]["source"], "stooq")

    def test_stooq_no_data(self):
        self.assertEqual(fd.parse_stooq_prices("No data", "ZZZZ"), [])

    def test_sec_tickers_skips_broken(self):
        m = fd.parse_sec_tickers(json.loads(
            (FIX / "sec_company_tickers.json").read_text()))
        self.assertEqual(m["NVDA"]["cik"], 1045810)
        self.assertNotIn("JUNK!", m)

    def test_sec_submissions_point_in_time(self):
        rows = fd.parse_sec_submissions(json.loads(
            (FIX / "sec_submissions_nvda.json").read_text()), "NVDA")
        # 8-K filtered, duplicate accession deduped
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["available_at"], "2026-11-20T21:05:00Z")
        self.assertNotEqual(rows[0]["available_at"][:10],
                            rows[0]["report_date"])  # never period end
        # missing acceptance -> conservative end of filing day
        self.assertEqual(rows[1]["available_at"], "2026-08-28T23:59:59Z")
        self.assertIn("/1045810/000104581026000001/", rows[0]["url"])

    def test_sec_submissions_since_and_mismatch(self):
        payload = json.loads((FIX / "sec_submissions_nvda.json").read_text())
        self.assertEqual(len(fd.parse_sec_submissions(
            payload, "NVDA", since="2026-11-01")), 1)
        payload["filings"]["recent"]["form"] = ["10-Q"]
        with self.assertRaises(ValueError):
            fd.parse_sec_submissions(payload, "NVDA")

    def test_ticker_validation_and_stooq_symbol(self):
        self.assertEqual(fd.stooq_symbol("BRK.B"), "brk-b")
        with self.assertRaises(ValueError):
            fd.normalise_ticker("../etc/passwd")


def _block(rows):
    """rows: (accession, filingDate, form) -> columnar submissions block."""
    return {
        "accessionNumber": [r[0] for r in rows],
        "filingDate": [r[1] for r in rows],
        "reportDate": [r[1] for r in rows],
        "acceptanceDateTime": [f"{r[1]}T21:00:00.000Z" for r in rows],
        "form": [r[2] for r in rows],
        "primaryDocument": ["doc.htm"] * len(rows),
        "primaryDocDescription": [r[2] for r in rows]}


def _jpm_like_payload():
    """Prolific filer: recent covers ~1y; older history in paginated files."""
    return {"cik": 19617, "filings": {
        "recent": _block([("0001628280-26-000001", "2026-11-03", "10-Q")]),
        "files": [
            {"name": "CIK0000019617-submissions-001.json",
             "filingCount": 2040, "filingFrom": "2025-11-24",
             "filingTo": "2025-12-22"},
            {"name": "CIK0000019617-submissions-002.json",
             "filingCount": 2000, "filingFrom": "2020-01-09",
             "filingTo": "2025-11-21"},
            {"name": "CIK0000019617-submissions-003.json",
             "filingCount": 2000, "filingFrom": "2010-01-01",
             "filingTo": "2015-12-31"}]}}


class Pagination(unittest.TestCase):
    def test_pages_selected_by_since(self):
        pages, info = fd.sec_submission_pages(
            _jpm_like_payload(), since="2021-01-01")
        self.assertEqual([p["name"][-8:-5] for p in pages], ["001", "002"])
        self.assertEqual(info["pages_skipped_before_since"], 1)
        self.assertFalse(info["truncated"])

    def test_page_cap_flags_truncation(self):
        pages, info = fd.sec_submission_pages(_jpm_like_payload(),
                                              max_pages=1)
        self.assertEqual(len(pages), 1)
        self.assertTrue(info["truncated"])
        pages, info = fd.sec_submission_pages(_jpm_like_payload(),
                                              max_pages=0)
        self.assertEqual(pages, [])
        self.assertTrue(info["truncated"])

    def test_bad_page_name_rejected(self):
        payload = _jpm_like_payload()
        payload["filings"]["files"][0]["name"] = "../evil.json"
        with self.assertRaises(ValueError):
            fd.sec_submission_pages(payload)
        payload = _jpm_like_payload()  # another CIK's page
        payload["filings"]["files"][0]["name"] = \
            "CIK0001045810-submissions-001.json"
        with self.assertRaises(ValueError):
            fd.sec_submission_pages(payload)

    def test_merge_pages_dedupe_and_point_in_time(self):
        page = _block([
            ("0001628280-25-000002", "2025-08-01", "10-Q"),
            ("0001628280-26-000001", "2026-11-03", "10-Q"),  # dup of recent
            ("0001628280-25-000003", "2025-08-02", "424B2")])  # filtered
        rows = fd.parse_sec_submissions(_jpm_like_payload(), "JPM",
                                        extra_pages=[page])
        self.assertEqual([r["accession"] for r in rows],
                         ["0001628280-26-000001", "0001628280-25-000002"])
        self.assertEqual(rows[1]["available_at"], "2025-08-01T21:00:00Z")
        self.assertEqual(rows[1]["cik"], 19617)

    def test_fetch_sec_filings_paginates_via_client(self):
        calls = []
        page_bodies = {
            "001": _block([("0001628280-25-000002", "2025-12-01", "10-Q")]),
            "002": _block([("0001628280-24-000003", "2024-08-01", "10-Q")]),
            "003": _block([("0001628280-15-000004", "2015-08-01", "10-Q")])}

        def opener(url, headers):
            calls.append(url)
            if url.endswith("CIK0000019617.json"):
                return 200, {}, json.dumps(_jpm_like_payload()).encode()
            for suffix, body in page_bodies.items():
                if f"-submissions-{suffix}.json" in url:
                    return 200, {}, json.dumps(body).encode()
            return 404, {}, b"nope"

        with tempfile.TemporaryDirectory() as tmp:
            client = Client.make_client(self, tmp, opener)
            rows, info = fd.fetch_sec_filings(
                client, "JPM", 19617, since="2016-01-01")
        # 003 is entirely before `since`: never fetched.
        self.assertEqual(len(calls), 3)
        self.assertFalse(any("-003" in u for u in calls))
        self.assertEqual([r["filing_date"] for r in rows],
                         ["2026-11-03", "2025-12-01", "2024-08-01"])
        self.assertEqual(info["pages_selected"], 2)
        self.assertFalse(info["truncated"])


class Client(unittest.TestCase):
    def make_client(self, tmp, opener, **kw):
        return fd.HttpClient(Path(tmp), "BaseRate test@example.com",
                             limiter=fd.RateLimiter(
                                 {"stooq.com": 0, "en.wikipedia.org": 0,
                                  "www.sec.gov": 0, "data.sec.gov": 0}),
                             opener=opener, sleep=lambda s: None,
                             now=lambda: NOW, **kw)

    def test_cache_hit_avoids_second_fetch(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make_client(tmp, fixture_opener(calls))
            a = c.get(fd.WIKIPEDIA_SP500)
            b = c.get(fd.WIKIPEDIA_SP500)
            self.assertEqual(len(calls), 1)
            self.assertFalse(a.from_cache)
            self.assertTrue(b.from_cache)
            self.assertEqual(a.sha256, b.sha256)

    def test_offline_cache_miss_raises_no_fetch(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make_client(tmp, fixture_opener(calls), offline=True)
            with self.assertRaises(fd.CacheMiss):
                c.get(fd.WIKIPEDIA_SP500)
            self.assertEqual(calls, [])

    def test_allowlist_blocks_other_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make_client(tmp, fixture_opener([]))
            with self.assertRaises(ValueError):
                c.get("https://evil.example.com/data")

    def test_retry_on_429_respects_retry_after(self):
        calls, sleeps = [], []

        def flaky(url, headers):
            calls.append(url)
            if len(calls) == 1:
                return 429, {"Retry-After": "7"}, b"slow down"
            return 200, {}, b"ok"

        with tempfile.TemporaryDirectory() as tmp:
            c = fd.HttpClient(Path(tmp), "ua", opener=flaky,
                              limiter=fd.RateLimiter({"stooq.com": 0}),
                              sleep=sleeps.append, now=lambda: NOW)
            res = c.get("https://stooq.com/q/d/l/?s=nvda.us&i=d")
            self.assertEqual(res.body, b"ok")
            self.assertEqual(sleeps, [7.0])

    def test_conditional_get_304_uses_cache(self):
        calls = []

        def opener(url, headers):
            calls.append(headers)
            if "If-None-Match" in headers:
                return 304, {}, b""
            return 200, {"ETag": '"v1"'}, b"body"

        with tempfile.TemporaryDirectory() as tmp:
            c = self.make_client(tmp, opener)
            c.get(fd.WIKIPEDIA_SP500)
            res = c.get(fd.WIKIPEDIA_SP500, ttl_seconds=0, force=True)
            self.assertTrue(res.from_cache)
            self.assertEqual(res.body, b"body")
            self.assertEqual(calls[1]["If-None-Match"], '"v1"')

    def test_rate_limiter_waits(self):
        t = [100.0]
        slept = []
        rl = fd.RateLimiter({"data.sec.gov": 0.2}, clock=lambda: t[0],
                            sleep=lambda s: (slept.append(s),
                                             t.__setitem__(0, t[0] + s)))
        rl.wait("data.sec.gov")
        t[0] += 0.05
        rl.wait("data.sec.gov")
        self.assertAlmostEqual(slept[0], 0.15, places=6)


class Pipeline(unittest.TestCase):
    def test_end_to_end_offline_fixtures(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            client = Client.make_client(self, tmp, fixture_opener(calls))
            out = Path(tmp) / "data"
            manifest = fd.run(client, out, ["NVDA"])
            self.assertEqual(manifest["outputs"],
                             {"constituents.csv": 2, "prices.csv": 2,
                              "filings.jsonl": 2})
            prices = (out / "prices.csv").read_text()
            self.assertIn("date,ticker,adj_close,available_at,source",
                          prices)
            filings = [json.loads(x) for x in
                       (out / "filings.jsonl").read_text().splitlines()]
            self.assertTrue(all(f["available_at"] for f in filings))
            saved = json.loads((out / "manifest.json").read_text())
            self.assertTrue(any("survivorship" in w
                                for w in saved["warnings"]))
            self.assertEqual(len(saved["fetches"]), 4)
            self.assertTrue(all(f["sha256"] for f in saved["fetches"]))

    def test_dry_run_plan_no_network(self):
        plan = fd.build_plan(["NVDA", "BRK.B"])
        kinds = [s["kind"] for s in plan.steps]
        self.assertEqual(kinds, ["constituents", "prices", "prices",
                                 "sec_tickers", "sec_submissions",
                                 "sec_submissions"])
        self.assertIn("brk-b.us", plan.steps[2]["url"])
        self.assertEqual(fd.main(["--dry-run", "--tickers", "NVDA"]), 0)

    def test_sec_requires_contact_user_agent(self):
        import os
        old = os.environ.pop("BASERATE_USER_AGENT", None)
        try:
            self.assertEqual(fd.main(["--tickers", "NVDA"]), 2)
        finally:
            if old:
                os.environ["BASERATE_USER_AGENT"] = old


if __name__ == "__main__":
    unittest.main()
