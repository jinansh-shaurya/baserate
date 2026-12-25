"""Phase 16: pre-registered scoring for the 60-filing label pack.

Frozen 25 Dec 2026 BEFORE any Nebius extraction output exists
(see SCORING_PREREGISTRATION.md; SPEC below is hashed into every
report so a silent rule change is detectable).

Rules (summary; the .md is the contract):
  * Stage A gate: Cohen's kappa (overall_uncertainty, n=20) >= 0.4
    releases Stage B. Below: adjudicate, fix guide, relabel 10 fresh.
  * Gold = adjudicated Stage A consensus (20) + Stage B single labels
    (40). Stage B cannot be adjudicated; disclosed in every report.
  * Model signals pooled across MD&A+Risk Factors sections (<=10/filing
    vs human <=5: over-extraction is penalised in precision, by design;
    a first-5 sensitivity is reported alongside, never instead).
  * Signal match = same canonical category OR quote token-Jaccard >= 0.5
    (agreement.match_signals, greedy best-first). Category aliases from
    the extraction validator map to canonical before matching.
  * Model overall_uncertainty derived by frozen rule: majority of
    wider/narrower signal effects; tie or none -> unchanged if any
    signals, else insufficient_evidence.
  * Precision/recall with Wilson 95% intervals; F1 with filing-cluster
    bootstrap 95% CI (seeded, 2000 resamples). n always reported.
  * Citation-validity gate >= 98% is separate (independent verbatim
    proof, verify_citations.py); ledger-reported counts shown only as
    a cross-check, never as the gate evidence.
  * Mock keyword extraction scored with identical code as the floor.
    Nebius F1 <= mock F1 is a finding, not a reason to move goalposts.

Usage:
  python3 scoring.py gate labels_jinansh_stageA.json labels_shaurya_stageA.json
  python3 scoring.py score --gold-a labels_gold_stageA.json \
      --gold-b labels_jinansh_stageB.json labels_shaurya_stageB.json \
      --ledger ../baserate-extraction/output_phase14/ledger.jsonl \
      --method mock_keyword_pipeline [--json report.json]
Stdlib only. No network, no billing.
"""
import argparse, hashlib, json, math, os, random, sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, os.path.join(HERE, "..", "baserate-groundtruth"),
           os.path.join(HERE, "..", "groundtruth")):
    if os.path.exists(os.path.join(_p, "agreement.py")):
        sys.path.insert(0, os.path.abspath(_p))
        break
import agreement  # noqa: E402

SPEC = {
    "spec_id": "baserate-label60-scoring", "version": 1,
    "frozen": "2026-12-25",
    "kappa_gate": 0.4, "kappa_n": 20,
    "citation_gate": 0.98,
    "match_rule": "same canonical category OR quote token-Jaccard >= 0.5, "
                  "greedy best-first (agreement.match_signals)",
    "model_signal_pooling": "all sections pooled (<=10/filing); "
                            "first-5 sensitivity reported alongside",
    "model_overall_rule": "majority wider/narrower; tie/none -> unchanged "
                          "if signals else insufficient_evidence",
    "intervals": "Wilson 95% for precision/recall; filing-cluster "
                 "bootstrap 95% CI for F1, 2000 resamples, seed 16",
    "gold": "adjudicated Stage A (20) + Stage B single labels (40)",
    "floor": "mock keyword extraction, identical code path",
}
SPEC_SHA256 = hashlib.sha256(
    json.dumps(SPEC, sort_keys=True).encode()).hexdigest()

CATEGORY_ALIASES = {"supply_constraints": "supply_chain",
                    "liquidity_debt": "liquidity",
                    "legal_regulatory": "regulation", "macro": "other"}
CANONICAL = agreement.CATEGORIES


def canonical_category(c):
    c = CATEGORY_ALIASES.get(c, c)
    return c if c in CANONICAL else "other"


