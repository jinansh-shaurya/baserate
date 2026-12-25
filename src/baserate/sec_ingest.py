#!/usr/bin/env python3
"""BaseRate SEC ingestion prototype (offline, stdlib only, no paid APIs).

Parses SEC EDGAR *submissions* JSON (the columnar format returned by
https://data.sec.gov/submissions/CIK##########.json) from a local fixture or
dict, dedupes by accession number, and extracts MD&A / Risk Factors sections
from filing text.

Point-in-time rule (matches the BaseRate schema):
    A filing is available only from its EDGAR acceptance timestamp
    (``filed_at`` / ``available_at``), never from its period-end date.
    If only a filing *date* is known, availability is conservatively the
    end of that day (23:59:59Z) so the filing is never used earlier than
    it could have been public.

No network calls are made anywhere in this module. EDGAR URLs are
constructed, not fetched.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Optional, Union

DEFAULT_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")

# Columnar arrays in EDGAR submissions JSON -> our field names.
_COLUMNS = {
    "accessionNumber": "accession_number",
    "filingDate": "filing_date",
    "reportDate": "period_end",
    "acceptanceDateTime": "acceptance_datetime",
    "form": "filing_type",
    "primaryDocument": "primary_document",
    "primaryDocDescription": "primary_doc_description",
}


# --------------------------------------------------------------------------
# Filing records
# --------------------------------------------------------------------------

@dataclass
class Filing:
    ticker: Optional[str]
    cik: str                      # zero-padded to 10 digits
    company_name: Optional[str]
    accession_number: str         # e.g. "0001045810-26-000123"
    filing_type: str              # e.g. "10-Q"
    period_end: Optional[str]     # reportDate, YYYY-MM-DD (metadata only)
    filing_date: Optional[str]    # YYYY-MM-DD
    filed_at: str                 # ISO-8601 UTC, EDGAR acceptance time
    available_at: str             # == filed_at (point-in-time availability)
    primary_document: Optional[str] = None
    primary_doc_description: Optional[str] = None
    edgar_url: Optional[str] = None
    is_amendment: bool = False
    sections: dict = field(default_factory=dict)
    text_hash: Optional[str] = None

    @property
    def accession_nodash(self) -> str:
        return self.accession_number.replace("-", "")

    def to_dict(self) -> dict:
        return asdict(self)


def _pad_cik(cik: Any) -> str:
    digits = re.sub(r"\D", "", str(cik or ""))
    if not digits:
        raise ValueError(f"missing/invalid CIK: {cik!r}")
    return digits.zfill(10)


def _parse_datetime(value: Any) -> Optional[datetime]:
    """Parse EDGAR acceptanceDateTime variants into aware UTC datetime."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    # "2026-11-19T21:05:00.000Z" / "...T21:05:00Z" / with offset / naive
    candidate = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        # Space-separated variant "2026-11-19 21:05:00"
        try:
            dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _filed_at(row: dict) -> str:
    """Acceptance timestamp if present, else conservative end-of-filing-day."""
    accepted = _parse_datetime(row.get("acceptance_datetime"))
    if accepted is not None:
        return _iso_z(accepted)
    filing_date = (row.get("filing_date") or "").strip()
    if filing_date:
        try:
            d = date.fromisoformat(filing_date[:10])
        except ValueError:
            d = None
        if d is not None:
            return _iso_z(datetime.combine(d, time(23, 59, 59), tzinfo=timezone.utc))
    raise ValueError(
        f"filing {row.get('accession_number')!r} has neither "
        "acceptanceDateTime nor filingDate; cannot establish availability"
    )


def _edgar_url(cik_padded: str, accession_number: str,
               primary_document: Optional[str]) -> Optional[str]:
    if not primary_document:
        return None
    cik_int = str(int(cik_padded))  # Archives path uses unpadded CIK
    nodash = accession_number.replace("-", "")
    return (f"https://www.sec.gov/Archives/edgar/data/"
            f"{cik_int}/{nodash}/{primary_document}")


