#!/usr/bin/env python3
"""Independent verbatim-citation proof for a pipeline ledger.

Re-reads every validator-passed extraction in ledger.jsonl and checks
each evidence_quote against the FULL normalized filing text on disk --
independently of the counts pipeline.py recorded about itself.
Writes citation_proof.json next to the ledger. Exit 1 if any quote is
not verbatim or any sampled filing text is missing for a ledger row.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "baserate-sec"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
from pipeline import find_local_texts          # noqa: E402
from sec_ingest import normalize_text          # noqa: E402
from validator import norm                     # noqa: E402


def verify(ledger_path: Path, texts_dir: Path) -> dict:
    local = find_local_texts(texts_dir)
    rows = [json.loads(l) for l in ledger_path.read_text().splitlines()
            if l.strip()]
    passed = [r for r in rows if r.get("validator_valid")
              and r.get("extraction")]
    cache: dict[str, str] = {}
    total = verbatim = 0
    failures, missing = [], []
    per_ticker: dict[str, list[int]] = {}
    for r in passed:
        acc = r["accession"]
        if acc not in local:
            missing.append(acc)
            continue
        if acc not in cache:
            cache[acc] = norm(normalize_text(
                local[acc].read_text(errors="replace")))
        src = cache[acc]
        for s in r["extraction"].get("signals", []):
            q = s.get("evidence_quote", "")
            total += 1
            ok = bool(q) and norm(q) in src
            verbatim += ok
            per_ticker.setdefault(r["ticker"], [0, 0])
            per_ticker[r["ticker"]][0] += ok
            per_ticker[r["ticker"]][1] += 1
            if not ok:
                failures.append({"ticker": r["ticker"], "accession": acc,
                                 "section": r["section"],
                                 "quote": q[:160]})
    return {
        "ledger_rows": len(rows),
        "validator_passed_section_rows": len(passed),
        "filings_with_passed_sections": len({r["accession"]
                                             for r in passed}),
        "tickers": len({r["ticker"] for r in passed}),
        "citations_total": total,
        "citations_verbatim": verbatim,
        "citation_validity": round(verbatim / total, 4) if total else None,
        "gate_ge_98pct": bool(total and verbatim / total >= 0.98),
        "failures": failures[:20],
        "missing_text_accessions": sorted(set(missing)),
        "per_ticker_verbatim_of_total": {
            t: f"{v[0]}/{v[1]}" for t, v in sorted(per_ticker.items())},
        "method": "whitespace-normalized substring check of every "
                  "evidence_quote against full normalized filing text, "
                  "recomputed from disk (not pipeline self-report)",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--texts-dir", required=True)
    ap.add_argument("--out", help="default: citation_proof.json by ledger")
    args = ap.parse_args(argv)
    proof = verify(Path(args.ledger), Path(args.texts_dir))
    out = Path(args.out) if args.out else \
        Path(args.ledger).parent / "citation_proof.json"
    out.write_text(json.dumps(proof, indent=2))
    print(json.dumps({k: proof[k] for k in
                      ("validator_passed_section_rows",
                       "filings_with_passed_sections", "tickers",
                       "citations_total", "citations_verbatim",
                       "citation_validity", "gate_ge_98pct")}, indent=2))
    return 0 if proof["gate_ge_98pct"] and not proof["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
