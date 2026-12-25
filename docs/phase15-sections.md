# BaseRate phase 15 — section extraction + insufficient Risk Factors (25 Dec 2026)

Mock/local only: no Nebius spend, no card, no push/post/submit.
Same 500-filing sample as phase 14 (seed 7, 63 tickers), rerun into
`baserate-extraction/output_phase15/`.

## What was wrong

Phase 14: 725 ok / 211 insufficient / 64 section_missing.
section_missing concentrated in FDX (8 MD&A), WFC (7), PPL (7),
KEYS (6), ICE (5 Risk) — heading-format variants, not absent sections.
Insufficient was 206/211 Risk Factors, mostly real "no material
changes" 10-Q updates with no keyword signal to cite.

## Fixes (`baserate-sec/sec_ingest.py` + `baserate-extraction/pipeline.py`, synced to `baserate-repo`)

- FDX reversed order; PPL "Combined" + wrapped heading; WFC split
  Item/title, "(Financial Review)" suffix, "Financial Review" body
  alias; KEYS "(Unaudited)"; WSM merged forward-looking suffix;
  ICE "ITEM 1(A)."; MCD cautionary suffix; JPM split Item 1A heading.
- JPM contents-page MD&A: guarded extended span (expected item
  number + expected next item >20k chars away, contents prefix
  stripped). Phase 14's JPM MD&A "ok" was signals mined from the
  contents fragment — now extracted from the real MD&A body.
- TOC-fragment bodies rejected; short real sections kept.
- `section_absent` (absent_no_item / amendment_partial) split from
  `section_missing` (heading_unparsed = extractor failure).
- Insufficient taxonomy + `usable_as_no_change` flag; short sections
  excerpted whole and verbatim.

## Result

- **ok 765, insufficient 201, section_absent 33, section_missing 1**
  (WAT MD&A), quarantined 0; transitions: 35 missing→ok, 29
  missing→absent, 5 insufficient→ok, 4 insufficient→absent (MKC TOC
  fragments), 1 insufficient→missing (WAT), **0 ok regressions**.
- 497/500 filings ≥1 ok section; ok-rate present sections 79.1%.
- Insufficient: 162 no_material_change (usable as no-change),
  25 short_section_no_keyword, 10 no_keyword_match,
  4 incorporated_by_reference.
- Validator 100%; independent citation proof **3,269/3,269 verbatim**
  (gate ≥98%), 966 passed rows / 498 filings / 63 tickers.
- Cost extrapolation $1.22/500 filings, $76.86/31,525 (mock stub).

## Tests

- baserate-sec: 31 OK (8 new phase-15 heading/classify tests)
- baserate-extraction: 23 OK (insufficient taxonomy, whole-section
  excerpt, absent-vs-missing)
- baserate-repo: 224 tests OK (run_tests.sh incl. frontend QA)

## Next

WAT MD&A heading_unparsed (1 row); human-label pack; Nebius AI Cloud
extraction rerun on same sample after 3 Jan proof, comparing
insufficient reasons like-for-like (a real model should turn some
no_keyword_match / short_section rows into cited signals, while
no_material_change should stay a no-change observation).
