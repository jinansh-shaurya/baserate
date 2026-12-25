"""BaseRate ground-truth labelling: validation + inter-labeller agreement.

Two humans (Jinansh, Shaurya) independently label the SAME filings, blind
to each other and to any model extraction. This script:
  1. validates each label file against schema.json rules (no deps),
  2. computes agreement: overall_uncertainty exact agreement + Cohen's
     kappa, per-filing category-set Jaccard, signal matching
     (same category, or evidence-quote token Jaccard >= 0.5; greedy
     best-first) with symmetric precision/recall/F1, and field agreement
     (change_vs_prior, uncertainty_effect, section) on matched signals,
  3. lists every disagreement for the adjudication call.

Usage:
  python3 agreement.py labels_jinansh.json labels_shaurya.json [--json out.json]
  python3 agreement.py --validate labels_jinansh.json
Exit 0 = both files valid (agreement may still be low); 1 = invalid input.
Stdlib only. No network, no billing.
"""
import json, re, sys
from collections import Counter

CATEGORIES = {"guidance","demand","margins","liquidity","supply_chain","regulation",
              "litigation","competition","capital_allocation","other"}
CHANGE = {"new","increased","decreased","unchanged","removed","unclear"}
UNCERTAINTY = {"wider","narrower","unchanged","unclear"}
OVERALL = {"wider","narrower","unchanged","insufficient_evidence"}
SECTIONS = {"MD&A","Risk Factors"}
BANNED = re.compile(r"\b(buy|sell|hold|bullish|bearish|price target|guaranteed|"
                    r"will rise|will fall|recommend|outperform|underperform)\b", re.I)
MAX_SIGNALS = 5

def validate_labels(data):
    """Return list of error strings (empty = valid). Mirrors schema.json."""
    errs = []
    if not isinstance(data, dict):
        return ["top level is not an object"]
    for f in ("labeller", "pack_id", "labelled_at", "filings"):
        if not data.get(f):
            errs.append(f"missing required field: {f}")
    filings = data.get("filings") or []
    if not isinstance(filings, list) or not filings:
        return errs + ["filings must be a non-empty list"]
    seen = set()
    for i, fl in enumerate(filings):
        p = f"filings[{i}]"
        if not isinstance(fl, dict):
            errs.append(f"{p} is not an object"); continue
        acc = fl.get("accession")
        if not acc:
            errs.append(f"{p} missing accession")
        elif acc in seen:
            errs.append(f"{p} duplicate accession {acc}")
        seen.add(acc)
        for f in ("ticker", "form", "filed_at"):
            if not fl.get(f):
                errs.append(f"{p} missing {f}")
        if fl.get("overall_uncertainty") not in OVERALL:
            errs.append(f"{p} overall_uncertainty not in {sorted(OVERALL)}")
        mins = fl.get("minutes_spent")
        if mins is not None and (not isinstance(mins, (int, float)) or mins < 0):
            errs.append(f"{p} minutes_spent must be a non-negative number")
        sigs = fl.get("signals")
        if not isinstance(sigs, list):
            errs.append(f"{p} signals must be a list"); continue
        if len(sigs) > MAX_SIGNALS:
            errs.append(f"{p} too many signals: {len(sigs)} > {MAX_SIGNALS}")
        if not sigs and fl.get("overall_uncertainty") != "insufficient_evidence":
            errs.append(f"{p} no signals but overall_uncertainty != insufficient_evidence")
        if sigs and fl.get("overall_uncertainty") == "insufficient_evidence":
            errs.append(f"{p} signals present but overall_uncertainty=insufficient_evidence")
        for j, s in enumerate(sigs):
            q = f"{p}.signals[{j}]"
            if not isinstance(s, dict):
                errs.append(f"{q} is not an object"); continue
            if s.get("category") not in CATEGORIES:
                errs.append(f"{q} category not in {sorted(CATEGORIES)}")
            if s.get("change_vs_prior") not in CHANGE:
                errs.append(f"{q} change_vs_prior not in {sorted(CHANGE)}")
            if s.get("uncertainty_effect") not in UNCERTAINTY:
                errs.append(f"{q} uncertainty_effect not in {sorted(UNCERTAINTY)}")
            if s.get("section") not in SECTIONS:
                errs.append(f"{q} section not in {sorted(SECTIONS)}")
            quote = s.get("evidence_quote") or ""
            if not quote.strip():
                errs.append(f"{q} evidence_quote is empty (verbatim quote required)")
            elif len(quote.split()) > 40:
                errs.append(f"{q} evidence_quote exceeds 40 words")
            summ = s.get("summary") or ""
            if not summ.strip():
                errs.append(f"{q} summary is empty")
            elif len(summ.split()) > 30:
                errs.append(f"{q} summary exceeds 30 words")
            if BANNED.search(summ):
                errs.append(f"{q} summary contains buy/sell/directional language")
            for num in re.findall(r"\d+(?:\.\d+)?%?", summ):
                if num not in quote:
                    errs.append(f"{q} summary number {num} not in evidence_quote")
    return errs

def tokens(text):
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))

def jaccard(a, b):
    a, b = set(a), set(b)
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)

def cohen_kappa(pairs):
    """pairs: list of (label_a, label_b). None if undefined (n=0)."""
    n = len(pairs)
    if n == 0:
        return None
    po = sum(1 for a, b in pairs if a == b) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[k] / n * cb[k] / n for k in set(ca) | set(cb))
    if pe >= 1.0:
        return 1.0 if po == 1.0 else 0.0
    return (po - pe) / (1 - pe)

