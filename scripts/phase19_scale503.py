#!/usr/bin/env python3
"""BaseRate phase 19: scale manifest + prices/base-rates toward all 503.

Resumable chunk runner (the honest-progress phase):
  * Universe = output/constituents.csv (503 tickers, 500 unique CIKs;
    dual share classes share a CIK and therefore identical filings --
    fetched once via the HTTP cache, stored per ticker, deduped in the
    merged file by (ticker, accession), never silently dropped).
  * SEC metadata (10-K/10-Q + amendments since 2016): EDGAR submissions
    via fetch_data's cached, host-allowlisted client at --rps
    (default 3, hard cap 5; SEC fair-access ceiling is 10/s).
    Per-ticker files in output/phase19/tickers/<T>.jsonl; a rerun skips
    completed tickers with zero network. Seeded from phase-14 ticker
    files (incl. 4 fetched-but-unmerged) + the original 3-ticker
    filings.jsonl, so prior work is never refetched or double-counted.
  * Prices: Yahoo chart adjusted close (unofficial, licence pending;
    Stooq bot-checked), resumable per-ticker cache seeded from phase 15,
    <=2 req/s, hard stop on HTTP 429/403 (recorded, chunk ends).
  * Base rates recomputed offline for every price-cached ticker
    (point-in-time, windows fully realised by as_of).
  * Chunk order is sector-stratified round-robin, so any partial chunk
    is representative, not alphabetical-sector-biased.
  * output/phase19/progress.json always reports done/remaining/failed
    against the full 503 -- partial progress is labelled partial.

No card, no paid APIs, stdlib only. User-Agent from BASERATE_USER_AGENT.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import statistics
import sys
import time
import urllib.error
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FILES / "baserate-eval"))
sys.path.insert(0, str(FILES / "baserate-quant"))
from fetch_data import (HttpClient, RateLimiter, fetch_sec_filings,  # noqa: E402
                        iso, utcnow)
from expand_manifest import expand, _atomic_write_jsonl  # noqa: E402
from phase15_prices_ab import parse_yahoo_chart, fetch_ticker  # noqa: E402
from base_rates import PriceRow, base_rates  # noqa: E402

DATA = HERE / "output"
OUT = DATA / "phase19"
MAX_RPS = 5.0
AS_OF = date(2026, 12, 24)


def load_constituents(path: Path = DATA / "constituents.csv") -> list[dict]:
    return list(csv.DictReader(open(path)))


def stratified_order(constituents: list[dict],
                     exclude: set[str]) -> list[dict]:
    """Sector round-robin order (largest sector first each round).

    Deterministic; any prefix is roughly sector-proportional.
    """
    by_sector: dict[str, list[dict]] = defaultdict(list)
    for r in constituents:
        if r["ticker"] not in exclude:
            by_sector[r["sector"]].append(r)
    for v in by_sector.values():
        v.sort(key=lambda r: r["ticker"])
    sectors = sorted(by_sector, key=lambda s: (-len(by_sector[s]), s))
    out, i = [], 0
    while len(out) < sum(len(v) for v in by_sector.values()):
        for s in sectors:
            if i < len(by_sector[s]):
                out.append(by_sector[s][i])
        i += 1
    return out


def seed_sec(out: Path = OUT) -> dict:
    """Seed per-ticker SEC files from phase 14 + original manifest."""
    tickers_dir = out / "tickers"
    tickers_dir.mkdir(parents=True, exist_ok=True)
    seeded = []
    p14 = DATA / "phase14" / "tickers"
    if p14.is_dir():
        for f in sorted(p14.glob("*.jsonl")):
            dest = tickers_dir / f.name
            if not dest.exists():
                shutil.copyfile(f, dest)
                seeded.append(f.stem)
    # Original 3 tickers live only in filings.jsonl.
    orig = DATA / "filings.jsonl"
    if orig.exists():
        by_ticker: dict[str, list[dict]] = defaultdict(list)
        for line in orig.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                by_ticker[r["ticker"]].append(r)
        meta = {r["ticker"]: r for r in load_constituents()}
        for t, rows in by_ticker.items():
            dest = tickers_dir / f"{t}.jsonl"
            if not dest.exists():
                c = meta.get(t, {})
                _atomic_write_jsonl(dest, [
                    {**r, "sector": r.get("sector") or c.get("sector", ""),
                     "name": r.get("name") or c.get("name", "")}
                    for r in rows])
                seeded.append(t)
    return {"seeded_tickers": sorted(seeded)}


def seed_prices(out: Path = OUT) -> dict:
    cache = out / "price_cache"
    cache.mkdir(parents=True, exist_ok=True)
    seeded = []
    p15 = DATA / "phase15" / "price_cache"
    if p15.is_dir():
        for f in sorted(p15.glob("*.json")):
            dest = cache / f.name
            if not dest.exists():
                shutil.copyfile(f, dest)
                seeded.append(f.stem)
    return {"seeded_tickers": sorted(seeded)}


def done_tickers(directory: Path, suffix: str) -> set[str]:
    if not directory.is_dir():
        return set()
    return {f.name[: -len(suffix)] for f in directory.glob(f"*{suffix}")
            if f.stat().st_size > 0}


def merge_filings(out: Path = OUT) -> tuple[list[dict], dict]:
    """All per-ticker files merged, deduped by (ticker, accession)."""
    merged, seen, dupes = [], set(), 0
    for f in sorted((out / "tickers").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            key = (r["ticker"], r.get("accession"))
            if not r.get("accession") or key in seen:
                dupes += 1
                continue
            seen.add(key)
            merged.append(r)
    merged.sort(key=lambda r: (r["ticker"], r["available_at"]))
    info = {
        "rows": len(merged),
        "tickers": len({r["ticker"] for r in merged}),
        "unique_accessions": len({r["accession"] for r in merged}),
        "duplicate_ticker_accession_dropped": dupes,
        "amendments": sum(1 for r in merged if r.get("is_amendment")),
        "by_form": dict(Counter(r["form"] for r in merged).most_common()),
        "by_sector_rows": dict(Counter(r.get("sector", "")
                                       for r in merged).most_common()),
        "by_year": dict(sorted(Counter(
            str(r.get("filing_date") or r["available_at"])[:4]
            for r in merged).items())),
        "rows_per_ticker_min": min(Counter(
            r["ticker"] for r in merged).values(), default=0),
        "rows_per_ticker_max": max(Counter(
            r["ticker"] for r in merged).values(), default=0),
        "thin_tickers_under_10_rows": sorted(
            t for t, n in Counter(r["ticker"] for r in merged).items()
            if n < 10),
    }
    return merged, info


def fetch_prices_chunk(tickers: list[str], out: Path = OUT,
                       min_interval: float = 0.5,
                       fetcher=fetch_ticker,
                       sleep=time.sleep, clock=time.monotonic) -> dict:
    """Fetch/cache prices for chunk; hard stop on 429/403."""
    cache = out / "price_cache"
    cache.mkdir(parents=True, exist_ok=True)
    stats = {"requested": len(tickers), "fetched_network": 0,
             "resumed_skip": 0, "failed": [], "stopped": None}
    last = None
    for t in tickers:
        dest = cache / f"{t}.json"
        if dest.exists() and dest.stat().st_size > 0:
            stats["resumed_skip"] += 1
            continue
        if last is not None:
            wait = min_interval - (clock() - last)
            if wait > 0:
                sleep(wait)
        last = clock()
        try:
            payload = fetcher(t)
            rows, _ = parse_yahoo_chart(payload, t)  # validate pre-cache
            if not rows:
                raise ValueError(f"{t}: zero price rows")
        except urllib.error.HTTPError as e:
            if e.code in (429, 403):
                stats["stopped"] = {"ticker": t, "http": e.code,
                                    "reason": "rate-limit/block stop rule"}
                break
            stats["failed"].append({"ticker": t, "error": f"HTTP {e.code}"})
            continue
        except Exception as e:  # recorded; rerun retries
            stats["failed"].append({"ticker": t, "error": str(e)[:300]})
            continue
        tmp = dest.with_suffix(".json.part")
        tmp.write_text(json.dumps(payload))
        tmp.replace(dest)
        stats["fetched_network"] += 1
    return stats


def compute_base_rates(out: Path = OUT) -> dict:
    """Offline base rates for every price-cached ticker."""
    cache = out / "price_cache"
    per_ticker, failures = {}, []
    total_rows = 0
    for f in sorted(cache.glob("*.json")):
        t = f.stem
        try:
            rows, stats = parse_yahoo_chart(json.loads(f.read_text()), t)
        except Exception as e:
            failures.append({"ticker": t, "error": str(e)[:200]})
            continue
        total_rows += len(rows)
        price_rows = [PriceRow(date.fromisoformat(r["date"]), t,
                               r["adj_close"]) for r in rows]
        br = base_rates(price_rows, t, AS_OF)
        per_ticker[t] = {**br, "price_stats": stats,
                         "sha256": hashlib.sha256(
                             f.read_bytes()).hexdigest()}
    medians = {}
    for h in (1, 5, 20):
        vals = [v["windows"][str(h)]["typical_abs_move"]
                for v in per_ticker.values()
                if v["windows"][str(h)]["typical_abs_move"] is not None]
        medians[str(h)] = statistics.median(vals) if vals else None
    result = {
        "as_of": AS_OF.isoformat(), "tickers": len(per_ticker),
        "total_price_rows": total_rows,
        "source": "Yahoo chart adjclose (unofficial, licence pending; "
                  "Stooq bot-checked)",
        "caveat": "current-constituent snapshot: survivorship bias; "
                  "overlapping windows, n is not independent samples; "
                  "predecessor series possible for recent listings",
        "median_typical_abs_move": medians,
        "failures": failures,
        "short_history_under_1000_rows": sorted(
            t for t, v in per_ticker.items()
            if v["price_stats"]["rows"] < 1000),
        "base_rates": per_ticker,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "base_rates_progress.json").write_text(
        json.dumps(result, indent=2) + "\n")
    return {k: result[k] for k in
            ("as_of", "tickers", "total_price_rows",
             "median_typical_abs_move", "failures",
             "short_history_under_1000_rows")}


def progress(constituents: list[dict], out: Path = OUT,
             extra: dict | None = None) -> dict:
    universe = {r["ticker"] for r in constituents}
    sec_done = done_tickers(out / "tickers", ".jsonl") & universe
    price_done = done_tickers(out / "price_cache", ".json") & universe
    sector_total = Counter(r["sector"] for r in constituents)
    sector_of = {r["ticker"]: r["sector"] for r in constituents}
    merged, merge_info = merge_filings(out)
    _atomic_write_jsonl(out / "filings_progress.jsonl", merged)
    state_path = out / "expand_state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    prog = {
        "phase": 19, "generated_at": iso(utcnow()),
        "universe_tickers": len(universe),
        "universe_unique_ciks": len({r["cik"] for r in constituents}),
        "constituents_snapshot": constituents[0].get("snapshot_at")
        if constituents else None,
        "sec_metadata": {
            "done": len(sec_done), "remaining": len(universe - sec_done),
            "pct": round(100 * len(sec_done) / len(universe), 1),
            "failed_in_state": sorted(
                t for t, s in state.items()
                if s.get("status") == "failed"),
            "pagination_truncated": sorted(
                t for t, s in state.items()
                if (s.get("pagination") or {}).get("truncated")),
            "merged": merge_info,
            "by_sector_done": {
                s: f"{sum(1 for t in sec_done if sector_of[t] == s)}"
                   f"/{sector_total[s]}" for s in sorted(sector_total)},
            "remaining_tickers": sorted(universe - sec_done),
        },
        "prices_base_rates": {
            "done": len(price_done),
            "remaining": len(universe - price_done),
            "pct": round(100 * len(price_done) / len(universe), 1),
            "remaining_tickers": sorted(universe - price_done),
        },
        "warnings": [
            "PARTIAL until done == 503 for both SEC and prices.",
            "Constituents are a CURRENT snapshot: survivorship bias.",
            "Prices Yahoo chart adjclose unofficial, licence pending.",
            "Dual share classes share CIK/filings; merged rows are "
            "per ticker, unique_accessions counts companies' filings.",
            "available_at is EDGAR acceptance time; never period end."],
    }
    if extra:
        prog["this_run"] = extra
    out.mkdir(parents=True, exist_ok=True)
    (out / "progress.json").write_text(json.dumps(prog, indent=2) + "\n")
    return prog


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sec-chunk", type=int, default=120,
                    help="new SEC tickers this run (0 = none)")
    ap.add_argument("--price-chunk", type=int, default=120,
                    help="new price tickers this run (0 = none)")
    ap.add_argument("--rps", type=float, default=3.0)
    ap.add_argument("--since", default="2016-01-01")
    ap.add_argument("--max-pages", type=int, default=25)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true",
                    help="offline recount + base rates only")
    args = ap.parse_args(argv)
    if not (0 < args.rps <= MAX_RPS):
        ap.error(f"--rps must be in (0, {MAX_RPS}]")

    constituents = load_constituents()
    universe = {r["ticker"] for r in constituents}
    seed_info = {"sec": seed_sec(), "prices": seed_prices()}
    sec_done = done_tickers(OUT / "tickers", ".jsonl") & universe
    price_done = done_tickers(OUT / "price_cache", ".json") & universe
    sec_queue = stratified_order(constituents, sec_done)
    price_queue = stratified_order(constituents, price_done)
    plan = {
        "universe": len(universe),
        "sec_done_before": len(sec_done),
        "sec_chunk": [r["ticker"] for r in sec_queue[:args.sec_chunk]],
        "price_done_before": len(price_done),
        "price_chunk": [r["ticker"]
                        for r in price_queue[:args.price_chunk]],
        "seeded": {k: len(v["seeded_tickers"])
                   for k, v in seed_info.items()},
    }
    print(json.dumps(plan, indent=2))
    if args.dry_run:
        return 0

    extra: dict = {"plan_counts": {k: (len(v) if isinstance(v, list)
                                       else v)
                                   for k, v in plan.items()
                                   if k != "seeded"},
                   "seeded_counts": plan["seeded"]}
    if not args.status and args.sec_chunk > 0 and sec_queue:
        ua = os.environ.get("BASERATE_USER_AGENT", "").strip()
        if "@" not in ua:
            print("Set BASERATE_USER_AGENT='BaseRate research "
                  "you@example.com'", file=sys.stderr)
            return 2
        interval = 1.0 / args.rps
        client = HttpClient(HERE / ".cache", ua, limiter=RateLimiter(
            {"www.sec.gov": interval, "data.sec.gov": interval}))

        def fetch_one(row):
            return fetch_sec_filings(client, row["ticker"],
                                     int(row["cik"]), since=args.since,
                                     max_pages=args.max_pages)

        stats = expand(sec_queue[:args.sec_chunk], OUT, fetch_one)
        extra["sec"] = {k: stats[k] for k in
                        ("selected", "fetched", "resumed_skip", "failed",
                         "rows_new")}
        extra["sec_http_requests"] = {
            "total": len(client.log),
            "network": sum(1 for e in client.log if not e["from_cache"]),
            "from_cache": sum(1 for e in client.log if e["from_cache"])}
        print("SEC", json.dumps(extra["sec"]),
              json.dumps(extra["sec_http_requests"]))
    if not args.status and args.price_chunk > 0 and price_queue:
        pstats = fetch_prices_chunk(
            [r["ticker"] for r in price_queue[:args.price_chunk]])
        extra["prices"] = pstats
        print("PRICES", json.dumps(pstats))
    extra["base_rates"] = compute_base_rates()
    prog = progress(constituents, extra=extra)
    print(json.dumps({
        "sec": {k: prog["sec_metadata"][k]
                for k in ("done", "remaining", "pct")},
        "sec_rows": prog["sec_metadata"]["merged"]["rows"],
        "sec_unique_accessions":
            prog["sec_metadata"]["merged"]["unique_accessions"],
        "prices": prog["prices_base_rates"],
        "base_rates_tickers": extra["base_rates"]["tickers"],
        "price_rows": extra["base_rates"]["total_price_rows"],
        "median_typical_abs_move":
            extra["base_rates"]["median_typical_abs_move"]}, indent=2))
    failed = (extra.get("sec", {}).get("failed")
              or extra.get("prices", {}).get("failed")
              or extra.get("prices", {}).get("stopped"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