def _rows_from_columnar(block: dict) -> list[dict]:
    """Zip EDGAR's parallel arrays into row dicts; validate equal lengths."""
    present = {src: block[src] for src in _COLUMNS if src in block}
    if "accessionNumber" not in present:
        raise ValueError("submissions block missing 'accessionNumber' array")
    lengths = {src: len(vals) for src, vals in present.items()}
    if len(set(lengths.values())) > 1:
        raise ValueError(f"columnar array length mismatch: {lengths}")
    n = lengths["accessionNumber"]
    rows = []
    for i in range(n):
        rows.append({_COLUMNS[src]: vals[i] for src, vals in present.items()})
    return rows


def parse_submissions(payload: Union[dict, str, Path],
                      forms: Optional[Iterable[str]] = DEFAULT_FORMS,
                      ticker: Optional[str] = None) -> list[Filing]:
    """Parse one EDGAR submissions payload into Filing records.

    ``payload`` may be a dict, a JSON string, or a path to a JSON fixture.
    ``forms=None`` keeps every form; otherwise only the listed forms.
    Results are deduped by accession number (first occurrence wins) and
    sorted newest-first by ``filed_at``.
    """
    if isinstance(payload, (str, Path)) and Path(str(payload)).exists():
        payload = json.loads(Path(str(payload)).read_text(encoding="utf-8"))
    elif isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        raise ValueError("submissions payload must be a JSON object")

    cik = _pad_cik(payload.get("cik"))
    name = payload.get("name")
    tickers = payload.get("tickers") or []
    chosen_ticker = ticker or (tickers[0] if tickers else None)

    filings_block = payload.get("filings") or {}
    recent = filings_block.get("recent")
    if recent is None:
        # Older-file payloads (filings.files[].name) have the columnar
        # arrays at top level.
        recent = payload if "accessionNumber" in payload else {}
    rows = _rows_from_columnar(recent) if recent else []

    wanted = {f.upper() for f in forms} if forms is not None else None
    out: list[Filing] = []
    seen: set[str] = set()
    for row in rows:
        accession = (row.get("accession_number") or "").strip()
        if not accession:
            continue
        if accession in seen:            # dedupe by accession number
            continue
        form = (row.get("filing_type") or "").strip().upper()
        if wanted is not None and form not in wanted:
            continue
        seen.add(accession)
        filed_at = _filed_at(row)
        primary_document = (row.get("primary_document") or "").strip() or None
        out.append(Filing(
            ticker=chosen_ticker,
            cik=cik,
            company_name=name,
            accession_number=accession,
            filing_type=form,
            period_end=(row.get("period_end") or "").strip() or None,
            filing_date=(row.get("filing_date") or "").strip() or None,
            filed_at=filed_at,
            available_at=filed_at,
            primary_document=primary_document,
            primary_doc_description=(
                (row.get("primary_doc_description") or "").strip() or None),
            edgar_url=_edgar_url(cik, accession, primary_document),
            is_amendment=form.endswith("/A"),
        ))
    out.sort(key=lambda f: f.filed_at, reverse=True)
    return out


def merge_filings(*groups: Iterable[Filing]) -> list[Filing]:
    """Merge filing lists (e.g. recent + older EDGAR files), dedupe by
    accession number (first occurrence wins), newest first."""
    seen: set[str] = set()
    merged: list[Filing] = []
    for group in groups:
        for filing in group:
            if filing.accession_number in seen:
                continue
            seen.add(filing.accession_number)
            merged.append(filing)
    merged.sort(key=lambda f: f.filed_at, reverse=True)
    return merged


def is_available(filing: Filing, as_of: Union[str, date, datetime]) -> bool:
    """Point-in-time check: usable only at/after ``available_at``.

    A bare date ``as_of`` means the start of that day UTC, so a filing
    accepted later that day is not yet available.
    """
    if isinstance(as_of, datetime):
        moment = as_of if as_of.tzinfo else as_of.replace(tzinfo=timezone.utc)
    elif isinstance(as_of, date):
        moment = datetime.combine(as_of, time.min, tzinfo=timezone.utc)
    else:
        parsed = _parse_datetime(as_of)
        if parsed is None:
            try:
                d = date.fromisoformat(str(as_of)[:10])
            except ValueError:
                raise ValueError(f"unparseable as_of: {as_of!r}") from None
            moment = datetime.combine(d, time.min, tzinfo=timezone.utc)
        else:
            moment = parsed
    available = _parse_datetime(filing.available_at)
    return available is not None and available <= moment


