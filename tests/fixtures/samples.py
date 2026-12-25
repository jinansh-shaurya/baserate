SOURCE = """Management Discussion and Analysis. Revenue grew as demand for accelerated computing
remained strong. Supply constraints continued to limit shipments of certain products during
the quarter. Gross margin was 74.6% compared with the prior period. We expect operating
expenses to increase as we invest in research and development."""

VALID = {
  "ticker": "NVDA", "accession_number": "0001045810-26-000123",
  "filing_type": "10-Q", "filed_at": "2026-11-19T21:05:00Z", "period_end": "2026-10-25",
  "signals": [
    {"category":"supply_chain","change_vs_prior":"unchanged",
     "summary":"Supply constraints continued to limit shipments of certain products.",
     "uncertainty_effect":"wider",
     "evidence_quote":"Supply constraints continued to limit shipments of certain products during the quarter.",
     "section":"MD&A"},
    {"category":"margins","change_vs_prior":"unclear",
     "summary":"Gross margin was 74.6% in the period.",
     "uncertainty_effect":"unchanged",
     "evidence_quote":"Gross margin was 74.6% compared with the prior period.",
     "section":"MD&A"}
  ],
  "overall_uncertainty": "wider",
  "overall_rationale": "Supply constraints persist, suggesting wider uncertainty than usual."
}

INVALID_CASES = {
  "hallucinated_quote": {**VALID, "signals":[{**VALID["signals"][0],
      "evidence_quote":"Supply constraints will ease next quarter as capacity expands."}]},
  "directional_language": {**VALID, "signals":[{**VALID["signals"][0],
      "summary":"Investors should buy because supply constraints persist."}]},
  "too_many_signals": {**VALID, "signals":[VALID["signals"][0]]*6},
  "missing_citation": {**VALID, "signals":[{k:v for k,v in VALID["signals"][0].items()
      if k != "evidence_quote"}]},
  "unsupported_number": {**VALID, "signals":[{**VALID["signals"][1],
      "summary":"Gross margin was 99.9% in the period."}]},
  "missing_field": {k:v for k,v in VALID.items() if k != "accession_number"},
  "empty_but_confident": {**VALID, "signals":[], "overall_uncertainty":"wider"},
}
