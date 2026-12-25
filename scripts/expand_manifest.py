#!/usr/bin/env python3
"""BaseRate phase 14: expand the filings manifest beyond NVDA/AAPL/JPM.

Goal: a manifest large and representative enough for a TRUE stratified
500-filing validation sample (the 132-filing / 3-ticker manifest cannot
support one -- sample_shortfall was 368).

How:
  * Tickers are chosen from the current S&P 500 constituents snapshot
    (output/constituents.csv) with sector-proportional allocation
    (largest-remainder, minimum 2 per sector when the budget allows),
    seeded shuffle within sector, existing tickers excluded.
  * Filings metadata (10-K/10-Q + amendments, since --since) is fetched
    from SEC EDGAR submissions via fetch_data's cached, host-allowlisted
    client, throttled to --rps requests/second (default 3, hard cap 5;
    SEC fair-access ceiling is 10/s). Identifying User-Agent comes from
    BASERATE_USER_AGENT, never from code.
  * Resumable: each ticker's rows land atomically in
    <out>/tickers/<TICKER>.jsonl plus a state file; a rerun skips
    completed tickers (zero network for them) and retries failures.
    The HTTP cache underneath makes even a wiped state file cheap.
  * Output: filings_expanded.jsonl (existing manifest + new tickers,
    deduped by accession, sector/name enriched) and
    manifest_phase14.json (provenance: selection, per-ticker rows /
    pagination truncation, request counts network vs cache, counts by
    sector/year/form). Truncation is flagged, never silent.

Honesty: constituents are a CURRENT snapshot (survivorship bias for
historical use); available_at is EDGAR acceptance time; metadata only
here -- filing texts are fetched separately (fetch_queue_texts.py) for
the stratified sample, and extraction stays mock until Nebius proof.
No card, no paid APIs, stdlib only.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fetch_data import (HttpClient, RateLimiter, fetch_sec_filings,  # noqa: E402
                        iso, utcnow)

MAX_RPS = 5.0  # polite ceiling; SEC fair access allows 10/s


# --- ticker selection -------------------------------------------------------

def sector_allocation(sector_sizes: dict[str, int], n: int,
                      min_per_sector: int = 2) -> dict[str, int]:
    """Proportional allocation of n tickers across sectors.

    Largest-remainder method; every sector gets at least
    min_per_sector when n can afford it, never more than it has.
    """
    sectors = sorted(sector_sizes)
    total = sum(sector_sizes.values())
    if n <= 0 or total == 0:
        return {s: 0 for s in sectors}
    n = min(n, total)
    floor_each = min_per_sector if n >= min_per_sector * len(sectors) else 0
    alloc = {s: min(floor_each, sector_sizes[s]) for s in sectors}
    remaining = n - sum(alloc.values())
    # Proportional shares of the remainder, largest remainder first.
    quotas = {s: remaining * sector_sizes[s] / total for s in sectors}
    for s in sectors:
        add = min(int(quotas[s]), sector_sizes[s] - alloc[s])
        alloc[s] += add
    leftover = n - sum(alloc.values())
    by_remainder = sorted(sectors,
                          key=lambda s: (-(quotas[s] - int(quotas[s])), s))
    while leftover > 0:
        progressed = False
        for s in by_remainder:
            if leftover == 0:
                break
            if alloc[s] < sector_sizes[s]:
                alloc[s] += 1
                leftover -= 1
                progressed = True
        if not progressed:
            break
    return alloc


def select_tickers(constituents: list[dict], n_new: int,
                   exclude: set[str], seed: int = 14) -> list[dict]:
    """Deterministic sector-stratified selection of new tickers."""
    # Dual share classes (e.g. NWS/NWSA) share one CIK and identical
    # filings; selecting both wastes a slot and dedupe drops one.
    seen_ciks = {str(r["cik"]) for r in constituents
                 if r["ticker"] in exclude and r.get("cik")}
    by_sector: dict[str, list[dict]] = defaultdict(list)
    for row in constituents:
        if row["ticker"] in exclude or not row.get("cik"):
            continue
        if str(row["cik"]) in seen_ciks:
            continue
        seen_ciks.add(str(row["cik"]))
        by_sector[row["sector"]].append(row)
    alloc = sector_allocation({s: len(v) for s, v in by_sector.items()},
                              n_new)
    rng = random.Random(seed)
    chosen = []
    for sector in sorted(by_sector):
        pool = sorted(by_sector[sector], key=lambda r: r["ticker"])
        rng.shuffle(pool)
        chosen.extend(pool[:alloc[sector]])
    return sorted(chosen, key=lambda r: (r["sector"], r["ticker"]))


# --- resumable per-ticker fetch ---------------------------------------------

def _atomic_write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.part")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    tmp.replace(path)


def expand(selected: list[dict], out_dir: Path, fetch_one,
           force: bool = False) -> dict:
    """Fetch metadata per ticker, resumably. fetch_one(row)->(rows,info).

    A ticker with an existing tickers/<T>.jsonl is skipped (resumed)
    unless force. Failures are recorded and do not abort the run.
    """
    tickers_dir = out_dir / "tickers"
    state_path = out_dir / "expand_state.json"
    state = {}
    if state_path.exists():
        state = json.loads(state_path.read_text())
    stats = {"selected": len(selected), "fetched": 0, "resumed_skip": 0,
             "failed": [], "rows_new": 0}
    for row in selected:
        ticker = row["ticker"]
        dest = tickers_dir / f"{ticker}.jsonl"
        if dest.exists() and not force:
            stats["resumed_skip"] += 1
            stats["rows_new"] += sum(1 for _ in dest.open())
            continue
        try:
            rows, info = fetch_one(row)
        except Exception as e:  # recorded; rerun retries this ticker
            stats["failed"].append({"ticker": ticker,
                                    "error": str(e)[:300]})
            state[ticker] = {"status": "failed", "error": str(e)[:300],
                             "at": iso(utcnow())}
            continue
        enriched = [{**r, "sector": row["sector"], "name": row["name"],
                     "sub_industry": row.get("sub_industry", "")}
                    for r in rows]
        _atomic_write_jsonl(dest, enriched)
        state[ticker] = {"status": "done", "rows": len(enriched),
                         "pagination": info, "at": iso(utcnow())}
        stats["fetched"] += 1
        stats["rows_new"] += len(enriched)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2))
    stats["state"] = state
    return stats


def merge_manifests(existing_path: Path, tickers_dir: Path,
                    constituents: list[dict],
                    include_tickers: set[str] | None = None
                    ) -> tuple[list[dict], dict]:
    """Existing filings.jsonl + per-ticker files, deduped by accession."""
    meta = {r["ticker"]: r for r in constituents}
    merged, seen, dupes = [], set(), 0
    sources = []
    if existing_path.exists():
        sources.append(existing_path)
    ignored_files = []
    if tickers_dir.is_dir():
        for f in sorted(tickers_dir.glob("*.jsonl")):
            if include_tickers is not None and f.stem not in include_tickers:
                ignored_files.append(f.name)  # stale selection, not merged
                continue
            sources.append(f)
    for src in sources:
        for line in src.read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            acc = row.get("accession")
            if not acc or acc in seen:
                dupes += 1
                continue
            seen.add(acc)
            c = meta.get(row.get("ticker"), {})
            merged.append({**row,
                           "sector": row.get("sector") or c.get("sector", ""),
                           "name": row.get("name") or c.get("name", "")})
    merged.sort(key=lambda r: (r["ticker"], r["available_at"]))
    info = {"rows": len(merged), "duplicate_accessions_dropped": dupes,
            "tickers": len({r["ticker"] for r in merged}),
            "by_sector": dict(Counter(r["sector"] for r in merged)
                              .most_common()),
            "by_form": dict(Counter(r["form"] for r in merged)
                            .most_common()),
            "by_year": dict(sorted(Counter(
                str(r.get("filing_date") or r["available_at"])[:4]
                for r in merged).items())),
            "tickers_list": sorted({r["ticker"] for r in merged}),
            "ignored_stale_ticker_files": ignored_files,
            "rows_per_ticker": dict(sorted(
                Counter(r["ticker"] for r in merged).items(),
                key=lambda kv: kv[1]))}
    return merged, info


# --- CLI ----------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--constituents",
                    default=str(HERE / "output" / "constituents.csv"))
    ap.add_argument("--existing",
                    default=str(HERE / "output" / "filings.jsonl"))
    ap.add_argument("--out", default=str(HERE / "output" / "phase14"))
    ap.add_argument("--cache-dir", default=str(HERE / ".cache"))
    ap.add_argument("--new-tickers", type=int, default=60)
    ap.add_argument("--since", default="2016-01-01")
    ap.add_argument("--max-pages", type=int, default=25,
                    help="submissions pagination cap per ticker")
    ap.add_argument("--rps", type=float, default=3.0,
                    help="SEC requests/second (polite; hard cap 5)")
    ap.add_argument("--seed", type=int, default=14)
    ap.add_argument("--force", action="store_true",
                    help="refetch tickers already on disk")
    ap.add_argument("--dry-run", action="store_true",
                    help="print selection only, no network")
    args = ap.parse_args(argv)
    if not (0 < args.rps <= MAX_RPS):
        ap.error(f"--rps must be in (0, {MAX_RPS}] (polite SEC ceiling)")

    constituents = list(csv.DictReader(open(args.constituents)))
    existing_tickers = set()
    if Path(args.existing).exists():
        for line in Path(args.existing).read_text().splitlines():
            if line.strip():
                existing_tickers.add(json.loads(line)["ticker"])
    selected = select_tickers(constituents, args.new_tickers,
                              existing_tickers, seed=args.seed)
    print(json.dumps({
        "existing_tickers": sorted(existing_tickers),
        "selected_new": len(selected),
        "by_sector": dict(Counter(r["sector"] for r in selected)
                          .most_common()),
        "tickers": [r["ticker"] for r in selected]}, indent=2))
    if args.dry_run:
        return 0

    ua = os.environ.get("BASERATE_USER_AGENT", "").strip()
    if "@" not in ua:
        print("Set BASERATE_USER_AGENT='BaseRate research you@example.com' "
              "(SEC fair-access requires contact info).", file=sys.stderr)
        return 2
    interval = 1.0 / args.rps
    client = HttpClient(Path(args.cache_dir), ua, limiter=RateLimiter(
        {"www.sec.gov": interval, "data.sec.gov": interval,
         "stooq.com": 1.0, "en.wikipedia.org": 1.0}))

    def fetch_one(row):
        return fetch_sec_filings(client, row["ticker"], int(row["cik"]),
                                 since=args.since,
                                 max_pages=args.max_pages)

    out = Path(args.out)
    stats = expand(selected, out, fetch_one, force=args.force)
    merged, merge_info = merge_manifests(
        Path(args.existing), out / "tickers", constituents,
        include_tickers={r["ticker"] for r in selected})
    _atomic_write_jsonl(out / "filings_expanded.jsonl", merged)
    truncated = sorted(t for t, s in stats["state"].items()
                       if (s.get("pagination") or {}).get("truncated"))
    manifest = {
        "phase": 14, "generated_at": iso(utcnow()),
        "since": args.since, "seed": args.seed, "rps": args.rps,
        "max_pages_per_ticker": args.max_pages,
        "constituents_snapshot": constituents[0].get("snapshot_at")
        if constituents else None,
        "warnings": [
            "Constituents are a CURRENT snapshot: survivorship bias if "
            "used historically.",
            "available_at is EDGAR acceptance time; never period end.",
            "Metadata only; texts fetched separately for the sample."],
        "existing_tickers": sorted(existing_tickers),
        "selected_new_tickers": [r["ticker"] for r in selected],
        "selection_by_sector": dict(Counter(r["sector"] for r in selected)
                                    .most_common()),
        "fetch": {k: stats[k] for k in
                  ("selected", "fetched", "resumed_skip", "failed",
                   "rows_new")},
        "http_requests": {
            "total": len(client.log),
            "network": sum(1 for e in client.log if not e["from_cache"]),
            "from_cache": sum(1 for e in client.log if e["from_cache"])},
        "pagination_truncated_tickers": truncated,
        "merged_manifest": merge_info,
    }
    (out / "manifest_phase14.json").write_text(
        json.dumps(manifest, indent=2))
    print(json.dumps({k: manifest[k] for k in
                      ("fetch", "http_requests",
                       "pagination_truncated_tickers")}, indent=2))
    print(json.dumps(merge_info, indent=2))
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