def available_as_of(filings: Iterable[Filing],
                    as_of: Union[str, date, datetime]) -> list[Filing]:
    return [f for f in filings if is_available(f, as_of)]


def latest_filing(filings: Iterable[Filing],
                  as_of: Optional[Union[str, date, datetime]] = None
                  ) -> Optional[Filing]:
    """Most recently *available* filing (optionally as of a moment)."""
    pool = available_as_of(filings, as_of) if as_of is not None else list(filings)
    return max(pool, key=lambda f: f.filed_at, default=None)


# --------------------------------------------------------------------------
# Section extraction (MD&A / Risk Factors)
# --------------------------------------------------------------------------

class _TextExtractor(HTMLParser):
    _BLOCK = {"p", "div", "tr", "li", "h1", "h2", "h3", "h4", "br", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(raw: str) -> str:
    if "<" not in raw:
        return raw
    parser = _TextExtractor()
    parser.feed(raw)
    return "".join(parser.parts)


def normalize_text(raw: str) -> str:
    text = html_to_text(raw)
    text = html.unescape(text)
    text = re.sub(r"[\u2000-\u200a\u202f\u205f\u3000]", " ", text)
    text = re.sub(r"[\ufeff\u200b-\u200d]", "", text)
    text = (text.replace("\u2019", "'").replace("\u2018", "'")
                .replace("\u201c", '"').replace("\u201d", '"')
                .replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n"))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# Heading patterns. Anchored to line starts; optional ITEM numbering covers
# 10-K (Item 7 MD&A, Item 1A Risk) and 10-Q (Item 2 MD&A, Item 1A Risk).
# Phase-15 variants found in the 500-filing sample (section_missing was
# concentrated in FDX/WFC/PPL/KEYS/ICE):
#   FDX  "...ANALYSIS OF RESULTS OF OPERATIONS AND FINANCIAL CONDITION"
#        (reversed order)
#   PPL  "Item 2. Combined Management's Discussion..." and the heading
#        wrapped across lines ("...Financial Condition and\n\nResults...")
#   WFC  "Item 2.\nManagement's Discussion... (Financial Review)" in the
#        TOC, body headed only "Financial Review" (alias fallback below)
#   KEYS "...RESULTS OF OPERATIONS (Unaudited)"
#   WSM  "...RESULTS OF OPERATIONS FORWARD-LOOKING STATEMENTS" (merged)
#   ICE  "ITEM 1(A). RISK FACTORS"
#   MCD  "ITEM 1A. Risk Factors and Cautionary Statement Regarding
#        Forward-Looking Statements"
# Phase-23 variants from the 2,000-filing phase-21 sample (49
# section_missing): en-dash / pipe / slash / missing item separators
# ("Item 2 \u2013 ...", "ITEM 2 | ...", "ITEM 1A RISK FACTORS",
# "ITEM 2Management's..."), "Part I. Item 2." prefixes, "&" for AND,
# THE/CONSOLIDATED before FINANCIAL, comma before AND RESULTS,
# singular RESULT/OPERATION, truncated "...AND RESULTS", long
# "(dollars in millions, except ...)" parentheticals, period suffixes
# ("...for the Three and Six Month Periods Ended ..."), glued
# "Risk FactorsNot applicable(a)", and heading + dash + prose on one
# line ("Item 1A. Risk Factors \u2014 There are a number of ...").
_SEP = r"[.\-\u2013\u2014:)|/]"
_ITEM = (r"(?:PART\s+(?:I{1,3}|IV|V)\s*" + _SEP + r"?\s*)?"
         r"(?:ITEM\s+\d+(?:\s*\(\s*[A-Z]\s*\)|[A-Z])?\s*"
         + _SEP + r"?\s*)?")
_MDna_TITLE = (
    r"(?:COMBINED\s+)?MANAGEMENT'?S\s+DISCUSSION\s+(?:AND|&)\s+ANALYSIS"
    r"(?:\s+OF\s+(?:(?:THE|CONSOLIDATED)\s+)?"
    r"(?:FINANCIAL\s+CONDITION,?\s+AND\s+RESULTS?\s+OF\s+OPERATIONS?"
    r"|RESULTS?\s+OF\s+OPERATIONS?\s+AND\s+FINANCIAL\s+CONDITION"
    r"|FINANCIAL\s+CONDITION\s+AND\s+RESULTS?))?"
    r"(?:\s+FOR\s+THE\s+[^.\n]{1,90})?"
    r"(?:\s*\([^)\n]{1,120}\))?(?:\s+FORWARD-LOOKING\s+STATEMENTS)?"
)
_MDna_HEADING = re.compile(
    r"^[ \t]*" + _ITEM + _MDna_TITLE + r"[ \t]*\.?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# ITEM number alone on its line, title on the next (WFC TOC style).
_MDna_HEADING_SPLIT = re.compile(
    r"^[ \t]*ITEM\s+\d+[A-Z]?\s*" + _SEP + r"?\s*\n[ \t]*"
    + _MDna_TITLE + r"[ \t]*\.?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# Bank alias: WFC's MD&A body is headed only "Financial Review" (the TOC
# maps Item 2 MD&A to "(Financial Review)"). Used only when no substantial
# MD&A-titled section exists, so an in-MD&A subheading never replaces it.
_MDna_ALIAS = re.compile(
    r"^[ \t]*FINANCIAL\s+REVIEW\d?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_RISK_HEADING = re.compile(
    r"^[ \t]*" + _ITEM + r"RISK\s+FACTORS"
    r"(?:\s+AND\s+CAUTIONARY\s+STATEMENT"
    r"(?:\s+REGARDING\s+FORWARD-LOOKING\s+STATEMENTS"
    r"|\s+ABOUT\s+FORWARD-LOOKING\s+INFORMATION)?)?"
    r"(?:\s*NOT\s+APPLICABLE)?"
    r"(?:\s*\([^)\n]{1,40}\))?"
    # Heading + dash + prose on one line: consume the dash only, the
    # prose remainder is the section body.
    r"(?:[ \t]*[\u2014\u2013-][ \t]+(?=(?-i:[A-Z]))|[ \t]*\.?[ \t]*$)",
    re.IGNORECASE | re.MULTILINE,
)
# Any following ITEM / PART heading ends a section. The lookahead
# rejects prose cross-references at line start ("Item 1A. of our
# Annual Report ...", DGX) while keeping glued/no-separator headings
# ("ITEM 8 FINANCIAL STATEMENTS", "Item 2.Unregistered Sales").
_BOUNDARY = re.compile(
    r"^[ \t]*(?:ITEM\s+\d+(?:\s*\(\s*[A-Z]\s*\)|[A-Z])?\s*"
    + _SEP + r"?\s*(?=\n|$|(?-i:[A-Z0-9\"'(]))"
    r"|PART\s+(?:I{1,3}|IV|V)\b)",
    re.IGNORECASE | re.MULTILINE,
)

_RISK_HEADING_SPLIT = re.compile(
    r"^[ \t]*ITEM\s+1\s*(?:\(\s*A\s*\)|A)\s*" + _SEP
    + r"?\s*\n[ \t]*RISK\s+FACTORS[ \t]*\.?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_SECTION_PATTERNS = {
    "mdna": (_MDna_HEADING, _MDna_HEADING_SPLIT),
    "risk_factors": (_RISK_HEADING, _RISK_HEADING_SPLIT),
}


def _is_toc_like(body: str) -> bool:
    """True for a table-of-contents fragment masquerading as a section.

    TOC "bodies" are short and made of short lines / page numbers, unlike
    a real short section (e.g. a 200-char "no material changes" Risk
    Factors update, which is one long sentence). Phase 14 counted some
    TOC fragments as sections and then as insufficient_evidence.
    """
    if len(body) >= 2000:
        return False
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if len(lines) < 4:
        return False
    # A real short section (no-material-change / incorporated-by-
    # reference prose) contains a prose line; a contents fragment
    # never does. Phase 21 lost ECL/DE/ROL/GEV short Risk Factors
    # bodies to the short-line ratio alone.
    if any(len(ln.split()) >= 15 for ln in lines):
        return False
    short = sum(1 for ln in lines if len(ln.split()) <= 4)
    return short / len(lines) >= 0.6


def _candidates(text: str, patterns, own_items=()) -> list[dict]:
    out, seen_starts = [], set()
    for pattern in patterns:
        for match in pattern.finditer(text):
            if match.start() in seen_starts:
                continue
            seen_starts.add(match.start())
            body_start = match.end()
            body_end = len(text)
            for boundary in _BOUNDARY.finditer(text, body_start):
                # A repeated own-item line is a running head / in-
                # section subheading ("ITEM 2 | Use of Non-GAAP
                # Measures" inside AIG's MD&A), not the next item;
                # the real next item has a different number and
                # intervenes before any same-numbered later part.
                item = _BOUNDARY_ITEM.match(
                    text[boundary.start():boundary.start() + 40])
                if item:
                    number = (item.group(1)
                              + (item.group(2) or item.group(3) or ""))
                    if number.upper() in own_items:
                        continue
                body_end = boundary.start()
                break
            body = text[body_start:body_end].strip()
            if len(body) < 40 or _is_toc_like(body):
                continue
            start = text.index(body, body_start) if body else body_start
            out.append({
                "heading": match.group(0).strip(),
                "text": body,
                "char_start": start,
                "char_end": start + len(body),
            })
    return out


_OWN_ITEMS = {"mdna": {"2", "7"}, "risk_factors": {"1A"}}


def _extract_one(text: str, patterns, own_items=()) -> Optional[dict]:
    """Pick the heading occurrence with the longest body.

    Table-of-contents entries match the heading too, but their "body" up to
    the next ITEM line is a page number / a few lines (rejected as
    TOC-like), so the real section (longest body) wins.
    """
    cands = _candidates(text, patterns, own_items)
    return max(cands, key=lambda c: len(c["text"]), default=None)


# Heading-like lines used only to classify a *missing* section: is there
# a heading we failed to parse (extractor bug), or is the item genuinely
# absent from the filing (common for 10-Q Risk Factors with no material
# changes, where Item 1A is omitted entirely)?
_HEADING_LIKE = {
    "mdna": re.compile(
        r"^[ \t]*(?:ITEM\s+\d+[A-Z]?\s*[.\-–—:)|/]?\s*)?"
        r"(?:COMBINED\s+)?MANAGEMENT'?S\s+DISCUSSION\s+(?:AND|&)\s+ANALYSIS\b",
        re.IGNORECASE | re.MULTILINE),
    "risk_factors": re.compile(
        r"^[ \t]*ITEM\s+1\s*(?:\(\s*A\s*\)|A)\s*[.\-–—:)|/]?\s",
        re.IGNORECASE | re.MULTILINE),
}


def classify_missing_section(raw_text: str, section: str,
                             form: Optional[str] = None) -> str:
    """Why a section is absent: never fabricate, but do not blame the
    extractor for a section the filing does not contain.

    Returns "amendment_partial" (10-K/A / 10-Q/A often restate only some
    items), "heading_unparsed" (a heading-like line exists but no body
    was extracted -- a real extractor failure), or "absent_no_item"
    (no such item in the filing, e.g. 10-Q omitting Item 1A).
    """
    if form and form.strip().upper().endswith("/A"):
        return "amendment_partial"
    text = normalize_text(raw_text)
    pattern = _HEADING_LIKE.get(section)
    if pattern is not None and pattern.search(text):
        return "heading_unparsed"
    return "absent_no_item"



# Expected item numbering: MD&A is Item 2 (10-Q) / Item 7 (10-K), Risk
# Factors Item 1A; the next item after each bounds the section.
_EXPECTED_ITEMS = {
    "mdna": ({"2", "7"}, {"3", "7A", "8"}),
    "risk_factors": ({"1A"}, {"1B", "2"}),
}
_BOUNDARY_ITEM = re.compile(
    r"^[ \t]*ITEM\s+(\d+)\s*(?:\(\s*([A-Z])\s*\)|([A-Z]))?\s*[.\-–—:)|/]?",
    re.IGNORECASE | re.MULTILINE)


def _extended_toc_candidate(text: str, section: str) -> Optional[dict]:
    """Rescue a section whose only heading sits in its own contents page.

    JPM style: "Item 2.\nManagement's Discussion..." heads a contents
    list, the MD&A body follows with no repeated heading, and the next
    real boundary (Item 3) is hundreds of pages later -- while every
    contents-page boundary is clustered within ~1k chars. Phase 14
    mined keyword "signals" from that contents fragment and called it
    ok; phase 15 first rejected it as TOC-like and lost the section.

    Guarded tightly so a main-TOC heading cannot swallow the filing:
    the heading must carry the expected item number, and the closing
    boundary must be the expected next item at a real-section distance
    (>20k chars). A bare TOC title line (WAT) or a Risk Factors TOC
    line in a 10-Q that omits Item 1A (MKC) does not qualify.
    """
    expected, next_items = _EXPECTED_ITEMS[section]
    for pattern in _SECTION_PATTERNS[section]:
        for match in pattern.finditer(text):
            item = _BOUNDARY_ITEM.match(match.group(0))
            if not item:
                continue
            number = item.group(1) + (item.group(2) or item.group(3) or "")
            if number.upper() not in expected:
                continue
            for boundary in _BOUNDARY.finditer(text, match.end()):
                if boundary.start() - match.end() <= 20000:
                    continue
                b_item = _BOUNDARY_ITEM.match(
                    text[boundary.start():boundary.start() + 40])
                if not b_item:
                    continue
                b_number = (b_item.group(1)
                            + (b_item.group(2) or b_item.group(3) or ""))
                if b_number.upper() not in next_items:
                    continue
                body = text[match.end():boundary.start()]
                # Strip the contents-page prefix: start at the first
                # prose line (>=15 words), e.g. JPM's introduction.
                offset = 0
                for line in body.splitlines(keepends=True):
                    if len(line.split()) >= 15:
                        break
                    offset += len(line)
                body = body[offset:].strip()
                if len(body) < 5000:
                    continue
                start = text.index(body, match.end())
                return {"heading": match.group(0).strip(), "text": body,
                        "char_start": start,
                        "char_end": start + len(body)}
    return None

def extract_sections(raw_text: str) -> dict:
    """Return {'mdna': {...}|None, 'risk_factors': {...}|None}.

    Each found section: heading, text, char_start/char_end offsets into the
    *normalized* text (for citation locators). Missing section -> None,
    never fabricated.
    """
    text = normalize_text(raw_text)
    sections = {name: _extract_one(text, patterns, _OWN_ITEMS[name])
                for name, patterns in _SECTION_PATTERNS.items()}
    for name in sections:
        # Only when nothing was found: a short real section (e.g. JPM
        # Item 1A "no material changes") must never be replaced by an
        # extended contents-page span covering the MD&A.
        if sections[name] is None:
            extended = _extended_toc_candidate(text, name)
            if extended is not None:
                sections[name] = extended
    mdna = sections["mdna"]
    if mdna is None or len(mdna["text"]) < 1000:
        alias = _extract_one(text, (_MDna_ALIAS,), _OWN_ITEMS["mdna"])
        if alias is not None and len(alias["text"]) >= 5000 and (
                mdna is None or len(alias["text"]) > len(mdna["text"])):
            sections["mdna"] = alias
    return sections


def attach_sections(filing: Filing, raw_text: str) -> Filing:
    """Attach extracted sections + content hash to a filing record."""
    normalized = normalize_text(raw_text)
    filing.sections = extract_sections(raw_text)
    filing.text_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return filing


# --------------------------------------------------------------------------
# CLI (offline fixture inspection)
# --------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("submissions", help="EDGAR submissions JSON fixture")
    parser.add_argument("--forms", default=",".join(DEFAULT_FORMS),
                        help="comma-separated forms to keep, or 'all'")
    parser.add_argument("--as-of", default=None,
                        help="only filings available at/before this date/time")
    parser.add_argument("--text", default=None,
                        help="filing text file; attach sections to latest filing")
    args = parser.parse_args(argv)

    forms = None if args.forms.lower() == "all" else args.forms.split(",")
    filings = parse_submissions(Path(args.submissions), forms=forms)
    if args.as_of:
        filings = available_as_of(filings, args.as_of)
    if args.text and filings:
        attach_sections(filings[0], Path(args.text).read_text(encoding="utf-8"))
    json.dump([f.to_dict() for f in filings], sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
