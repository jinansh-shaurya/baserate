"""BaseRate extraction validator.

Checks extracted filing signals JSON against source filing text.
Rules (from phase-3 spec):
- required top-level + per-signal fields
- max 5 signals
- evidence_quote verbatim in source (whitespace-normalized), <=40 words
- summary <=30 words, citation present (quote+section+accession)
- no buy/sell/directional/advice language anywhere in summaries/rationale
- overall_uncertainty enum; insufficient_evidence if no valid signals
"""
import re

CATEGORIES = {"guidance","demand","margins","liquidity","supply_chain","regulation",
              "litigation","competition","capital_allocation","other",
              "supply_constraints","liquidity_debt","legal_regulatory","macro"}
CHANGE = {"new","increased","decreased","unchanged","removed","unclear"}
UNCERTAINTY = {"wider","narrower","unchanged","unclear","more_uncertainty","less_uncertainty","neutral"}
OVERALL = {"wider","narrower","unchanged","insufficient_evidence"}
SECTIONS = {"MD&A","Risk Factors","mdna","risk_factors","liquidity","8-K body"}  # + "8-K Item N.NN" (phase 18)
BANNED = re.compile(r"\b(buy|sell|hold|bullish|bearish|price target|guaranteed|will rise|will fall|will go up|will go down|recommend|outperform|underperform|overweight|underweight)\b", re.I)

def norm(s): return re.sub(r"\s+", " ", s or "").strip().lower()

def validate(extraction: dict, source_text: str) -> dict:
    errors, warnings = [], []
    if not isinstance(extraction, dict):
        return {"valid": False, "errors": ["extraction is not an object"], "warnings": []}
    for f in ["ticker","accession_number","filing_type","filed_at","signals","overall_uncertainty"]:
        if not extraction.get(f) and extraction.get(f) != []:
            errors.append(f"missing required field: {f}")
    if extraction.get("filing_type") not in (None,"10-K","10-Q","10-K/A","10-Q/A","8-K"):
        errors.append(f"invalid filing_type: {extraction.get('filing_type')}")
    if extraction.get("overall_uncertainty") not in OVERALL:
        errors.append(f"invalid overall_uncertainty: {extraction.get('overall_uncertainty')}")
    signals = extraction.get("signals") or []
    if not isinstance(signals, list):
        errors.append("signals is not a list"); signals = []
    if len(signals) > 5:
        errors.append(f"too many signals: {len(signals)} > 5")
    if not signals and extraction.get("overall_uncertainty") != "insufficient_evidence":
        errors.append("no signals but overall_uncertainty is not insufficient_evidence")
    src = norm(source_text)
    for i, s in enumerate(signals):
        p = f"signals[{i}]"
        if not isinstance(s, dict):
            errors.append(f"{p} is not an object"); continue
        for f in ["category","change_vs_prior","summary","uncertainty_effect","evidence_quote","section"]:
            if not s.get(f):
                errors.append(f"{p} missing required field/citation: {f}")
        if s.get("category") and s["category"] not in CATEGORIES:
            errors.append(f"{p} invalid category: {s['category']}")
        if s.get("change_vs_prior") and s["change_vs_prior"] not in CHANGE:
            errors.append(f"{p} invalid change_vs_prior: {s['change_vs_prior']}")
        if s.get("uncertainty_effect") and s["uncertainty_effect"] not in UNCERTAINTY:
            errors.append(f"{p} invalid uncertainty_effect: {s['uncertainty_effect']}")
        if s.get("section") and s["section"] not in SECTIONS and not str(s["section"]).startswith("8-K Item "):
            warnings.append(f"{p} unusual section: {s['section']}")
        q = s.get("evidence_quote") or ""
        if q:
            if len(q.split()) > 40:
                errors.append(f"{p} evidence_quote exceeds 40 words ({len(q.split())})")
            if norm(q) not in src:
                errors.append(f"{p} evidence_quote not verbatim in source text")
        summ = s.get("summary") or ""
        if len(summ.split()) > 30:
            errors.append(f"{p} summary exceeds 30 words ({len(summ.split())})")
        if BANNED.search(summ):
            errors.append(f"{p} summary contains buy/sell/directional language: {BANNED.search(summ).group(0)}")
        # unsupported numbers: numbers in summary must appear in quote
        for num in re.findall(r"\d+(?:\.\d+)?%?", summ):
            if num not in q:
                errors.append(f"{p} summary number {num} not in evidence_quote")
    rationale = extraction.get("overall_rationale") or ""
    if BANNED.search(rationale):
        errors.append("overall_rationale contains buy/sell/directional language")
    if signals and extraction.get("overall_uncertainty") == "insufficient_evidence":
        warnings.append("signals present but overall_uncertainty=insufficient_evidence")
    return {"valid": not errors, "errors": errors, "warnings": warnings,
            "signal_count": len(signals)}

if __name__ == "__main__":
    import json, sys
    data = json.load(open(sys.argv[1])); source = open(sys.argv[2]).read()
    result = validate(data, source); print(json.dumps(result, indent=2))
    sys.exit(0 if result["valid"] else 1)