def wilson(k, n, z=1.959964):
    """Wilson score interval for k/n. (None, None) if n=0."""
    if n == 0:
        return (None, None)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def stage_a_gate(data_a, data_b):
    """Kappa gate on the 20-filing double-labelled core."""
    for name, d in (("a", data_a), ("b", data_b)):
        errs = agreement.validate_labels(d)
        if errs:
            raise ValueError(f"sheet {name} invalid: {errs}")
    acc_a = {f["accession"] for f in data_a["filings"]}
    acc_b = {f["accession"] for f in data_b["filings"]}
    if acc_a != acc_b:
        raise ValueError("Stage A sheets must cover identical accessions")
    labelled = [f for f in data_a["filings"] + data_b["filings"]
                if f.get("minutes_spent") is not None]
    if len(labelled) < 2 * len(acc_a):
        raise ValueError("Stage A sheets look unlabelled "
                         "(minutes_spent missing); gate not run")
    r = agreement.agreement(data_a, data_b)
    kappa = r["overall_uncertainty"]["cohen_kappa"]
    return {"spec_sha256": SPEC_SHA256, "n": r["filings_common"],
            "cohen_kappa": kappa, "kappa_gate": SPEC["kappa_gate"],
            "gate_pass": kappa is not None and kappa >= SPEC["kappa_gate"],
            "exact_agreement": r["overall_uncertainty"]["exact_agreement"],
            "signal_f1": r["signals"]["f1"],
            "decision": ("RELEASE_STAGE_B" if kappa is not None
                         and kappa >= SPEC["kappa_gate"] else
                         "STOP: adjudicate, fix guide, relabel 10 fresh "
                         "filings before Stage B"),
            "agreement": r}


def assemble_gold(gold_a, stage_b_sheets, manifest):
    """Gold = adjudicated A + single-labelled B, checked vs manifest."""
    want_a = {f["accession"] for f in manifest["filings"]
              if f["stage"] == "A"}
    want_b = {f["accession"]: f["assigned_labeller"]
              for f in manifest["filings"] if f["stage"] == "B"}
    gold = {}
    errs = agreement.validate_labels(gold_a)
    if errs:
        raise ValueError(f"gold Stage A invalid: {errs}")
    got_a = {f["accession"] for f in gold_a["filings"]}
    if got_a != want_a:
        raise ValueError(f"gold Stage A accessions != manifest core "
                         f"(missing {sorted(want_a - got_a)}, "
                         f"extra {sorted(got_a - want_a)})")
    for f in gold_a["filings"]:
        gold[f["accession"]] = {**f, "gold_source": "stageA_adjudicated"}
    for sheet_data in stage_b_sheets:
        errs = agreement.validate_labels(sheet_data)
        if errs:
            raise ValueError(f"Stage B sheet invalid: {errs}")
        for f in sheet_data["filings"]:
            acc = f["accession"]
            if acc not in want_b:
                raise ValueError(f"Stage B accession {acc} not in manifest")
            if want_b[acc] != sheet_data["labeller"]:
                raise ValueError(f"{acc} assigned to {want_b[acc]}, "
                                 f"sheet is {sheet_data['labeller']}")
            if acc in gold:
                raise ValueError(f"duplicate gold accession {acc}")
            gold[acc] = {**f, "gold_source":
                         f"stageB_single_{sheet_data['labeller']}"}
    missing = set(want_b) - set(gold)
    if missing:
        raise ValueError(f"Stage B gold incomplete, missing {sorted(missing)}")
    return gold


def model_signals_by_accession(ledger_rows, method, cap=None):
    """Pool extraction signals per accession for one method.

    Rows with extraction=None (section_missing) contribute no signals;
    insufficient_evidence rows likewise. That is scored, not hidden:
    a missing section can only hurt recall."""
    by_acc = defaultdict(list)
    citations = Counter()
    for r in ledger_rows:
        if r.get("extraction_method") != method:
            continue
        citations["total"] += r.get("citations_total") or 0
        citations["verbatim"] += r.get("citations_verbatim") or 0
        ext = r.get("extraction") or {}
        for s in ext.get("signals", []):
            by_acc[r["accession"]].append({
                "category": canonical_category(s.get("category")),
                "change_vs_prior": s.get("change_vs_prior"),
                "uncertainty_effect": s.get("uncertainty_effect"),
                "section": s.get("section"),
                "evidence_quote": s.get("evidence_quote", ""),
                "summary": s.get("summary", "")})
    if cap:
        by_acc = {a: sigs[:cap] for a, sigs in by_acc.items()}
    return dict(by_acc), citations


def derive_overall(signals):
    wider = sum(1 for s in signals if s["uncertainty_effect"] == "wider")
    narrower = sum(1 for s in signals
                   if s["uncertainty_effect"] == "narrower")
    if wider > narrower:
        return "wider"
    if narrower > wider:
        return "narrower"
    return "unchanged" if signals else "insufficient_evidence"


def _score_counts(gold, model_by_acc):
    per_filing = []
    for acc in sorted(gold):
        g = gold[acc].get("signals") or []
        m = model_by_acc.get(acc, [])
        matched = len(agreement.match_signals(m, g))
        per_filing.append({"accession": acc, "gold": len(g),
                           "model": len(m), "matched": matched,
                           "gold_source": gold[acc].get("gold_source")})
    return per_filing


