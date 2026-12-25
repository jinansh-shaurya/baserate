#!/usr/bin/env python3
"""Fetch SEC filing texts listed in pipeline.py's fetch_queue.json.

SEC fair access: max 5 requests/second (0.2s spacing, stricter than the
SEC's 10/s ceiling), identifying User-Agent with contact email, only
www.sec.gov URLs, resumable (existing non-empty files are skipped),
atomic writes, bounded retries with backoff on 429/5xx. No other hosts,
no credentials, no paid services.

Output files are named <ticker>_<accession>.htm so pipeline.py's
find_local_texts() picks them up. A fetch_manifest.jsonl in the output
dir records url/bytes/sha256/status per accession.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

USER_AGENT = "BaseRate research jinu16js@gmail.com"
MIN_INTERVAL_S = 0.2  # 5 req/s
ALLOWED_HOST = "www.sec.gov"
ACCESSION_RE = re.compile(r"^\d{10}-\d{2}-\d{6}$")


def validate_queue_row(row: dict) -> None:
    if not ACCESSION_RE.match(str(row.get("accession", ""))):
        raise ValueError(f"bad accession: {row.get('accession')!r}")
    url = str(row.get("url") or "")
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != ALLOWED_HOST:
        raise ValueError(f"URL not on {ALLOWED_HOST}: {url!r}")
    # Class-share tickers carry a dot/dash (BF.B, BRK.B); still no
    # path separators or other characters that could escape out_dir.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,9}",
                        str(row.get("ticker", ""))):
        raise ValueError(f"bad ticker: {row.get('ticker')!r}")


def dest_name(row: dict) -> str:
    return f"{row['ticker'].lower()}_{row['accession']}.htm"


def fetch_one(url: str, opener=urllib.request.urlopen, retries: int = 3,
              sleep=time.sleep) -> bytes:
    # gzip: filing HTML is ~3MB identity; compressed transfer keeps a
    # scale chunk polite in bandwidth too, request rate unchanged.
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip",
        "Host": ALLOWED_HOST,
    })
    last = None
    for attempt in range(retries + 1):
        try:
            with opener(req, timeout=120) as resp:
                data = resp.read()
                enc = ""
                headers = getattr(resp, "headers", None)
                if headers is not None:
                    enc = (headers.get("Content-Encoding") or "").lower()
                if "gzip" in enc or data[:2] == b"\x1f\x8b":
                    data = gzip.decompress(data)
                return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries:
                raise
            sleep(min(30.0, 2.0 ** attempt * 2))
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if attempt == retries:
                raise
            sleep(min(30.0, 2.0 ** attempt * 2))
    raise RuntimeError(str(last))  # unreachable


def looks_like_filing(data: bytes) -> bool:
    if len(data) < 5000:
        return False
    head = data[:4096].lower()
    return b"<html" in head or b"<!doctype" in head or b"<document" in head


def fetch_queue(queue_path, out_dir, limit: int | None = None,
                min_interval: float = MIN_INTERVAL_S,
                opener=urllib.request.urlopen, sleep=time.sleep,
                clock=time.monotonic) -> dict:
    queue = json.loads(Path(queue_path).read_text())
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "fetch_manifest.jsonl"
    stats = {"queue": len(queue), "fetched": 0, "skipped_existing": 0,
             "failed": 0, "bytes_fetched": 0, "failures": []}
    last_start = None
    rows = queue[:limit] if limit else queue
    with manifest_path.open("a") as mf:
        for row in rows:
            validate_queue_row(row)
            dest = out / dest_name(row)
            if dest.exists() and dest.stat().st_size > 0:
                stats["skipped_existing"] += 1
                continue
            if last_start is not None:
                wait = min_interval - (clock() - last_start)
                if wait > 0:
                    sleep(wait)
            last_start = clock()
            try:
                data = fetch_one(row["url"], opener=opener, sleep=sleep)
                if not looks_like_filing(data):
                    raise ValueError(f"suspicious content ({len(data)} bytes)")
            except Exception as e:  # recorded, queue continues
                stats["failed"] += 1
                stats["failures"].append(
                    {"accession": row["accession"], "error": str(e)[:200]})
                mf.write(json.dumps({"accession": row["accession"],
                                     "ticker": row["ticker"],
                                     "url": row["url"], "status": "failed",
                                     "error": str(e)[:200]}) + "\n")
                mf.flush()
                continue
            tmp = dest.with_suffix(".htm.part")
            tmp.write_bytes(data)
            tmp.replace(dest)
            stats["fetched"] += 1
            stats["bytes_fetched"] += len(data)
            mf.write(json.dumps({
                "accession": row["accession"], "ticker": row["ticker"],
                "url": row["url"], "status": "fetched",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "file": dest.name}) + "\n")
            mf.flush()
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--min-interval", type=float, default=MIN_INTERVAL_S,
                    help="seconds between requests (default %(default)s = "
                         "5/s; phase 14 uses 0.25 = 4/s; never below 0.2)")
    args = ap.parse_args(argv)
    if args.min_interval < MIN_INTERVAL_S:
        ap.error("--min-interval below 0.2 would exceed 5 req/s")
    stats = fetch_queue(args.queue, args.out_dir, limit=args.limit,
                        min_interval=args.min_interval)
    print(json.dumps(stats, indent=2))
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