def match_signals(sigs_a, sigs_b):
    """Greedy best-first matching. A pair is matchable if same category OR
    quote token-Jaccard >= 0.5. Score = quote Jaccard + 0.5 if same category.
    Returns list of (i, j, quote_jaccard)."""
    cand = []
    for i, a in enumerate(sigs_a):
        for j, b in enumerate(sigs_b):
            qj = jaccard(tokens(a.get("evidence_quote")), tokens(b.get("evidence_quote")))
            if a.get("category") == b.get("category") or qj >= 0.5:
                cand.append((qj + (0.5 if a.get("category") == b.get("category") else 0), i, j, qj))
    cand.sort(reverse=True)
    used_a, used_b, out = set(), set(), []
    for _score, i, j, qj in cand:
        if i not in used_a and j not in used_b:
            used_a.add(i); used_b.add(j); out.append((i, j, qj))
    return out

def agreement(data_a, data_b):
    fa = {f["accession"]: f for f in data_a["filings"]}
    fb = {f["accession"]: f for f in data_b["filings"]}
    common = sorted(set(fa) & set(fb))
    overall_pairs = [(fa[a]["overall_uncertainty"], fb[a]["overall_uncertainty"]) for a in common]
    cat_jaccards, disagreements = [], []
    matched = total_a = total_b = 0
    field_hits, field_total = Counter(), Counter()
    quote_jaccards = []
    for acc in common:
        a, b = fa[acc], fb[acc]
        sa, sb = a.get("signals") or [], b.get("signals") or []
        total_a += len(sa); total_b += len(sb)
        cj = jaccard([s["category"] for s in sa], [s["category"] for s in sb])
        cat_jaccards.append(cj)
        if a["overall_uncertainty"] != b["overall_uncertainty"]:
            disagreements.append({"accession": acc, "ticker": a.get("ticker"),
                "kind": "overall_uncertainty",
                "a": a["overall_uncertainty"], "b": b["overall_uncertainty"]})
        pairs = match_signals(sa, sb)
        matched += len(pairs)
        ma, mb = {i for i, _, _ in pairs}, {j for _, j, _ in pairs}
        for i, j, qj in pairs:
            quote_jaccards.append(qj)
            for field in ("category", "change_vs_prior", "uncertainty_effect", "section"):
                field_total[field] += 1
                if sa[i].get(field) == sb[j].get(field):
                    field_hits[field] += 1
                else:
                    disagreements.append({"accession": acc, "ticker": a.get("ticker"),
                        "kind": f"matched_signal.{field}",
                        "a": sa[i].get(field), "b": sb[j].get(field),
                        "a_summary": sa[i].get("summary"), "b_summary": sb[j].get("summary")})
        for i, s in enumerate(sa):
            if i not in ma:
                disagreements.append({"accession": acc, "ticker": a.get("ticker"),
                    "kind": "unmatched_signal_a", "a": s.get("category"),
                    "a_summary": s.get("summary")})
        for j, s in enumerate(sb):
            if j not in mb:
                disagreements.append({"accession": acc, "ticker": a.get("ticker"),
                    "kind": "unmatched_signal_b", "b": s.get("category"),
                    "b_summary": s.get("summary")})
    prec = matched / total_a if total_a else None   # share of A's signals B also found
    rec = matched / total_b if total_b else None    # share of B's signals A also found
    f1 = (2 * prec * rec / (prec + rec)) if prec and rec else (0.0 if (total_a or total_b) else None)
    n = len(common)
    return {
        "labeller_a": data_a.get("labeller"), "labeller_b": data_b.get("labeller"),
        "filings_common": n,
        "filings_only_a": sorted(set(fa) - set(fb)),
        "filings_only_b": sorted(set(fb) - set(fa)),
        "overall_uncertainty": {
            "exact_agreement": (sum(1 for x, y in overall_pairs if x == y) / n) if n else None,
            "cohen_kappa": cohen_kappa(overall_pairs),
            "confusion": dict(Counter(f"{x} vs {y}" for x, y in overall_pairs)),
        },
        "category_set_jaccard_mean": (sum(cat_jaccards) / n) if n else None,
        "signals": {"total_a": total_a, "total_b": total_b, "matched": matched,
                    "precision_a_vs_b": prec, "recall_b_vs_a": rec, "f1": f1,
                    "matched_quote_jaccard_mean":
                        (sum(quote_jaccards) / len(quote_jaccards)) if quote_jaccards else None},
        "matched_field_agreement": {
            f: (field_hits[f] / field_total[f] if field_total[f] else None)
            for f in ("category", "change_vs_prior", "uncertainty_effect", "section")},
        "disagreements": disagreements,
        "interpretation": {
            "kappa": ">=0.6 strong, 0.4-0.6 moderate, <0.4: fix labelling guide before scaling",
            "f1": "signal-level overlap; low F1 with high kappa = same verdict, different evidence",
            "note": "n is small (10-20 filings): report with n, never as a bare %."},
    }

def main(argv):
    if "--validate" in argv:
        path = argv[argv.index("--validate") + 1]
        errs = validate_labels(json.load(open(path)))
        print(json.dumps({"file": path, "valid": not errs, "errors": errs}, indent=2))
        return 0 if not errs else 1
    if len(argv) < 3:
        print(__doc__); return 2
    data_a, data_b = json.load(open(argv[1])), json.load(open(argv[2]))
    bad = False
    for name, data in ((argv[1], data_a), (argv[2], data_b)):
        errs = validate_labels(data)
        if errs:
            bad = True
            print(f"INVALID {name}:"); [print(" -", e) for e in errs]
    if bad:
        return 1
    result = agreement(data_a, data_b)
    if "--json" in argv:
        out = argv[argv.index("--json") + 1]
        json.dump(result, open(out, "w"), indent=2)
        print(f"wrote {out}")
    print(json.dumps(result, indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv))