def _prf(per_filing):
    matched = sum(f["matched"] for f in per_filing)
    model_n = sum(f["model"] for f in per_filing)
    gold_n = sum(f["gold"] for f in per_filing)
    prec = matched / model_n if model_n else None
    rec = matched / gold_n if gold_n else None
    f1 = (2 * prec * rec / (prec + rec)) if prec and rec else \
        (0.0 if (model_n or gold_n) else None)
    return matched, model_n, gold_n, prec, rec, f1


def bootstrap_f1_ci(per_filing, resamples=2000, seed=16):
    if not per_filing:
        return (None, None)
    rng = random.Random(seed)
    vals = []
    for _ in range(resamples):
        sample = [per_filing[rng.randrange(len(per_filing))]
                  for _ in per_filing]
        *_, f1 = _prf(sample)
        if f1 is not None:
            vals.append(f1)
    vals.sort()
    return (vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals)) - 1])


def score_model(gold, ledger_rows, method):
    model_by_acc, citations = model_signals_by_accession(ledger_rows, method)
    per_filing = _score_counts(gold, model_by_acc)
    matched, model_n, gold_n, prec, rec, f1 = _prf(per_filing)
    cap_by_acc, _ = model_signals_by_accession(ledger_rows, method, cap=5)
    *_, prec5, rec5, f1_5 = _prf(_score_counts(gold, cap_by_acc))
    overall_pairs = [(derive_overall(model_by_acc.get(acc, [])),
                      gold[acc]["overall_uncertainty"])
                     for acc in sorted(gold)]
    by_source = {}
    for src in sorted({f["gold_source"] for f in per_filing}):
        sub = [f for f in per_filing if f["gold_source"] == src]
        m_, mn_, gn_, p_, r_, f_ = _prf(sub)
        by_source[src] = {"filings": len(sub), "matched": m_,
                          "model_signals": mn_, "gold_signals": gn_,
                          "precision": p_, "recall": r_, "f1": f_}
    cit_rate = (citations["verbatim"] / citations["total"]
                if citations["total"] else None)
    return {
        "spec_sha256": SPEC_SHA256, "method": method,
        "filings_scored": len(gold),
        "gold_signals": gold_n, "model_signals": model_n,
        "matched": matched,
        "precision": prec, "precision_wilson95": wilson(matched, model_n),
        "recall": rec, "recall_wilson95": wilson(matched, gold_n),
        "f1": f1, "f1_bootstrap95": bootstrap_f1_ci(per_filing),
        "sensitivity_first5": {"precision": prec5, "recall": rec5,
                               "f1": f1_5},
        "overall_uncertainty": {
            "exact_agreement": sum(1 for a, b in overall_pairs if a == b)
                               / len(overall_pairs),
            "cohen_kappa_model_vs_gold": agreement.cohen_kappa(
                [(b, a) for a, b in overall_pairs]),
            "n": len(overall_pairs)},
        "by_gold_source": by_source,
        "citations_ledger_reported": {
            "verbatim": citations["verbatim"], "total": citations["total"],
            "rate": cit_rate, "gate": SPEC["citation_gate"],
            "note": "cross-check only; gate evidence is the independent "
                    "verify_citations.py proof on the same output"},
        "disclosure": "Stage B gold is single-labelled (not adjudicated); "
                      "report human-human kappa (Stage A, n=20) alongside "
                      "every model-vs-gold number; survivorship bias "
                      "unchanged (current constituents).",
        "per_filing": per_filing,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gate")
    g.add_argument("sheet_a"); g.add_argument("sheet_b")
    g.add_argument("--json")
    s = sub.add_parser("score")
    s.add_argument("--gold-a", required=True)
    s.add_argument("--gold-b", nargs=2, required=True)
    s.add_argument("--ledger", required=True)
    s.add_argument("--method", required=True)
    s.add_argument("--manifest",
                   default=os.path.join(HERE, "pack60_manifest.json"))
    s.add_argument("--json")
    args = ap.parse_args(argv)
    if args.cmd == "gate":
        result = stage_a_gate(json.load(open(args.sheet_a)),
                              json.load(open(args.sheet_b)))
    else:
        gold = assemble_gold(
            json.load(open(args.gold_a)),
            [json.load(open(p)) for p in args.gold_b],
            json.load(open(args.manifest)))
        rows = [json.loads(l) for l in open(args.ledger) if l.strip()]
        result = score_model(gold, rows, args.method)
    if args.json:
        json.dump(result, open(args.json, "w"), indent=2, default=str)
        print(f"wrote {args.json}")
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
