#!/usr/bin/env python3
"""BaseRate real-data pipeline — free public sources only, stdlib only.

Sources (no keys, no paid APIs, no secrets):
  * S&P 500 constituents : Wikipedia "List of S&P 500 companies" (HTML table)
  * Daily prices         : Stooq daily CSV  https://stooq.com/q/d/l/?s=nvda.us&i=d
  * SEC filings metadata : SEC EDGAR company_tickers.json + data.sec.gov submissions

Design rules:
  * Cache-first: every HTTP response is cached on disk (body + JSON sidecar
    with url/fetched_at/etag/sha256). Fresh cache => zero network.
  * Rate limits per host (SEC fair-access is 10 req/s; we default to 5/s,
    Stooq/Wikipedia to 1/s). 429/5xx retried with backoff + Retry-After.
  * Point-in-time metadata on every row:
      - prices   : available_at = end of trading day UTC (close known after)
      - filings  : available_at = EDGAR acceptanceDateTime (never period end;
                   missing acceptance => conservative end of filing day UTC)
      - constituents: snapshot_at = fetch time. WARNING: this is the CURRENT
        index membership; using it for historical backtests has survivorship
        bias. Record snapshot_at and say so wherever it is used.
  * --dry-run prints the fetch plan and performs NO network and NO writes
    except (optionally) the manifest it is asked for on stdout.
  * --offline serves only from cache; a cache miss is an error, never a fetch.
  * SEC requires a descriptive User-Agent with contact info. Set
    BASERATE_USER_AGENT="BaseRate research you@example.com" before live SEC
    fetches. That is contact info, not a secret; nothing is stored in code.

Outputs (compatible with baserate.base_rates and baserate.sec_ingest):
  constituents.csv : ticker,name,sector,sub_industry,cik,snapshot_at,source_url
  prices.csv       : date,ticker,adj_close,available_at,source
  filings.jsonl    : one JSON object per filing (accession, form, filed_at,
                     available_at, report_date, primary_document, url, ...)
  manifest.json    : provenance for every fetch (url, fetched_at, sha256,
                     from_cache, rows) + warnings.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, Optional

# ---------------------------------------------------------------- sources
WIKIPEDIA_SP500 = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
STOOQ_CSV = "https://stooq.com/q/d/l/?s={symbol}.us&i=d"
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
# Older history lives in paginated files listed under filings.files in the
# main submissions payload, e.g. CIK0000019617-submissions-001.json. This
# matters for prolific filers: JPM's `recent` block alone covers only about
# a year (tens of thousands of 424B2s), so without pagination it yields just
# a handful of 10-K/10-Q rows -- too few for filing analogues.
SEC_SUBMISSIONS_PAGE = "https://data.sec.gov/submissions/{name}"
SEC_PAGE_RE = re.compile(r"^CIK(\d{10})-submissions-\d{3}\.json$")
SEC_ARCHIVES = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc_nodash}/{doc}"

ALLOWED_HOSTS = {"en.wikipedia.org", "stooq.com", "www.sec.gov", "data.sec.gov"}
# Minimum seconds between requests, per host. SEC fair access: <=10 req/s.
HOST_MIN_INTERVAL = {
    "www.sec.gov": 0.2, "data.sec.gov": 0.2,
    "stooq.com": 1.0, "en.wikipedia.org": 1.0,
}
DEFAULT_TTL_SECONDS = 24 * 3600          # constituents / tickers / submissions
PRICE_TTL_SECONDS = 6 * 3600             # prices refresh a few times a day max
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
DEFAULT_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")
# Cap on paginated submissions files fetched per ticker. JPM needs ~60 pages
# to reach 2016 (73 for its full history); the cap stops a pathological filer
# from turning one ticker into unbounded requests. Use --since to fetch only
# pages that can contain filings in range, and --max-submission-pages to
# lower/raise the cap (0 = `recent` block only, the old behaviour).
DEFAULT_MAX_SUBMISSION_PAGES = 100


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    s = s.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def normalise_ticker(t: str) -> str:
    t = t.strip().upper()
    if not TICKER_RE.match(t):
        raise ValueError(f"invalid ticker: {t!r}")
    return t


def stooq_symbol(ticker: str) -> str:
    # Stooq uses '-' for class shares, e.g. BRK.B -> brk-b.us
    return ticker.lower().replace(".", "-")


# ------------------------------------------------------------ rate limiting
class RateLimiter:
    """Minimum-interval limiter per host; clock/sleep injectable for tests."""

    def __init__(self, min_interval: dict | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.min_interval = dict(HOST_MIN_INTERVAL if min_interval is None
                                 else min_interval)
        self.clock, self.sleep = clock, sleep
        self._last: dict[str, float] = {}
        self.waits: list[float] = []

    def wait(self, host: str) -> float:
        interval = self.min_interval.get(host, 1.0)
        now = self.clock()
        last = self._last.get(host)
        delay = 0.0 if last is None else max(0.0, interval - (now - last))
        if delay > 0:
            self.sleep(delay)
            self.waits.append(delay)
            now = self.clock()
        self._last[host] = now
        return delay


# ------------------------------------------------------------------- cache
@dataclass
class FetchResult:
    url: str
    body: bytes
    fetched_at: datetime
    from_cache: bool
    status: int = 200
    etag: Optional[str] = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class CacheMiss(RuntimeError):
    pass


class HttpClient:
    """Cache-first HTTP GET with rate limiting, retries, conditional GET.

    `opener(url, headers) -> (status, headers_dict, body)` is injectable so
    tests run fully offline. Default opener uses urllib.
    """

    def __init__(self, cache_dir: Path, user_agent: str,
                 limiter: RateLimiter | None = None,
                 opener: Callable | None = None,
                 offline: bool = False, max_retries: int = 3,
                 sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], datetime] = utcnow):
        self.cache_dir = Path(cache_dir)
        self.user_agent = user_agent
        self.limiter = limiter or RateLimiter()
        self.opener = opener or self._urllib_open
        self.offline, self.max_retries = offline, max_retries
        self.sleep, self.now = sleep, now
        self.log: list[dict] = []

    # -- cache paths
    def _paths(self, url: str) -> tuple[Path, Path]:
        key = hashlib.sha256(url.encode()).hexdigest()
        return (self.cache_dir / f"{key}.body",
                self.cache_dir / f"{key}.json")

    def _read_cache(self, url: str):
        body_p, meta_p = self._paths(url)
        if body_p.exists() and meta_p.exists():
            meta = json.loads(meta_p.read_text())
            if meta.get("url") == url:
                return body_p.read_bytes(), meta
        return None

    def _write_cache(self, url, body, headers, fetched_at):
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        body_p, meta_p = self._paths(url)
        body_p.write_bytes(body)
        meta_p.write_text(json.dumps({
            "url": url, "fetched_at": iso(fetched_at),
            "etag": headers.get("etag") or headers.get("ETag"),
            "last_modified": headers.get("last-modified")
                             or headers.get("Last-Modified"),
            "sha256": hashlib.sha256(body).hexdigest(),
            "bytes": len(body)}, indent=2))

    @staticmethod
    def _urllib_open(url, headers):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, dict(r.headers.items()), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers.items()) if e.headers else {}, \
                e.read() if hasattr(e, "read") else b""

    def get(self, url: str, ttl_seconds: float = DEFAULT_TTL_SECONDS,
            force: bool = False) -> FetchResult:
        host = urllib.request.urlparse(url).hostname or ""
        if host not in ALLOWED_HOSTS:
            raise ValueError(f"host not allowlisted: {host!r} ({url})")
        cached = self._read_cache(url)
        if cached and not force:
            body, meta = cached
            age = (self.now() - parse_iso(meta["fetched_at"])).total_seconds()
            if age <= ttl_seconds or self.offline:
                res = FetchResult(url, body, parse_iso(meta["fetched_at"]),
                                  True, 200, meta.get("etag"))
                self._record(res)
                return res
        if self.offline:
            raise CacheMiss(f"offline and no fresh cache for {url}")

        headers = {"User-Agent": self.user_agent,
                   "Accept-Encoding": "identity"}
        if cached:  # conditional revalidation
            _, meta = cached
            if meta.get("etag"):
                headers["If-None-Match"] = meta["etag"]
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = meta["last_modified"]

        last_err = None
        for attempt in range(self.max_retries + 1):
            self.limiter.wait(host)
            status, resp_headers, body = self.opener(url, headers)
            resp_headers = {k.lower(): v for k, v in resp_headers.items()}
            if status == 304 and cached:
                body, meta = cached
                fetched = self.now()
                self._write_cache(url, body, {**meta, **resp_headers}, fetched)
                res = FetchResult(url, body, fetched, True, 304,
                                  meta.get("etag"))
                self._record(res)
                return res
            if status == 200:
                fetched = self.now()
                self._write_cache(url, body, resp_headers, fetched)
                res = FetchResult(url, body, fetched, False, 200,
                                  resp_headers.get("etag"))
                self._record(res)
                return res
            last_err = f"HTTP {status} for {url}"
            if status in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                retry_after = resp_headers.get("retry-after")
                delay = min(float(retry_after), 60.0) if retry_after and \
                    retry_after.isdigit() else min(2 ** attempt, 30)
                self.sleep(delay)
                continue
            break
        raise RuntimeError(last_err or f"fetch failed: {url}")

    def _record(self, res: FetchResult):
        self.log.append({"url": res.url, "fetched_at": iso(res.fetched_at),
                         "from_cache": res.from_cache, "status": res.status,
                         "sha256": res.sha256, "bytes": len(res.body)})


# ----------------------------------------------------------------- parsers
class _TableParser(HTMLParser):
    """Collect rows of the first table whose header contains 'Symbol'."""

    def __init__(self):
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table = self._row = self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_constituents_html(html: str, snapshot_at: datetime) -> list[dict]:
    p = _TableParser()
    p.feed(html)
    for table in p.tables:
        if not table:
            continue
        header = [h.lower() for h in table[0]]
        if not any("symbol" in h for h in header):
            continue
        idx = {name: next((i for i, h in enumerate(header) if name in h), None)
               for name in ("symbol", "security", "gics sector",
                            "gics sub-industry", "cik")}
        rows, seen = [], set()
        for raw in table[1:]:
            if idx["symbol"] is None or len(raw) <= idx["symbol"]:
                continue
            try:
                ticker = normalise_ticker(raw[idx["symbol"]])
            except ValueError:
                continue
            if ticker in seen:
                continue
            seen.add(ticker)
            get = lambda k: raw[idx[k]] if idx[k] is not None and \
                len(raw) > idx[k] else ""
            cik = get("cik").lstrip("0")
            rows.append({
                "ticker": ticker, "name": get("security"),
                "sector": get("gics sector"),
                "sub_industry": get("gics sub-industry"),
                "cik": int(cik) if cik.isdigit() else "",
                "snapshot_at": iso(snapshot_at),
                "source_url": WIKIPEDIA_SP500})
        if rows:
            return sorted(rows, key=lambda r: r["ticker"])
    raise ValueError("no constituents table (header containing 'Symbol') found")


def parse_constituents_csv(text: str, snapshot_at: datetime) -> list[dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip().lower(): (v or "").strip()
             for k, v in r.items()}
        ticker = normalise_ticker(r.get("ticker") or r.get("symbol") or "")
        cik = (r.get("cik") or "").lstrip("0")
        rows.append({"ticker": ticker, "name": r.get("name") or
                     r.get("security", ""), "sector": r.get("sector", ""),
                     "sub_industry": r.get("sub_industry", ""),
                     "cik": int(cik) if cik.isdigit() else "",
                     "snapshot_at": iso(snapshot_at),
                     "source_url": WIKIPEDIA_SP500})
    return sorted(rows, key=lambda r: r["ticker"])


def parse_stooq_prices(text: str, ticker: str) -> list[dict]:
    """Stooq daily CSV: Date,Open,High,Low,Close,Volume.

    NOTE: Stooq close is split-adjusted but not reliably dividend-adjusted;
    we emit it as adj_close for schema compatibility and label source=stooq
    so downstream code must not claim total-return adjustment.
    available_at = 23:59:59Z on the trading day (after US close).
    """
    ticker = normalise_ticker(ticker)
    if "No data" in text[:200] or text.lstrip().startswith("<"):
        return []  # bot-check / HTML error page, not CSV
    rows, seen = [], set()
    for r in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip().lower(): (v or "").strip()
             for k, v in r.items() if isinstance(v, str)}
        date, close = r.get("date", ""), r.get("close", "")
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date) or date in seen:
            continue
        try:
            price = float(close)
        except ValueError:
            continue
        if price <= 0:
            continue
        seen.add(date)
        rows.append({"date": date, "ticker": ticker,
                     "adj_close": f"{price:.6g}",
                     "available_at": f"{date}T23:59:59Z",
                     "source": "stooq"})
    return sorted(rows, key=lambda r: r["date"])


def parse_sec_tickers(payload: dict) -> dict[str, dict]:
    """company_tickers.json: {'0': {cik_str, ticker, title}, ...}"""
    out = {}
    for entry in payload.values():
        try:
            ticker = normalise_ticker(str(entry["ticker"]))
            cik = int(entry["cik_str"])
        except (KeyError, ValueError, TypeError):
            continue
        out[ticker] = {"ticker": ticker, "cik": cik,
                       "name": str(entry.get("title", ""))}
    return out


_SUBMISSION_KEYS = ["accessionNumber", "filingDate", "reportDate",
                    "acceptanceDateTime", "form", "primaryDocument",
                    "primaryDocDescription"]


def _parse_submission_block(block: dict, ticker: str, cik: int,
                            wanted: Optional[set], since: Optional[str],
                            seen: set) -> list[dict]:
    """One columnar submissions block (`recent` or a paginated file)."""
    cols = {k: block.get(k) or [] for k in _SUBMISSION_KEYS}
    n = len(cols["accessionNumber"])
    if any(len(v) != n for v in cols.values()):
        raise ValueError("EDGAR submissions column length mismatch")
    rows = []
    for i in range(n):
        form = cols["form"][i]
        accession = cols["accessionNumber"][i]
        if (wanted and form not in wanted) or accession in seen:
            continue
        seen.add(accession)
        filing_date = cols["filingDate"][i]
        acceptance = cols["acceptanceDateTime"][i]
        if acceptance:
            available = parse_iso(acceptance)
        elif filing_date:  # conservative: end of filing day UTC
            available = parse_iso(filing_date) + timedelta(days=1) \
                - timedelta(seconds=1)
        else:
            continue  # availability cannot be established; never fabricate
        if since and iso(available)[:10] < since:
            continue
        doc = cols["primaryDocument"][i]
        rows.append({
            "ticker": ticker, "cik": cik, "accession": accession,
            "form": form, "is_amendment": form.endswith("/A"),
            "filing_date": filing_date,
            "report_date": cols["reportDate"][i],
            "available_at": iso(available),
            "primary_document": doc,
            "description": cols["primaryDocDescription"][i],
            "url": SEC_ARCHIVES.format(
                cik=cik, acc_nodash=accession.replace("-", ""), doc=doc)
            if doc else "",
            "source": "sec_edgar"})
    return rows


def parse_sec_submissions(payload: dict, ticker: str,
                          forms: Iterable[str] = DEFAULT_FORMS,
                          since: Optional[str] = None,
                          extra_pages: Iterable[dict] = ()) -> list[dict]:
    """EDGAR submissions JSON -> filing rows, point-in-time available_at.

    `extra_pages` are the paginated payloads listed under filings.files
    (each is a bare columnar block, same fields as `recent`). Rows are
    deduped by accession across recent + pages (recent wins) and sorted
    newest first. Without extra_pages this is the old recent-only parse --
    for prolific filers like JPM that covers only ~1 year.
    """
    ticker = normalise_ticker(ticker)
    cik = int(payload.get("cik") or 0)
    wanted = set(forms) if forms else None
    seen: set = set()
    rows = _parse_submission_block(
        (payload.get("filings") or {}).get("recent") or {},
        ticker, cik, wanted, since, seen)
    for page in extra_pages:
        # Paginated files are bare columnar blocks; tolerate a wrapped
        # {"filings": {"recent": ...}} shape too.
        block = page
        if "accessionNumber" not in block:
            block = (page.get("filings") or {}).get("recent") or {}
        rows += _parse_submission_block(block, ticker, cik, wanted,
                                        since, seen)
    return sorted(rows, key=lambda r: r["available_at"], reverse=True)


def sec_submission_pages(payload: dict, since: Optional[str] = None,
                         max_pages: int = DEFAULT_MAX_SUBMISSION_PAGES
                         ) -> tuple[list[dict], dict]:
    """Choose paginated submissions files worth fetching for a payload.

    A page is skipped only when its filingTo proves every filing on it is
    before `since`. Returns (selected, info); info flags truncation when
    the page cap cuts history that `since` would otherwise include --
    callers must surface that, never silently present partial history.
    Page names are validated strictly (exact CIK match) so a malformed
    payload cannot steer fetches to arbitrary URLs.
    """
    if max_pages < 0:
        raise ValueError("max_pages must be >= 0")
    cik = int(payload.get("cik") or 0)
    files = (payload.get("filings") or {}).get("files") or []
    in_range, skipped_old = [], 0
    for entry in files:
        name = str(entry.get("name") or "")
        m = SEC_PAGE_RE.match(name)
        if not m or int(m.group(1)) != cik:
            raise ValueError(f"unexpected submissions page name: {name!r}")
        filing_to = str(entry.get("filingTo") or "")
        if since and filing_to and filing_to < since:
            skipped_old += 1
            continue
        in_range.append({"name": name,
                         "filing_from": entry.get("filingFrom"),
                         "filing_to": entry.get("filingTo"),
                         "filing_count": entry.get("filingCount")})
    selected = in_range[:max_pages]
    info = {"pages_available": len(files),
            "pages_in_range": len(in_range),
            "pages_selected": len(selected),
            "pages_skipped_before_since": skipped_old,
            "truncated": len(selected) < len(in_range)}
    return selected, info


def fetch_sec_filings(client: HttpClient, ticker: str, cik: int,
                      forms: Iterable[str] = DEFAULT_FORMS,
                      since: Optional[str] = None,
                      max_pages: int = DEFAULT_MAX_SUBMISSION_PAGES
                      ) -> tuple[list[dict], dict]:
    """Fetch main submissions payload + paginated history via the cached,
    rate-limited client (SEC host interval applies to every page)."""
    res = client.get(SEC_SUBMISSIONS.format(cik=cik))
    payload = json.loads(res.text)
    pages, info = sec_submission_pages(payload, since=since,
                                       max_pages=max_pages)
    extra = [json.loads(client.get(
        SEC_SUBMISSIONS_PAGE.format(name=p["name"])).text) for p in pages]
    rows = parse_sec_submissions(payload, ticker, forms=forms, since=since,
                                 extra_pages=extra)
    info = {**info, "ticker": normalise_ticker(ticker), "cik": cik,
            "rows": len(rows)}
    return rows, info


# ---------------------------------------------------------------- pipeline
@dataclass
class Plan:
    steps: list[dict] = field(default_factory=list)

    def add(self, kind, url, detail=""):
        host = urllib.request.urlparse(url).hostname or ""
        self.steps.append({"kind": kind, "url": url, "host": host,
                           "min_interval_s": HOST_MIN_INTERVAL.get(host, 1.0),
                           "detail": detail})


def build_plan(tickers: list[str], want_constituents=True,
               want_prices=True, want_filings=True) -> Plan:
    plan = Plan()
    if want_constituents:
        plan.add("constituents", WIKIPEDIA_SP500, "current S&P 500 snapshot")
    if want_prices:
        for t in tickers:
            plan.add("prices", STOOQ_CSV.format(symbol=stooq_symbol(t)), t)
    if want_filings:
        plan.add("sec_tickers", SEC_TICKERS, "ticker -> CIK map")
        for t in tickers:
            plan.add("sec_submissions",
                     SEC_SUBMISSIONS.format(cik=0).replace(
                         "CIK0000000000", "CIK<resolved-from-ticker-map>"),
                     f"{t} (+ paginated filings.files history pages, "
                     f"bounded by --since/--max-submission-pages)")
    return plan


def write_csv(path: Path, rows: list[dict], fields: list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def run(client: HttpClient, out_dir: Path, tickers: list[str],
        want_constituents=True, want_prices=True, want_filings=True,
        since: Optional[str] = None, forms=DEFAULT_FORMS,
        max_submission_pages: int = DEFAULT_MAX_SUBMISSION_PAGES) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"generated_at": iso(client.now()), "tickers": tickers,
                "sources": {"constituents": WIKIPEDIA_SP500,
                            "prices": "stooq.com daily CSV (free, no key)",
                            "filings": "SEC EDGAR (free, fair-access limits)"},
                "warnings": [
                    "Constituents are a CURRENT snapshot: survivorship bias "
                    "if used historically; snapshot_at records when.",
                    "Stooq close is split-adjusted, not reliably "
                    "dividend-adjusted; do not claim total returns.",
                    "Filing available_at is EDGAR acceptance time; never "
                    "use a filing before it."],
                "fetches": [], "outputs": {}}

    if want_constituents:
        res = client.get(WIKIPEDIA_SP500)
        rows = parse_constituents_html(res.text, res.fetched_at)
        write_csv(out_dir / "constituents.csv", rows,
                  ["ticker", "name", "sector", "sub_industry", "cik",
                   "snapshot_at", "source_url"])
        manifest["outputs"]["constituents.csv"] = len(rows)
        if not tickers:
            tickers = [r["ticker"] for r in rows]
            manifest["tickers"] = tickers

    if want_prices:
        all_rows = []
        for t in tickers:
            res = client.get(STOOQ_CSV.format(symbol=stooq_symbol(t)),
                             ttl_seconds=PRICE_TTL_SECONDS)
            all_rows += parse_stooq_prices(res.text, t)
        all_rows.sort(key=lambda r: (r["ticker"], r["date"]))
        write_csv(out_dir / "prices.csv", all_rows,
                  ["date", "ticker", "adj_close", "available_at", "source"])
        manifest["outputs"]["prices.csv"] = len(all_rows)

    if want_filings:
        res = client.get(SEC_TICKERS)
        cik_map = parse_sec_tickers(json.loads(res.text))
        all_rows, missing, pagination = [], [], {}
        for t in tickers:
            entry = cik_map.get(t)
            if not entry:
                missing.append(t)
                continue
            rows, info = fetch_sec_filings(
                client, t, entry["cik"], forms=forms, since=since,
                max_pages=max_submission_pages)
            all_rows += rows
            pagination[t] = info
            if info["truncated"]:
                manifest["warnings"].append(
                    f"{t}: submissions history truncated by page cap "
                    f"({info['pages_selected']} of {info['pages_in_range']} "
                    f"in-range pages fetched); older filings missing. "
                    f"Raise --max-submission-pages or set --since.")
        manifest["filings_pagination"] = pagination
        all_rows.sort(key=lambda r: (r["ticker"], r["available_at"]),
                      reverse=True)
        with (out_dir / "filings.jsonl").open("w") as f:
            for r in all_rows:
                f.write(json.dumps(r) + "\n")
        manifest["outputs"]["filings.jsonl"] = len(all_rows)
        if missing:
            manifest["warnings"].append(
                f"No SEC CIK found for: {', '.join(missing)}")

    manifest["fetches"] = client.log
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tickers", default="",
                    help="comma list, e.g. NVDA,AAPL (default: all "
                         "constituents — that is ~500 price fetches!)")
    ap.add_argument("--out", default="data")
    ap.add_argument("--cache-dir", default=".cache")
    ap.add_argument("--since", help="only filings available on/after YYYY-MM-DD; "
                    "also skips submissions pages entirely before this date")
    ap.add_argument("--max-submission-pages", type=int,
                    default=DEFAULT_MAX_SUBMISSION_PAGES,
                    help="cap on paginated SEC submissions files per ticker "
                         "(default %(default)s; 0 = recent block only). "
                         "Prolific filers (JPM) need ~60 pages to reach 2016")
    ap.add_argument("--forms", default=",".join(DEFAULT_FORMS))
    ap.add_argument("--skip", default="",
                    help="comma list of: constituents,prices,filings")
    ap.add_argument("--dry-run", action="store_true",
                    help="print fetch plan, no network, no writes")
    ap.add_argument("--offline", action="store_true",
                    help="cache only; cache miss is an error")
    ap.add_argument("--force", action="store_true", help="ignore cache TTL")
    args = ap.parse_args(argv)

    tickers = [normalise_ticker(t) for t in args.tickers.split(",") if t.strip()]
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    want = {k: k not in skip for k in ("constituents", "prices", "filings")}

    if args.dry_run:
        plan = build_plan(tickers or ["<all-constituents>"],
                          want["constituents"], want["prices"],
                          want["filings"])
        print(json.dumps({"dry_run": True, "network": "none",
                          "steps": plan.steps,
                          "note": "SEC submissions URLs resolve after the "
                                  "ticker->CIK map fetch."}, indent=2))
        return 0

    user_agent = os.environ.get("BASERATE_USER_AGENT", "").strip()
    if want["filings"] and "@" not in user_agent:
        print("Set BASERATE_USER_AGENT='BaseRate research you@example.com' "
              "(SEC fair-access requires contact info), or --skip filings.",
              file=sys.stderr)
        return 2
    if not user_agent:
        user_agent = "BaseRate research (contact unset)"
    client = HttpClient(Path(args.cache_dir), user_agent,
                        offline=args.offline)
    if args.force:  # TTL 0 via monkey-see: simplest honest switch
        orig = client.get
        client.get = lambda url, ttl_seconds=0, force=True: \
            orig(url, ttl_seconds=0, force=True)
    if args.max_submission_pages < 0:
        ap.error("--max-submission-pages must be >= 0")
    manifest = run(client, Path(args.out), tickers, want["constituents"],
                   want["prices"], want["filings"], since=args.since,
                   forms=tuple(f.strip() for f in args.forms.split(",")
                               if f.strip()),
                   max_submission_pages=args.max_submission_pages)
    print(json.dumps({"outputs": manifest["outputs"],
                      "fetches": len(manifest["fetches"]),
                      "from_cache": sum(1 for f in manifest["fetches"]
                                        if f["from_cache"])}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
