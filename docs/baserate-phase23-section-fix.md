# Phase 23 — section_missing / rejected_oversize fix (phase-21 fix list)

Mock/local only, cached texts, offline. No Nebius spend, no push.
Scope: only the 53 affected section rows from the phase-21 2,000-filing
run (49 section_missing + 4 rejected_oversize), re-extracted with the
same mock pipeline. The full 2,000 were NOT rerun, so phase-21 headline
numbers (ok-rate 79.11%, citation proof 100%) are unchanged as stated;
the counts below are the affected-row delta only.

## Patterns found (actual heading lines, clustered)

MD&A (33): item-separator variants — en dash (`Item 2 – ...`, TT/ALLE),
pipe (`ITEM 2 | ...`, AIG), slash + truncated title (`ITEM 2 /
MANAGEMENT'S ... AND RESULTS`, AIG 2016), no separator (`ITEM
2Management's...` HUBB, `ITEM 7 MANAGEMENT'S...` JCI), `Part I. Item
2.` / `Part II. Item 7.` prefixes (EXPE). Title variants — `&` for AND
(ILMN), `CONSOLIDATED`/`THE` before FINANCIAL (NEM/SW), comma before
AND RESULTS (VST), singular RESULT/OPERATION (SW/EG), long
`(dollars in millions, except ...)` parenthetical >40 chars (URI/NEM),
period suffix `...for the Three and Six Month Periods Ended ...`
(ALL). In-section subheading repeating the item number (`ITEM 2 | Use
of Non-GAAP Measures`, AIG) would have truncated the section at the
intro once the heading parsed.

Risk Factors (16): no-separator `ITEM 1A RISK FACTORS` (JCI), en dash
(ALLE), split heading `Item 1A.Risk\n Factors` (ROL), unicode em-space
after the item number (DE 2021), BOM before heading (GLW), heading +
dash + prose on one line (USB), glued `Risk FactorsNot applicable(a)`
(GE 2025), and — the biggest cluster — real short
no-material-change / incorporated-by-reference bodies rejected as
TOC-like by the short-line ratio (ECL/DE/ROL/GEV/USB/DGX), plus a
line-start prose cross-reference (` Item 1A. of our Annual Report
...`, DGX) falsely acting as the section boundary. GEV×3 + GE 2025
have the heading only in the Part II contents list with the content
incorporated by reference in a footnote — no section body exists in
the filing. GE 2017 body is `Not applicable(b)` (17 chars).

Oversize (4): excerpt token estimate is not additive across the
sentence join; per-sentence costs fit the 3,000 cap but the joined
excerpt estimated 3,001–3,002, so the client rejected it.

## Fixes (general, no ticker hacks, gates unchanged)

`src/baserate/sec_ingest.py`: wider item separators (en dash, pipe,
slash, optional) + optional `Part N.` prefix; MD&A title variants
above; risk heading dash-prose and glued NOT APPLICABLE; unicode
space/BOM/zero-width normalization; TOC-like check now requires no
prose line (≥15 words) — contents fragments still rejected; boundary
lookahead rejects lowercase prose cross-references; a repeated
own-item line no longer ends its own section. Validator, citation
gate, caps and point-in-time rules untouched.

`src/baserate/extraction_pipeline.py` (`targeted_excerpt`, synced to
the working copy `baserate-extraction/pipeline.py`): after sentence
selection, trim lowest-ranked sentences until the joined excerpt
itself fits the cap. Cap unchanged at 3,000.

9 new regression tests (synthetic snippets only): 288 tests OK
(was 279) + 15 (4 skipped); `scripts/qa_demo.py` pass.

## Before / after on the 53 affected rows

- section_missing 49 → **35 ok**, 9 insufficient_evidence (section
  parsed; short no-material-change / no-keyword Risk Factors — honest
  content outcome, 4 of them usable no-change), 4 section_absent
  (GEV×3, GE 2025: contents-list heading only, incorporated by
  reference — correctly not fabricated), 1 still section_missing
  (GE 2017, `Not applicable(b)` body under the 40-char floor).
- rejected_oversize 4 → **4 ok**, excerpts 2,974–2,987 tokens ≤ cap.
- Validator pass on all newly extracted rows; citations verbatim
  160/160 (section rows) + 17/17 (oversize rows).
- Regression spot-check: 60 random previously-ok phase-21 rows —
  51 identical section length, 9 changed (mostly ±~100 chars from
  boundary corrections; ADI MD&A 120,464 → 60,027 chars because it
  previously overran into Item 7A), 0 lost.

## Remaining

- GE 2017-style `Not applicable` bodies stay section_missing; a
  dedicated incorporated-by-reference classification for
  contents-list-only headings (GEV/GE) would be cleaner than
  section_absent, but is cosmetic.
- Full-universe rerun still gated on the Jan-3 Nebius proof; when it
  happens, expect roughly this fix rate (~90% of heading_unparsed
  rows resolved) to carry, not the phase-21 headline to be restated
  retroactively.
