#!/usr/bin/env python3
"""Phase-21 extraction scale chunk: parallel, resumable mock pipeline.

Why: pipeline.py is single-threaded (~74 filings/87s measured 25 Dec
2026 -> ~39 min for 2,000, ~7h for the 21,020-filing periodic
universe). This runner keeps pipeline.py's exact semantics (same
stratified sample, tiers, excerpt caps, mock extractor, validator
gate vs FULL text, ledger keys/row shape) but extracts filings in a
process pool and appends ledger rows incrementally, so a chunk can be
stopped/resumed without re-extracting. Fetching stays separate
(fetch_queue_texts.py, SEC fair access <=3 req/s for scale chunks).

Honesty: mock_keyword_pipeline only -- plumbing/coverage/citation
proof at scale, never Nebius extraction, never signal evidence.
Universe note: 21,020 unique periodic (10-K/10-Q) accessions across
503 tickers (phase-19 manifest; 122 dual-class duplicate rows
deduped). The 31,525 figure is Shaurya-side 8-K; this runner does
not claim it. Cost extrapolation in the report still uses the
pipeline's 31,525 denominator for comparability, labelled as such
in the milestone doc.
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pipeline as P

_CLIENT = None


def _client():
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = P.NebiusClient(P.NebiusConfig.from_env({}))
        assert _CLIENT.config.mode == "mock", "mock/local only"
    return _CLIENT


def extract_filing(task: tuple[dict, str, list[str]]) -> list[dict]:
    """Ledger rows for one filing; mirrors pipeline.run_pipeline body."""
    f, path_str, wanted_labels = task
    client = _client()
    raw = Path(path_str).read_text(errors="replace")
    full_text = P.normalize_text(raw)
    sections = P.extract_sections(raw)
    rows = []
    for name, label in P.SECTION_LABELS.items():
        if label not in wanted_labels:
            continue
        key = P._ledger_key(f["accession"], label)
        sec = sections.get(name)
        if not sec:
            reason = P.classify_missing_section(raw, name, f.get("form"))
            rows.append({
                "ledger_key": key, "ticker": f["ticker"],
                "accession": f["accession"], "section": label,
                "tier": f["tier"],
                "status": ("section_missing"
                           if reason == "heading_unparsed"
                           else "section_absent"),
                "missing_reason": reason,
                "extraction_method": P.EXTRACTION_METHOD})
            continue
        ex = P.targeted_excerpt(sec["text"], tier=f["tier"])
        req = P.ExtractionRequest(
            ticker=f["ticker"], accession_number=f["accession"],
            filing_type=f["form"], filed_at=f["available_at"],
            excerpt=ex["excerpt"], section=label, tier=f["tier"],
            period_end=f.get("report_date"))
        result = client.extract_one(req)
        row = {"ledger_key": key, "ticker": f["ticker"],
               "accession": f["accession"], "section": label,
               "tier": f["tier"], "status": result.status,
               "extraction_method": P.EXTRACTION_METHOD,
               "excerpt_tokens": ex["estimated_tokens"],
               "excerpt_cap_tokens": ex["cap_tokens"],
               "sentences_kept": ex["sentences_kept"],
               "sentences_total": ex["sentences_total"],
               "estimated_input_tokens": result.estimated_input_tokens,
               "estimated_cost_usd": result.estimated_cost_usd,
               "detail": result.detail,
               "section_chars": len(sec["text"]),
               "section_heading": sec["heading"][:120],
               "excerpt_whole_section": ex.get("whole_section", False)}
        if result.extraction is not None:
            gate = P.validate(result.extraction, full_text)
            row["validator_valid"] = gate["valid"]
            row["validator_errors"] = gate["errors"]
            row["validator_warnings"] = gate["warnings"]
            row["signal_count"] = gate.get("signal_count", 0)
            row["categories"] = [s["category"] for s in
                                 result.extraction.get("signals", [])]
            src = P.norm(full_text)
            quotes = [s.get("evidence_quote", "") for s in
                      result.extraction.get("signals", [])]
            row["citations_total"] = len(quotes)
            row["citations_verbatim"] = sum(
                1 for q in quotes if q and P.norm(q) in src)
            if gate["valid"]:
                row["extraction"] = result.extraction
            else:
                row["status"] = "quarantined"
        if row["status"] == "insufficient_evidence":
            reason = P.insufficient_reason(sec["text"])
            row["insufficient_reason"] = reason
            row["usable_as_no_change"] = reason == "no_material_change"
        rows.append(row)
    return rows


def run(filings_path, texts_dir, out_dir, sample_n=2000, seed=21,
        workers=4, limit_new=None) -> dict:
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    filings, rejected = P.load_filings(filings_path)
    filings = P.assign_tiers(filings)
    sample = P.stratified_sample(filings, n=sample_n, seed=seed)
    local = P.find_local_texts(texts_dir)
    queue = P.fetch_queue(sample, local)
    ledger_path = out / "ledger.jsonl"
    ledger = P.load_ledger(ledger_path)

    tasks = []
    for f in sample:
        path = local.get(f["accession"])
        if path is None:
            continue
        wanted = [label for label in P.SECTION_LABELS.values()
                  if P._ledger_key(f["accession"], label) not in ledger]
        if wanted:
            tasks.append((f, str(path), wanted))
    already = len(sample) - len(queue) - len(tasks)
    if limit_new is not None:
        tasks = tasks[:limit_new]

    t0 = time.monotonic()
    done = 0
    with ledger_path.open("a") as fh:
        if workers <= 1:
            results = map(extract_filing, tasks)
            for rows in results:
                for row in rows:
                    ledger[row["ledger_key"]] = row
                    fh.write(json.dumps(row) + "\n")
                fh.flush(); done += 1
        else:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(extract_filing, t) for t in tasks]
                for fut in as_completed(futs):
                    for row in fut.result():
                        ledger[row["ledger_key"]] = row
                        fh.write(json.dumps(row) + "\n")
                    fh.flush(); done += 1
    elapsed = round(time.monotonic() - t0, 1)

    sample_keys = {P._ledger_key(f["accession"], label)
                   for f in sample for label in P.SECTION_LABELS.values()}
    rows = [ledger[k] for k in sorted(sample_keys) if k in ledger]
    quarantine = [r for r in rows if r["status"] == "quarantined"]
    (out / "quarantine.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in quarantine))
    (out / "fetch_queue.json").write_text(json.dumps(queue, indent=2))
    report = P.validation_report(sample, rows, queue, rejected, sample_n)
    report["scale"] = {
        "universe_unique_accessions": len(filings),
        "manifest_rejected_duplicate_or_invalid": len(rejected),
        "sample_tickers": len({f["ticker"] for f in sample}),
        "sample_sectors": len({f.get("sector") for f in sample
                               if f.get("sector")}),
        "filings_already_in_ledger": already,
        "filings_extracted_this_run": done,
        "workers": workers,
        "extract_elapsed_seconds": elapsed,
        "filings_per_minute_this_run": (
            round(done / elapsed * 60, 1) if elapsed and done else None),
        "ledger_rows_total": len(ledger),
        "chunk_complete": len(queue) == 0 and len(rows) == 2 * len(sample),
    }
    (out / "report.json").write_text(json.dumps(report, indent=2))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--filings", required=True)
    ap.add_argument("--texts-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--sample", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit-new", type=int, default=None,
                    help="extract at most N new filings (chunking)")
    args = ap.parse_args(argv)
    report = run(args.filings, args.texts_dir, args.out_dir,
                 sample_n=args.sample, seed=args.seed,
                 workers=args.workers, limit_new=args.limit_new)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
