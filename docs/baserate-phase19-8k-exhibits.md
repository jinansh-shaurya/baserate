# BaseRate phase 19 — furnished 8-K exhibits 2.02/7.01 (25 Dec 2026)

No card/billing. Phase 18's disclosed gap ("furnished exhibits not
fetched") is closed for the same 63 latest 8-Ks: exhibit evidence
joins the `current_8k` tier, labelled by source document; periodic
filing/signals/verdict/analogues untouched (verified byte-equal per
ticker vs pre-phase-19 data), 8-K width effect still untested.

## Fetch (polite, resumable)

`baserate-extraction/phase19_8k_exhibits.py` (copied to
`baserate-repo/scripts/`): of 63 latest 8-Ks, **33 carry Item 2.02
(21) and/or 7.01 (16)**; 30 recorded `not_applicable`. For the 33:
EDGAR filing index parsed for EX-99.x rows, exhibits fetched at
≤3 req/s, identifying UA, sec.gov only, resumable caches
(`baserate-data/output/phase19/`, ~43 MB local — do not commit).
Initial run: 33 indexes + 39 exhibits = **72 network requests,
0 failures**; reruns fully cached/offline (report.json then shows
cached counts). No PDF exhibits encountered (code records
`unsupported_pdf` if one appears).

- **39 exhibits**: EX-99.1×30, EX-99.2×5, EX-99×3, EX-99.3×1.
- Exhibit-to-item mapping is by filing items, not proven per exhibit.

## Mock extraction + citations

Mock keyword extraction (`mock_keyword_8k_exhibit`, not Nebius),
same category families as phase 18 plus exhibit boilerplate filters
(call/webcast logistics, non-GAAP reconciliation preambles, contact
blocks, page/table headers, company blurbs) and sentence-quality
gates (8–60 words, digit/caps ratios). Validator-gated per exhibit
against its full text; category deduped per ticker across exhibits
(first exhibit wins) for the demo.

- Per ticker: **28 ok / 5 insufficient_evidence** (APO, HPQ, SBAC,
  SYK, WAB — small 7.01 officer-change exhibits with no surviving
  keyword sentence; reported, not padded).
- Per exhibit: 34 ok / 5 insufficient, validator **39/39**,
  citations **120/120 verbatim** (≤40 words, section
  `8-K Item 2.02 Exhibit 99.1` style).
- Categories: guidance 23, margins 19, liquidity 19, competition 18,
  capital_allocation 16, demand 14, regulation 7, litigation 4.
  Honest read: keyword categories on earnings releases are coarse
  (e.g. "competition" often = an acquisition mention); this is
  citation plumbing for Nebius extraction, not signal quality.

## Demo tier update

Both frontend copies (identical `data.json`): `latest8k` gains
`exhibits[]` metadata (label/filename/URL/bytes/sha256/status) and
`exhibitStatus`; signals merge exhibit-first + primary, cap 6,
each exhibit signal carries `sourceDocument` + `documentUrl` and
renders an "EDGAR exhibit" citation link. Tier status
**ok 18 → 41 / insufficient 45 → 22**; shown 8-K signals
**29 → 136** (109 exhibit + 27 primary; 2 primary displaced by the
cap). Stale "exhibits not fetched" copy removed everywhere
(data/app/index, both copies; evidenceTiers copy kept in sync).

## QA

- New `test_phase19_8k_exhibits.py` (extraction + repo copies):
  6 tests (index EX-99 parsing, furnished-item selection, verbatim
  + boilerplate filtering, insufficient state, tier merge/idempotence
  + periodic untouched, live 63-ticker invariants/counts).
- Phase-18 live test + both `run_tests.sh` QA updated for the
  exhibit method and exact counts (28/5/30, 41/22, 109+27).
- Repo suite: **279 tests OK** + 15 label-pack (4 skipped) +
  frontend QA; end-product: all suites OK incl. phase-19.
  HTTP smoke: index 200, served data 63 tickers / 109 exhibit signals.

## Next

Nebius extraction (post Jan-3 proof) rerun on primary + exhibits;
8-K width test only via pre-registered gate machinery; historical
8-K exhibit backfill only if the gate ever credits 8-K content.
