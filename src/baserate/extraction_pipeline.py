"""BaseRate extraction pipeline toward 500-filing validation.

Mock/local only by default: no Nebius spend, no card, no network.
Connects the pieces that existed separately:

  filings.jsonl (baserate-data) -> stratified 500-filing validation sample
  -> local filing text -> MD&A / Risk Factors sections (baserate-sec)
  -> targeted excerpt, tiered token caps (historical <=3k, latest <=12k)
  -> mock keyword extraction (baserate-nebius stub, validator-shaped)
  -> validator gate against the FULL stripped filing text
  -> resumable ledger + quarantine + validation report with cost
     extrapolation to 500 and to the full historical corpus.

Honesty rules:
- extraction_method is always recorded ("mock_keyword_pipeline" here);
  mock output is plumbing validation, never Nebius extraction and never
  evidence that signals predict anything.
- Filings whose text is not on disk are NOT silently dropped: they land
  in the fetch queue (EDGAR URL + priority order) and the report shows
  text coverage as x/500. Fetching stays a separate, rate-limited step.
- Validator failures are quarantined with their errors, never repaired
  by inventing text and never shipped.
- Point-in-time: a filing needs available_at (EDGAR acceptance); rows
  without it are rejected from the sample, period-end is never used.

Stdlib only. Works in the standalone layout (sibling baserate-* dirs)
and in baserate-repo (baserate package).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "baserate-nebius", HERE.parent / "baserate-sec",
           HERE.parent / "baserate-repo" / "src"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

try:  # repo package layout
    from baserate.validator import validate, norm
    from baserate.nebius_client import (ExtractionRequest, NebiusClient,
                                        NebiusConfig, TIER_INPUT_TOKEN_CAPS,
                                        estimate_tokens)
    from baserate.sec_ingest import (classify_missing_section, extract_sections,
                                    normalize_text)
except ImportError:  # standalone sibling layout
    from validator import validate, norm  # type: ignore
    from nebius_client import (ExtractionRequest, NebiusClient,  # type: ignore
                               NebiusConfig, TIER_INPUT_TOKEN_CAPS,
                               estimate_tokens)
    from sec_ingest import (classify_missing_section, extract_sections,  # type: ignore
                         normalize_text)

EXTRACTION_METHOD = "mock_keyword_pipeline"
SECTION_LABELS = {"mdna": "MD&A", "risk_factors": "Risk Factors"}
# Sentence-scoring keywords: same families as the mock extractor, so the
# targeted excerpt keeps the sentences extraction can actually cite.
_KEYWORDS = ("supply constraint", "supply chain", "shortage", "shipment",
             "guidance", "outlook", "expects", "forecast", "demand",
             "orders", "backlog", "margin", "pricing pressure",
             "cost increase", "liquidity", "debt", "covenant", "cash flow",
             "regulation", "regulatory", "compliance", "litigation",
             "lawsuit", "legal proceeding", "competition", "competitive",
             "uncertain", "uncertainty", "risk", "volatile", "decline",
             "adverse", "increase", "decrease")


# --- filings manifest -------------------------------------------------------

def load_filings(path: str | Path) -> tuple[list[dict], list[dict]]:
    """Load filings.jsonl. Returns (usable, rejected-with-reason).

    Dedupe by accession (first wins); require ticker/accession/form and
    available_at (point-in-time acceptance, never period-end).
    """
    usable, rejected, seen = [], [], set()
    for line in Path(path).read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        acc = row.get("accession") or row.get("accession_number")
        if not acc or not row.get("ticker") or not row.get("form"):
            rejected.append({**row, "reject_reason": "missing ticker/accession/form"})
            continue
        if acc in seen:
            rejected.append({**row, "reject_reason": "duplicate accession"})
            continue
        if not row.get("available_at"):
            rejected.append({**row, "reject_reason": "no available_at (point-in-time)"})
            continue
        seen.add(acc)
        usable.append({**row, "accession": acc})
    usable.sort(key=lambda r: (r["ticker"], r["available_at"]), reverse=False)
    return usable, rejected


def assign_tiers(filings: list[dict]) -> list[dict]:
    """Latest filing per ticker gets the rich tier; the rest historical."""
    latest: dict[str, str] = {}
    for f in filings:  # sorted by available_at within ticker
        latest[f["ticker"]] = f["accession"]
    return [{**f, "tier": "latest" if latest[f["ticker"]] == f["accession"]
             else "historical"} for f in filings]


def stratified_sample(filings: list[dict], n: int = 500,
                      seed: int = 7) -> list[dict]:
    """Deterministic representative sample for the 500-filing validation.

    Allocation is proportional to manifest size across (filing-year,
    base-form) strata (largest-remainder; amendments count with their
    base form), so no era or form dominates. Within a stratum, picks
    round-robin across tickers (seeded order), so no prolific filer
    dominates either; sector balance follows from the sector-stratified
    ticker selection upstream. The returned order interleaves strata,
    so any fetched prefix (chunk) is itself representative.

    Phase-14 fix: the previous round-robin over sorted
    (year, form, ticker) keys filled a 500 sample from the earliest
    years only once the manifest grew past ~500 strata (2016-2019
    bias on the 2,667-filing manifest) -- invisible at 132 filings.

    If fewer than n filings exist, returns all of them (the shortfall
    is the caller's to report, never padded with duplicates).
    """
    if n >= len(filings):
        return list(filings)
    strata: dict[tuple, list[dict]] = defaultdict(list)
    for f in filings:
        year = str(f.get("filing_date") or f["available_at"])[:4]
        base_form = f["form"].removesuffix("/A")
        strata[(year, base_form)].append(f)
    # Proportional allocation, largest remainder, capped per stratum.
    total = len(filings)
    quotas = {k: n * len(v) / total for k, v in strata.items()}
    alloc = {k: min(int(q), len(strata[k])) for k, q in quotas.items()}
    leftover = n - sum(alloc.values())
    by_remainder = sorted(strata,
                          key=lambda k: (-(quotas[k] - int(quotas[k])), k))
    while leftover > 0:
        progressed = False
        for k in by_remainder:
            if leftover == 0:
                break
            if alloc[k] < len(strata[k]):
                alloc[k] += 1
                leftover -= 1
                progressed = True
        if not progressed:
            break
    # Within stratum: pick from the least-sampled ticker so far
    # (seeded tie-break), so ticker balance holds globally, not just
    # inside one stratum -- important when a stratum's allocation is
    # smaller than its ticker count.
    rng = random.Random(f"{seed}:tickers")
    all_tickers = sorted({f["ticker"] for f in filings})
    rng.shuffle(all_tickers)
    rank = {t: i for i, t in enumerate(all_tickers)}
    ticker_counts: Counter = Counter()
    picks: dict[tuple, list[dict]] = {}
    for key in sorted(strata):
        rng = random.Random(f"{seed}:{key}")
        by_ticker: dict[str, list[dict]] = defaultdict(list)
        for r in strata[key]:
            by_ticker[r["ticker"]].append(r)
        for t in by_ticker:
            rng.shuffle(by_ticker[t])
        chosen = []
        while len(chosen) < alloc[key]:
            candidates = [t for t in by_ticker if by_ticker[t]]
            if not candidates:
                break
            t = min(candidates, key=lambda t: (ticker_counts[t], rank[t]))
            chosen.append(by_ticker[t].pop())
            ticker_counts[t] += 1
        picks[key] = chosen
    # Interleave strata so prefixes are representative chunks.
    rng = random.Random(f"{seed}:interleave")
    keys = sorted(picks)
    rng.shuffle(keys)
    sample, idx = [], 0
    while len(sample) < n:
        progressed = False
        for k in keys:
            if len(sample) >= n:
                break
            if idx < len(picks[k]):
                sample.append(picks[k][idx])
                progressed = True
        if not progressed:
            break
        idx += 1
    return sample


# --- targeted excerpting ----------------------------------------------------

def _sentences(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text or "").strip()
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", flat)
            if len(s.split()) >= 5]


def targeted_excerpt(section_text: str, tier: str = "historical") -> dict:
    """Pick keyword-bearing sentences up to the tier token cap.

    Historical filings are capped at <=3k input tokens (phase-3 cost
    model); sending a whole MD&A would be rejected_oversize by the
    Nebius stub and would blow the credit envelope at scale. Sentences
    are kept verbatim and in original order, so every quote the
    extractor cites still validates against the full filing text.
    Lead sentences are kept for context even without keywords.
    """
    cap = TIER_INPUT_TOKEN_CAPS[tier]
    # Short sections (the typical 10-Q Risk Factors "no material changes"
    # update is ~50 tokens) go whole and verbatim: keyword sentence
    # picking could drop the one sentence that is the entire content,
    # and there is no cost saving to protect at this size.
    if estimate_tokens(section_text) <= cap and len(section_text) <= 4000:
        excerpt = re.sub(r"\s+", " ", section_text).strip()
        return {"excerpt": excerpt,
                "estimated_tokens": estimate_tokens(excerpt),
                "cap_tokens": cap,
                "sentences_kept": len(_sentences(section_text)),
                "sentences_total": len(_sentences(section_text)),
                "truncated": False, "whole_section": True}
    sents = _sentences(section_text)
    scored = []
    for i, s in enumerate(sents):
        low = s.lower()
        hits = sum(1 for w in _KEYWORDS if w in low)
        scored.append((i, s, hits))
    # Rank: keyword hits first, earlier position breaks ties; always
    # consider the first 3 sentences (section lead/context).
    ranked = sorted(scored, key=lambda t: (-t[2], t[0]))
    chosen: dict[int, str] = {}
    used = 0
    for i, s, hits in ranked:
        if hits == 0 and i >= 3:
            continue
        cost = estimate_tokens(s)
        if used + cost > cap:
            continue
        chosen[i] = s; used += cost
    # estimate_tokens is not additive across the join (per-sentence
    # rounding), so a selection that fits sentence-by-sentence can
    # land 1-2 tokens over cap joined (phase 21: 4 rejected_oversize
    # at 3001-3002 vs the 3000 cap). Trim lowest-ranked sentences
    # until the joined excerpt itself fits; the cap is unchanged.
    rank_of = {t[0]: n for n, t in enumerate(ranked)}
    while chosen and estimate_tokens(
            " ".join(chosen[i] for i in sorted(chosen))) > cap:
        del chosen[max(chosen, key=lambda i: rank_of[i])]
    excerpt = " ".join(chosen[i] for i in sorted(chosen))
    return {"excerpt": excerpt, "estimated_tokens": estimate_tokens(excerpt),
            "cap_tokens": cap, "sentences_kept": len(chosen),
            "sentences_total": len(sents),
            "truncated": len(chosen) < len(sents), "whole_section": False}


# --- local texts / fetch queue ----------------------------------------------

def find_local_texts(texts_dir: str | Path) -> dict[str, Path]:
    """Map accession -> local filing file, scanning a directory.

    Accepts pilot naming (nvda_0001045810-26-000101.htm) and bare
    accession naming (0001045810-26-000101.htm/.txt).
    """
    out: dict[str, Path] = {}
    d = Path(texts_dir)
    if not d.is_dir():
        return out
    for p in sorted(d.iterdir()):
        m = re.search(r"\d{10}-\d{2}-\d{6}", p.name)
        if m and p.suffix.lower() in (".htm", ".html", ".txt"):
            out.setdefault(m.group(0), p)
    return out


def fetch_queue(sample: list[dict], local: dict[str, Path],
                sec_requests_per_sec: float = 5.0) -> list[dict]:
    """Prioritised list of sample filings whose text is not on disk.

    Order = stratified-sample order (representative first). No network
    here: fetching must use an identifying User-Agent and SEC fair-access
    rate limits, and stays a deliberate separate step.
    """
    queue = []
    for i, f in enumerate(sample):
        if f["accession"] in local:
            continue
        queue.append({"priority": i, "ticker": f["ticker"],
                      "accession": f["accession"], "form": f["form"],
                      "filing_date": f.get("filing_date"),
                      "tier": f.get("tier", "historical"),
                      "url": f.get("url")})
    return queue


# --- insufficient-evidence taxonomy -----------------------------------------
#
# Phase 14: 211/1000 rows were insufficient_evidence, 206 of them Risk
# Factors. That is mostly *real filing content*, not extractor failure:
# a 10-Q Risk Factors section that says "no material changes" contains
# no keyword signal to cite, and inventing one would be fabrication.
# Classify the reason so downstream (analogues / gate) can treat a
# no-material-change quarter as a genuine no-change observation instead
# of missing data, and so the ok-rate denominator is honest.

_NO_MATERIAL_CHANGE = re.compile(
    r"no (material|significant|substantial) (changes|updates|new risk)|"
    r"not (materially )?changed|no changes (to|in) (the |our )?risk|"
    r"remain(s|ed)? (materially )?unchanged", re.IGNORECASE)
_INCORPORATED = re.compile(
    r"incorporated by reference|information required by this item is "
    r"incorporated|can be found under|set forth under the caption",
    re.IGNORECASE)


def insufficient_reason(section_text: str) -> str:
    """Classify a section that yielded no citable keyword signal."""
    text = section_text or ""
    if _NO_MATERIAL_CHANGE.search(text):
        return "no_material_change"
    if _INCORPORATED.search(text):
        return "incorporated_by_reference"
    if len(text) < 600:
        return "short_section_no_keyword"
    return "no_keyword_match"


# --- batch run ---------------------------------------------------------------

def _ledger_key(accession: str, section: str) -> str:
    raw = f"{accession}|{section}|{EXTRACTION_METHOD}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def load_ledger(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            out[row["ledger_key"]] = row
    return out


def run_pipeline(filings_path, texts_dir, out_dir, sample_n: int = 500,
                 seed: int = 7, client: NebiusClient | None = None) -> dict:
    """Run mock extraction + validator gate over locally-available texts.

    Resumable: results already in out_dir/ledger.jsonl (same accession +
    section + method) are reused, never re-extracted. Returns the
    validation report dict and writes ledger.jsonl, quarantine.jsonl,
    fetch_queue.json and report.json under out_dir.
    """
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    filings, rejected = load_filings(filings_path)
    filings = assign_tiers(filings)
    sample = stratified_sample(filings, n=sample_n, seed=seed)
    local = find_local_texts(texts_dir)
    queue = fetch_queue(sample, local)
    client = client or NebiusClient(NebiusConfig.from_env({}))  # mock
    assert client.config.mode == "mock", "pipeline is mock/local only"

    ledger_path = out / "ledger.jsonl"
    ledger = load_ledger(ledger_path)
    new_rows: list[dict] = []

    for f in sample:
        path = local.get(f["accession"])
        if path is None:
            continue
        raw = path.read_text(errors="replace")
        full_text = normalize_text(raw)
        sections = extract_sections(raw)
        for name, label in SECTION_LABELS.items():
            key = _ledger_key(f["accession"], label)
            if key in ledger:
                continue
            sec = sections.get(name)
            if not sec:
                # Distinguish extractor failure (heading present, body
                # unparsed) from a section the filing genuinely does
                # not contain (10-Q omitting Item 1A, partial
                # amendment). Only the former is section_missing.
                reason = classify_missing_section(raw, name, f.get("form"))
                row = {"ledger_key": key, "ticker": f["ticker"],
                       "accession": f["accession"], "section": label,
                       "tier": f["tier"],
                       "status": ("section_missing"
                                  if reason == "heading_unparsed"
                                  else "section_absent"),
                       "missing_reason": reason,
                       "extraction_method": EXTRACTION_METHOD}
                ledger[key] = row; new_rows.append(row); continue
            ex = targeted_excerpt(sec["text"], tier=f["tier"])
            req = ExtractionRequest(
                ticker=f["ticker"], accession_number=f["accession"],
                filing_type=f["form"], filed_at=f["available_at"],
                excerpt=ex["excerpt"], section=label, tier=f["tier"],
                period_end=f.get("report_date"))
            result = client.extract_one(req)
            row = {"ledger_key": key, "ticker": f["ticker"],
                   "accession": f["accession"], "section": label,
                   "tier": f["tier"], "status": result.status,
                   "extraction_method": EXTRACTION_METHOD,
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
                # Gate against the FULL filing text, not the excerpt:
                # a quote that only exists in our excerpting is a bug.
                gate = validate(result.extraction, full_text)
                row["validator_valid"] = gate["valid"]
                row["validator_errors"] = gate["errors"]
                row["validator_warnings"] = gate["warnings"]
                row["signal_count"] = gate.get("signal_count", 0)
                row["categories"] = [s["category"] for s in
                                     result.extraction.get("signals", [])]
                # Citation validity, counted per signal independently of
                # the gate so the >=98% target is measurable.
                src = norm(full_text)
                quotes = [s.get("evidence_quote", "") for s in
                          result.extraction.get("signals", [])]
                row["citations_total"] = len(quotes)
                row["citations_verbatim"] = sum(
                    1 for q in quotes if q and norm(q) in src)
                if gate["valid"]:
                    row["extraction"] = result.extraction
                else:
                    row["status"] = "quarantined"
            if row["status"] == "insufficient_evidence":
                reason = insufficient_reason(sec["text"])
                row["insufficient_reason"] = reason
                # A no-material-change quarter is a real no-change
                # observation for analogues, not missing data.
                row["usable_as_no_change"] = reason == "no_material_change"
            ledger[key] = row; new_rows.append(row)

    if new_rows:
        with ledger_path.open("a") as fh:
            for row in new_rows:
                fh.write(json.dumps(row) + "\n")
    sample_keys = {_ledger_key(f["accession"], label)
                   for f in sample for label in SECTION_LABELS.values()}
    rows = [ledger[k] for k in sorted(sample_keys) if k in ledger]
    quarantine = [r for r in rows if r["status"] == "quarantined"]
    (out / "quarantine.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in quarantine))
    (out / "fetch_queue.json").write_text(json.dumps(queue, indent=2))
    report = validation_report(sample, rows, queue, rejected, sample_n)
    (out / "report.json").write_text(json.dumps(report, indent=2))
    return report


def validation_report(sample, rows, queue, rejected, sample_n) -> dict:
    extracted = [r for r in rows if "validator_valid" in r]
    passed = [r for r in extracted if r["validator_valid"]]
    cit_total = sum(r.get("citations_total", 0) for r in extracted)
    cit_ok = sum(r.get("citations_verbatim", 0) for r in extracted)
    cats = Counter(c for r in passed for c in r.get("categories", []))
    # Extrapolate from historical-tier rows only: latest-tier excerpts
    # (<=12k tokens) would skew the 500 / full-corpus estimate upward.
    hist = [r["estimated_cost_usd"] for r in extracted
            if r.get("tier") == "historical"]
    costs = hist or [r["estimated_cost_usd"] for r in extracted]
    mean_cost = round(sum(costs) / len(costs), 6) if costs else None
    # Extrapolation is per section-extraction; a filing = up to 2 sections.
    per_filing = round(mean_cost * 2, 6) if mean_cost is not None else None
    return {
        "extraction_method": EXTRACTION_METHOD,
        "mock_only_no_nebius_spend": True,
        "target_sample": sample_n,
        "sample_filings": len(sample),
        "sample_shortfall": max(0, sample_n - len(sample)),
        "manifest_rejected_rows": len(rejected),
        "texts_on_disk": len(sample) - len(queue),
        "fetch_queue_filings": len(queue),
        "fetch_eta_seconds_at_5rps": round(len(queue) / 5.0, 1),
        "section_rows": len(rows),
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "missing_reason_counts": dict(Counter(
            r["missing_reason"] for r in rows if r.get("missing_reason"))),
        "insufficient_reason_counts": dict(Counter(
            r["insufficient_reason"] for r in rows
            if r.get("insufficient_reason"))),
        "usable_as_no_change_rows": sum(
            1 for r in rows if r.get("usable_as_no_change")),
        # Ok-rate among sections actually present in the filing:
        # section_absent rows are not extractor failures.
        "ok_rate_present_sections": (
            round(sum(1 for r in rows if r["status"] == "ok")
                  / max(1, sum(1 for r in rows
                               if r["status"] != "section_absent")), 4)),
        "filings_with_ok_section": len({
            r["accession"] for r in rows if r["status"] == "ok"}),
        "validator_pass_rate": (round(len(passed) / len(extracted), 4)
                                if extracted else None),
        "citation_validity": (round(cit_ok / cit_total, 4)
                              if cit_total else None),
        "citations_verbatim": cit_ok, "citations_total": cit_total,
        "signals_total": sum(r.get("signal_count", 0) for r in passed),
        "category_distribution": dict(cats.most_common()),
        "excerpt_tokens_max": max((r.get("excerpt_tokens", 0) for r in rows),
                                  default=0),
        "historical_excerpt_tokens_max": max(
            (r.get("excerpt_tokens", 0) for r in rows
             if r.get("tier") == "historical"), default=0),
        "historical_cap_tokens": TIER_INPUT_TOKEN_CAPS["historical"],
        "mean_estimated_cost_per_section_usd": mean_cost,
        "cost_basis": "historical_tier" if hist else "latest_only_fallback_upper_bound",
        "extrapolated_cost_500_filings_usd": (round(per_filing * 500, 2)
                                              if per_filing else None),
        "extrapolated_cost_31525_filings_usd": (round(per_filing * 31525, 2)
                                                if per_filing else None),
        "gates": {
            "citation_validity_ge_98pct": bool(cit_total and cit_ok / cit_total >= 0.98),
            "validator_pass_rate_ge_95pct": bool(extracted and len(passed) / len(extracted) >= 0.95),
            "texts_cover_full_sample": len(queue) == 0 and len(sample) >= sample_n,
        },
        "next_step": ("fetch queue texts (SEC fair access, identifying UA), "
                      "then rerun; ledger resumes without re-extracting"
                      if queue else "sample complete; human-label pack next"),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--filings", required=True, help="filings.jsonl manifest")
    ap.add_argument("--texts-dir", required=True, help="dir of local filing .htm/.txt")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--sample", type=int, default=500)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)
    report = run_pipeline(args.filings, args.texts_dir, args.out_dir,
                          sample_n=args.sample, seed=args.seed)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
