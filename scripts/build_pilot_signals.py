#!/usr/bin/env python3
"""Convert mock-extraction pilots into build_data --signals/--sources
inputs carrying REAL filing signals for NVDA, AAPL and JPM (not sample,
not Nebius).

Inputs (defaults, relative to this file):
  ../baserate-data/output/pilot/nvda_latest_extraction_pilot.json
      Real NVDA 10-Q (accession 0001045810-26-000101, filed 2026-12-09);
      MD&A + Risk Factors extractions from an offline MOCK keyword stub
      (5 + 5 signals, generic "Filing excerpt discusses X matters."
      summaries — never shipped as-is).
  ../baserate-data/output/pilot/nvda_0001045810-26-000101.htm
      The filing HTML as fetched from EDGAR.
  ../baserate-data/output/pilot/aapl_0000320193-26-000026.htm
      Apple 10-K (accession 0000320193-26-000026, filed 2026-11-03) and
  ../baserate-data/output/pilot/jpm_0001628280-26-069523.htm
      JPMorganChase 10-Q (accession 0001628280-26-069523, filed
      2026-11-03), both fetched from EDGAR. For these two there is no
      pre-baked pilot JSON: this script itself runs the mock keyword
      pilot (KEYWORDS below, same categories as the NVDA pilot) over the
      stripped filing text, then applies the curated selection in
      KEYWORD_FILINGS. A curated quote that the keyword scan does not
      surface as a candidate sentence fails the build loudly.

Outputs:
  build/signals_real.json  {TICKER: extraction} for build_data --signals
  build/sources_real.json  {TICKER: source_text} for build_data --sources.
      source_text is the FULL filing HTML stripped to text (stdlib
      HTMLParser, script/style skipped) — not joined quotes — so the
      validator's verbatim-quote check is against the real filing text,
      not against the quotes themselves.

What this converter does, reproducibly:
  1. Strips the filing HTML to text and re-verifies EVERY pilot
     evidence_quote verbatim (whitespace-normalized, lowercased — the same
     normalization validator.py uses). Unverified quotes are dropped and
     reported, never repaired by inventing text.
  2. Merges the MD&A and Risk Factors signal lists and dedupes by
     (category, normalized quote).
  3. Applies the curated selection below (SELECTED / DROPPED, keyed by a
     unique quote prefix): concrete, complete, filing-specific MD&A facts
     are preferred; truncated quotes and generic risk-factor boilerplate
     are dropped with a recorded reason. Caps at the validator max of 5.
  4. Replaces the mock's generic summaries with plain-English summaries
     written against each verbatim quote (<=30 words, no buy/sell or
     directional language, every number in the summary appears in the
     quote — all re-checked here and again by validator.py in build_data).
     Categories are likewise curated where the keyword stub mislabelled
     the quote; the original pilot category is kept in provenance.
  5. Keeps the honesty fields honest: a keyword pilot cannot support a
     wider/narrower (or unchanged) claim, so every signal gets
     change_vs_prior="unclear", uncertainty_effect="unclear", and
     overall_uncertainty="insufficient_evidence". extraction_method is
     "mock_keyword_pilot" — this is NOT Nebius AI Cloud extraction and
     NOT sample data; the filing, accession, and quotes are real.
  6. Validates the final extraction with src/baserate/validator.py
     against the stripped filing text and fails loudly if it does not pass
     (the insufficient_evidence-with-signals warning is expected).

Usage: python3 build_pilot_signals.py [--pilot PATH] [--filing-html PATH]
       [--signals-out PATH] [--sources-out PATH]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # repo root (script in scripts/)
MAX_SIGNALS = 5  # validator.py cap

# Curated selection, in display order. Keyed by a unique prefix of the
# pilot evidence_quote so a changed pilot fails loudly instead of silently
# selecting different text. Summaries state only what the quote supports.
SELECTED = [
    {
        "quote_prefix": "Demand for Blackwell drove our growth",
        "category": "demand",  # pilot said supply_chain; quote is about demand + shipments
        "summary": "Blackwell demand drove growth, and production shipments of "
                   "next-generation Rubin systems began in the third quarter "
                   "of fiscal 2027.",
        "selection_reason": "Concrete MD&A fact: current product demand and a "
                            "new production-shipment milestone in the quarter.",
    },
    {
        "quote_prefix": "In September 2026, we entered into an agreement to acquire Hugging Face",
        "category": "capital_allocation",  # pilot said regulation; pending approval is in the summary
        "summary": "NVIDIA agreed in September 2026 to acquire Hugging Face "
                   "for $11.9 billion, pending regulatory approval and "
                   "closing conditions.",
        "selection_reason": "Concrete MD&A fact: a dated, priced acquisition "
                            "agreement that has not yet closed.",
    },
    {
        "quote_prefix": "We have made, and may continue to make, investments and commitments",
        "category": "competition",  # as piloted
        "summary": "NVIDIA has made, and may continue to make, ecosystem "
                   "investments and commitments in frontier labs, "
                   "infrastructure financiers, and other private companies.",
        "selection_reason": "MD&A statement of actual and possible future "
                            "ecosystem investments, in the filing's own terms.",
    },
    {
        "quote_prefix": "Long manufacturing lead times and uncertain supply",
        "category": "supply_chain",  # pilot said demand; quote is about supply/capacity
        "summary": "Long manufacturing lead times and uncertain supply and "
                   "capacity could again cause mismatches between supply "
                   "and demand.",
        "selection_reason": "The one Risk Factors quote naming a specific "
                            "mechanism (lead times, capacity) rather than "
                            "generic risk boilerplate.",
    },
]

# Pilot signals deliberately not shipped, keyed by quote prefix.
DROPPED = {
    "Fueled by the sustained demand for exceptional 3D graphics":
        "Company-overview boilerplate, not a filing-period change.",
    "In November and December 2026, multiple securities class action":
        "Truncated quote (ends mid-sentence: 'concerning Megaspeed, Mr.'); "
        "cannot support a fair summary.",
    "To remain competitive and successfully execute our business strategy":
        "Generic talent-retention risk boilerplate, no filing-specific fact.",
    "Changes in immigration and work permit regulations":
        "Generic regulatory risk boilerplate, no filing-specific change.",
    "Actual or anticipated fluctuations in our revenue":
        "Truncated quote (ends mid-sentence: '...regarding us, our').",
    "In the past, companies that have experienced stock price volatility":
        "Generic statement about other companies, not an NVIDIA filing fact.",
}

EXTRACTION_NOTE = (
    "Real EDGAR filing; signals selected from an offline mock keyword "
    "pilot (not Nebius AI Cloud) with summaries curated against the "
    "verbatim quotes. Width effect untested."
)


class _Stripper(HTMLParser):
    """HTML -> text: skip script/style, newline at block boundaries."""

    BLOCK = {"p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    stripper = _Stripper()
    stripper.feed(html)
    stripper.close()
    # Collapse runs of blank lines; keep the text otherwise untouched so
    # verbatim quotes survive whitespace normalization.
    return re.sub(r"\n{3,}", "\n\n", "".join(stripper.parts)).strip() + "\n"


def norm(s: str) -> str:
    """Same normalization as validator.py: whitespace-collapsed, lowercased."""
    return re.sub(r"\s+", " ", s or "").strip().lower()


def convert(pilot: dict, filing_html: str) -> tuple[dict, dict, list[str]]:
    """Return (signals, sources, report_lines) in build_data input format."""
    filing = pilot["filing"]
    ticker = filing["ticker"].upper()
    source_text = html_to_text(filing_html)
    norm_source = norm(source_text)
    report = [f"stripped filing text: {len(source_text)} chars"]

    # Merge MD&A + Risk Factors, dedupe by (category, normalized quote),
    # re-verify every quote verbatim against the stripped filing text.
    merged, seen = [], set()
    for section_key in ("mdna", "risk_factors"):
        extraction = pilot["extractions"][section_key]["extraction"]
        for sig in extraction["signals"]:
            key = (sig["category"], norm(sig["evidence_quote"]))
            if key in seen:
                report.append(f"dedupe: dropped duplicate {sig['category']} quote")
                continue
            seen.add(key)
            verified = norm(sig["evidence_quote"]) in norm_source
            merged.append({**sig, "_verified": verified, "_section_key": section_key})
            report.append(
                f"verify [{section_key}] {sig['category']}: "
                f"{'verbatim OK' if verified else 'NOT verbatim in stripped filing'}"
                f" — {sig['evidence_quote'][:60]}…")

    def find(prefix: str) -> dict:
        hits = [s for s in merged if s["evidence_quote"].startswith(prefix)]
        if len(hits) != 1:
            raise ValueError(f"quote prefix {prefix!r}: expected 1 pilot signal, found {len(hits)}")
        return hits[0]

    selected, dropped = [], []
    for spec in SELECTED:
        sig = find(spec["quote_prefix"])
        if not sig["_verified"]:
            raise ValueError(f"selected quote not verbatim in filing: {spec['quote_prefix']!r}")
        summary = spec["summary"]
        if len(summary.split()) > 30:
            raise ValueError(f"summary exceeds 30 words: {summary!r}")
        for num in re.findall(r"\d+(?:\.\d+)?%?", summary):
            if num not in sig["evidence_quote"]:
                raise ValueError(f"summary number {num} not in quote: {summary!r}")
        selected.append({
            "category": spec["category"],
            "change_vs_prior": "unclear",       # keyword pilot: no prior comparison
            "summary": summary,
            "uncertainty_effect": "unclear",    # no width claim from a mock pilot
            "evidence_quote": sig["evidence_quote"],
            "section": sig["section"],
            "selection_reason": spec["selection_reason"],
            "pilot_category": sig["category"],
        })
    if len(selected) > MAX_SIGNALS:
        raise ValueError(f"{len(selected)} selected signals exceeds validator max {MAX_SIGNALS}")

    selected_prefixes = {s["quote_prefix"] for s in SELECTED}
    for sig in merged:
        if any(sig["evidence_quote"].startswith(p) for p in selected_prefixes):
            continue
        reason = next((r for p, r in DROPPED.items()
                       if sig["evidence_quote"].startswith(p)), None)
        if reason is None:
            raise ValueError(
                "pilot signal neither selected nor in DROPPED with a reason: "
                f"{sig['evidence_quote'][:80]!r} — curate it explicitly")
        if not sig["_verified"]:
            reason += " (also failed verbatim re-verification)"
        dropped.append({"category": sig["category"], "section": sig["section"],
                        "verified_verbatim": sig["_verified"], "reason": reason,
                        "quote": sig["evidence_quote"]})
        report.append(f"dropped [{sig['section']}] {sig['category']}: {reason}")

    extraction = {
        "ticker": ticker,
        "cik": filing["cik"],
        "accession_number": filing["accession"],
        "filing_type": filing["form"],
        "filed_at": filing["available_at"],
        "period_end": filing["report_date"],
        "signals": selected,
        # A mock keyword pilot cannot support wider/narrower/unchanged.
        "overall_uncertainty": "insufficient_evidence",
        "overall_rationale": (
            "Mock keyword pilot (offline stub, not Nebius AI Cloud): "
            "verbatim quotes selected and summaries curated against them; "
            "no wider/narrower claim is made."),
        "extraction_method": "mock_keyword_pilot",
        "extraction_note": EXTRACTION_NOTE,
        "sample_signals": False,
        "provenance": {
            "filing_url": filing["url"],
            "filing_sha256": pilot.get("sha256"),
            "source_text": "full filing HTML stripped to text "
                           "(script/style skipped); validator checks quotes "
                           "against this text",
            "pilot_signal_count": len(merged),
            "verified_quote_count": sum(1 for s in merged if s["_verified"]),
            "selected_signal_count": len(selected),
            "dropped": dropped,
        },
    }
    return {ticker: extraction}, {ticker: source_text}, report

# --- AAPL / JPM: mock keyword pilot run by this script -------------------
# Same signal categories the NVDA pilot used (demand, supply_chain,
# competition, regulation, litigation, guidance) plus the other validator
# categories its curated signals landed in (margins, liquidity,
# capital_allocation, other). Keywords are plain substrings; a candidate
# is the sentence around a keyword hit, 8-40 words, ending in a period.
KEYWORDS = {
    "demand": ["demand", "net sales increased", "average deposits", "average loans"],
    "supply_chain": ["supply constraints", "supply chain", "lead times"],
    "competition": ["competitive", "competition"],
    "regulation": ["tariffs", "regulatory", "regulation", "Basel III"],
    "litigation": ["litigation", "lawsuit"],
    "guidance": ["expects", "outlook", "guidance"],
    "margins": ["gross margin"],
    "liquidity": ["liquidity sources", "High Quality Liquid Assets", "cash, cash equivalents"],
    "capital_allocation": ["share repurchase", "dividend"],
    "other": ["credit losses"],
}

# Curated selection per ticker, in display order. Filing metadata is from
# ../baserate-data/output/filings.jsonl (SEC EDGAR). Each quote must be
# surfaced verbatim by the keyword scan above (checked in
# convert_keyword_filing) and summaries state only what the quote supports.
KEYWORD_FILINGS = [
    {
        "ticker": "AAPL", "cik": 320193, "accession": "0000320193-26-000026",
        "form": "10-K", "filed_at": "2026-11-03T13:05:15Z",
        "period_end": "2026-09-26",
        "url": "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm",
        "html": "aapl_0000320193-26-000026.htm",
        "selected": [
            {"category": "supply_chain", "section": "MD&A",
             "quote": "The Company is experiencing supply constraints and rising costs driven by industry-wide supply-demand imbalances for key components, including advanced semiconductors, memory and storage.",
             "summary": "Apple reports supply constraints and rising costs from industry-wide supply-demand imbalances for advanced semiconductors, memory and storage.",
             "selection_reason": "MD&A macroeconomic-conditions statement naming the constrained components."},
            {"category": "regulation", "section": "MD&A",
             "quote": "Separately, on February 20, 2026, the Supreme Court issued a ruling striking down certain tariffs previously imposed under the International Emergency Economic Powers Act of 1977.",
             "summary": "On February 20, 2026, the Supreme Court struck down certain tariffs previously imposed under the International Emergency Economic Powers Act of 1977.",
             "selection_reason": "Dated, concrete tariff ruling in MD&A, not generic trade-risk boilerplate."},
            {"category": "margins", "section": "MD&A",
             "quote": "Products gross margin and gross margin percentage increased during 2026 compared to 2025 primarily due to product mix and tariff refunds, partially offset by higher costs, including memory.",
             "summary": "Products gross margin and percentage were higher in 2026 than 2025, mainly from product mix and tariff refunds, partly offset by higher memory costs.",
             "selection_reason": "MD&A margin explanation tying mix, tariff refunds and memory costs together."},
            {"category": "capital_allocation", "section": "MD&A",
             "quote": "In April 2026, the Company announced a new share repurchase program of up to $100 billion and raised its quarterly dividend from $0.26 to $0.27 per share beginning in May 2026.",
             "summary": "In April 2026 Apple announced a new share repurchase program of up to $100 billion and raised its quarterly dividend to $0.27 per share.",
             "selection_reason": "Dated capital-return announcement with amounts, from MD&A liquidity section."},
        ],
    },
    {
        "ticker": "JPM", "cik": 19617, "accession": "0001628280-26-069523",
        "form": "10-Q", "filed_at": "2026-11-03T21:17:12Z",
        "period_end": "2026-09-30",
        "url": "https://www.sec.gov/Archives/edgar/data/19617/000162828026069523/jpm-20260930.htm",
        "html": "jpm_0001628280-26-069523.htm",
        "selected": [
            {"category": "guidance", "section": "MD&A",
             "quote": "Management expects net interest income to be approximately $106.2 billion and net interest income excluding Markets to be approximately $97.2 billion, market dependent.",
             "summary": "Management expects net interest income of approximately $106.2 billion, or $97.2 billion excluding Markets, and notes this is market dependent.",
             "selection_reason": "Full-year 2026 outlook figure from the MD&A outlook section, with its market-dependent caveat."},
            {"category": "other", "section": "MD&A",
             "quote": "The total allowance for credit losses was $32.0 billion at September 30, 2026.",
             "summary": "The total allowance for credit losses was $32.0 billion at September 30, 2026.",
             "selection_reason": "Concrete credit-loss allowance level at period end, from the firmwide overview."},
            {"category": "regulation", "section": "MD&A",
             "quote": "Based on the Firm's understanding of the U.S. Basel III Re-Proposal, as applied to its positions as of December 31, 2025, the estimated impact would be an increase to the Firm's required CET1 capital of approximately 6%.",
             "summary": "JPMorganChase estimates the U.S. Basel III Re-Proposal would increase its required CET1 capital by approximately 6%, based on December 31, 2025 positions.",
             "selection_reason": "Quantified regulatory-capital proposal impact, from capital risk management."},
            {"category": "liquidity", "section": "MD&A",
             "quote": "As of September 30, 2026, the Firm had eligible end-of-period High Quality Liquid Assets (“HQLA”) of approximately $947 billion and unencumbered marketable securities with a fair value of approximately $563 billion, resulting in approximately $1.5 trillion of liquidity sources.",
             "summary": "At September 30, 2026, liquidity sources were approximately $1.5 trillion, including $947 billion of HQLA and $563 billion of unencumbered marketable securities.",
             "selection_reason": "Period-end liquidity sources with both components, from selected capital metrics."},
        ],
    },
]


def _sentence_around(flat: str, idx: int) -> str | None:
    """Sentence containing flat[idx], or None. Boundaries are '. ' (skipping
    abbreviations like 'U.S.'), bullet '•' markers and newlines (headings).
    Searches only a window around idx: candidates are capped at 40 words."""
    lo = max(0, idx - 2000)
    start = lo
    for m in re.finditer(r"\.\s|•|\n", flat[lo:idx]):
        if m.group(0).startswith("."):
            before = flat[lo:lo + m.start()].rstrip()
            last = before.rsplit(" ", 1)[-1] if before else ""
            if len(last) <= 1 or "." in last or last in ("Mr", "Ms", "Dr", "No", "Inc", "Corp"):
                continue  # abbreviation, not a sentence end
        start = lo + m.end()
    if start == lo and lo > 0:
        return None  # no boundary in window; not a clean sentence
    end = None
    for m in re.finditer(r"\.(?=\s|•|$)", flat[idx:idx + 2000]):
        pos = idx + m.start()
        before = flat[max(0, pos - 200):pos].rstrip()
        last = before.rsplit(" ", 1)[-1] if before else ""
        if len(last) <= 1 or "." in last or last in ("Mr", "Ms", "Dr", "No", "Inc", "Corp"):
            continue
        end = pos + 1
        break
    if end is None:
        return None
    return re.sub(r"\s+", " ", flat[start:end]).strip(" •")

def keyword_candidates(source_text: str) -> dict[str, list[str]]:
    """Mock keyword pilot: {category: [candidate sentences]} from filing text."""
    flat = re.sub(r"[^\S\n]+", " ", source_text)  # keep newlines: heading boundaries
    lower = flat.lower()
    out: dict[str, list[str]] = {}
    for category, keywords in KEYWORDS.items():
        seen, cands = set(), []
        for kw in keywords:
            pos = lower.find(kw.lower())
            while pos != -1:
                sent = _sentence_around(flat, pos)
                if sent and 8 <= len(sent.split()) <= 40 and norm(sent) not in seen:
                    seen.add(norm(sent))
                    cands.append(sent)
                pos = lower.find(kw.lower(), pos + len(kw))
        out[category] = cands
    return out


def convert_keyword_filing(spec: dict, filing_html: str) -> tuple[dict, dict, list[str]]:
    """AAPL/JPM path: keyword scan + curated selection -> build_data inputs."""
    ticker = spec["ticker"]
    source_text = html_to_text(filing_html)
    candidates = keyword_candidates(source_text)
    total = sum(len(v) for v in candidates.values())
    report = [f"{ticker}: stripped filing text {len(source_text)} chars, "
              f"{total} keyword candidate sentences "
              f"({', '.join(f'{k}={len(v)}' for k, v in candidates.items() if v)})"]
    selected = []
    for item in spec["selected"]:
        pool = {norm(c) for c in candidates.get(item["category"], [])}
        if norm(item["quote"]) not in pool:
            raise ValueError(
                f"{ticker}: curated {item['category']} quote was not surfaced "
                f"verbatim by the keyword scan: {item['quote'][:80]!r}")
        summary = item["summary"]
        if len(summary.split()) > 30:
            raise ValueError(f"summary exceeds 30 words: {summary!r}")
        for num in re.findall(r"\d+(?:\.\d+)?%?", summary):
            if num not in item["quote"]:
                raise ValueError(f"summary number {num} not in quote: {summary!r}")
        selected.append({
            "category": item["category"],
            "change_vs_prior": "unclear",
            "summary": summary,
            "uncertainty_effect": "unclear",
            "evidence_quote": item["quote"],
            "section": item["section"],
            "selection_reason": item["selection_reason"],
            "pilot_category": item["category"],
        })
        report.append(f"{ticker} selected [{item['category']}]: {item['quote'][:60]}…")
    if len(selected) > MAX_SIGNALS:
        raise ValueError(f"{len(selected)} selected signals exceeds validator max {MAX_SIGNALS}")
    extraction = {
        "ticker": ticker,
        "cik": spec["cik"],
        "accession_number": spec["accession"],
        "filing_type": spec["form"],
        "filed_at": spec["filed_at"],
        "period_end": spec["period_end"],
        "signals": selected,
        "overall_uncertainty": "insufficient_evidence",
        "overall_rationale": (
            "Mock keyword pilot (offline stub, not Nebius AI Cloud): "
            "verbatim quotes selected and summaries curated against them; "
            "no wider/narrower claim is made."),
        "extraction_method": "mock_keyword_pilot",
        "extraction_note": EXTRACTION_NOTE,
        "sample_signals": False,
        "provenance": {
            "filing_url": spec["url"],
            "filing_sha256": hashlib.sha256(filing_html.encode("utf-8")).hexdigest(),
            "source_text": "full filing HTML stripped to text "
                           "(script/style skipped); validator checks quotes "
                           "against this text",
            "pilot_signal_count": total,
            "keyword_candidate_counts": {k: len(v) for k, v in candidates.items()},
            "verified_quote_count": len(selected),
            "selected_signal_count": len(selected),
            "dropped": [],
            "curation": "curated selection from the keyword candidate pool; "
                        "unselected candidates are not shipped",
        },
    }
    return {ticker: extraction}, {ticker: source_text}, report



def main(argv=None) -> int:
    pilot_default = HERE.parent / "baserate-data/output/pilot/nvda_latest_extraction_pilot.json"
    html_default = HERE.parent / "baserate-data/output/pilot/nvda_0001045810-26-000101.htm"
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pilot", default=str(pilot_default))
    p.add_argument("--filing-html", default=str(html_default))
    p.add_argument("--signals-out", default=str(HERE / "build/signals_real.json"))
    p.add_argument("--sources-out", default=str(HERE / "build/sources_real.json"))
    a = p.parse_args(argv)

    pilot = json.loads(Path(a.pilot).read_text())
    signals, sources, report = convert(
        pilot, Path(a.filing_html).read_text(encoding="utf-8", errors="replace"))
    pilot_dir = Path(a.pilot).parent
    for spec in KEYWORD_FILINGS:
        html_path = pilot_dir / spec["html"]
        if not html_path.exists():
            print(f"missing filing HTML {html_path} — fetch it from EDGAR first",
                  file=sys.stderr)
            return 1
        sig, src, rep = convert_keyword_filing(
            spec, html_path.read_text(encoding="utf-8", errors="replace"))
        signals.update(sig); sources.update(src); report.extend(rep)
    for line in report:
        print(line)

    # Final gate: the real validator, against the real stripped filing text.
    sys.path.insert(0, str(HERE / "src"))
    from baserate.validator import validate
    for ticker, extraction in signals.items():
        result = validate(extraction, sources[ticker])
        print(f"validator[{ticker}]: valid={result['valid']} "
              f"errors={result['errors']} warnings={result['warnings']}")
        if not result["valid"]:
            return 1

    for path, payload in ((a.signals_out, signals), (a.sources_out, sources)):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
