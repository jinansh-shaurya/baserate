# BaseRate phase 15 — human-label pack plan for the 500-filing sample

Written 25 Dec 2026, following phase 14
(`baserate-phase14-500-sample.md`). Planning only: no labels collected,
no Nebius spend, no card, no push/post/submit.

## Why this exists

Phase 14 produced a stratified 500-filing sample (63 tickers, all 11
sectors, 2016–2026) and proved the mock extraction plumbing on it:
725 ok / 211 insufficient_evidence / 64 section_missing of 1,000 section
rows, validator pass 100%, and an independent citation proof of
3,049/3,049 verbatim quotes. That proves citations are real. It proves
nothing about whether the *right* signals were extracted — mock keyword
categories are coarse and saturated. Only blind human labels can score
signal precision/recall, and extraction quality gates the 17 Jan A/B/C
go/no-go.

The existing ground-truth pack (`baserate-groundtruth/`, 15 filings,
NVDA/AAPL/JPM only) measures whether Jinansh and Shaurya agree with each
other. Its own honesty limit says agreement on 3 tickers does not prove
agreement across the S&P 500. Phase 14 removed the data excuse; this
plan widens the pack without pretending two students can blind-label
500 filings (500 × ~10 min ≈ 83 hours each if double-labelled — not
happening before 17 Jan, and rushed labels are worse than fewer careful
ones).

## Design: 60 filings, two stages

Drawn from the phase-14 `sample_500.json` only, so human labels, mock
output, and the future Nebius rerun all score the identical filings.

### Stage A — agreement core (20 filings, both label all 20)

- Stratified by year band (2016–18 / 2019–21 / 2022–24 / 2025–26) ×
  form (10-K / 10-Q), sector spread enforced, at most 1 filing per
  ticker, so the core spans 20 distinct tickers.
- Same blind protocol as `baserate-groundtruth/README.md`: metadata +
  EDGAR link only, shuffled order per labeller, no model output, no
  partner sheet, submit before either side runs agreement metrics.
- Gate: Cohen's kappa on overall_uncertainty ≥ 0.4 to proceed to
  Stage B. Below 0.4, adjudicate, fix the labelling guide, and relabel
  10 fresh filings before scaling — do not just push on.
- Report kappa and signal F1 **with n=20**, never as a bare percentage.

### Stage B — validation split (40 more filings, single-labelled)

- 20 filings each, disjoint, same stratification, at most 1 per ticker
  per labeller; tickers may repeat across labellers only if the sample
  forces it.
- Total load per person: 40 filings ≈ 6–7 hours at the 10-min cap,
  split over sittings before 17 Jan. Record `minutes_spent` honestly;
  it prices any later scale-up.
- 60 labelled filings should yield roughly 120–200 human signals,
  enough to estimate extraction precision/recall with a Wilson interval
  wide enough to be honest and narrow enough to gate on. Report the
  interval, not just the point estimate.

## Blinding rules specific to this sample

1. Sheets must not reveal phase-14 mock status. A filing the mock
   called `insufficient_evidence` (211 section rows, mostly 10-Q Risk
   Factors saying "no material changes") or `section_missing` (64 rows,
   concentrated in FDX/WFC/PPL/SNA/SBAC) must look identical to an `ok`
   one, or labellers anchor on the machine.
2. Do not oversample the failure strata in Stage A/B. The label pack
   estimates population precision/recall; the section-extractor fix for
   FDX/WFC/PPL-style filings is a separate engineering queue with its
   own spot-checks, not mixed into the validation sample.
3. Amendments (5 in the sample) are eligible but flagged in the
   manifest only; if one lands in the 60, keep it — excluding awkward
   cases after drawing is cherry-picking.
4. Seed, draw code version, and the accession list are recorded in the
   pack manifest before labelling starts. No redraws because a filing
   looks boring; boring filings are data (true negatives).

## Scoring, pre-registered before Nebius output exists

- Gold labels = adjudicated Stage A consensus + Stage B single labels
  (Stage B disagreements cannot be adjudicated; that is the cost of
  single-labelling, disclosed wherever scores are reported).
- Model scored against gold on: signal precision/recall/F1 (match =
  same category or quote overlap ≥ 0.5, per existing `agreement.py`
  definition), overall_uncertainty exact agreement, and the separate
  ≥98% citation-validity gate (already 100% on mock; must re-prove on
  Nebius output).
- Mock keyword extraction is scored too, as the floor. If Nebius
  extraction cannot beat the mock on F1, that is a finding, not a
  reason to move the goalposts.
- Scores feed the 17 Jan gate as extraction-quality evidence alongside
  the A/B/C walk-forward result; neither alone ships tier B/C.

## Sequence

1. Generate pack (manifest + two shuffled blank sheets) from
   `sample_500.json`; verify no mock fields leak into sheets.
2. Stage A labelling → agreement metrics → adjudication → guide fixes.
3. Stage B labelling (only if kappa gate passes).
4. Score mock now; score Nebius extraction on the same 60 after the
   3 Jan no-card proof, same ledger keys, like-for-like.
5. Report at 17 Jan gate with n, kappa, Wilson intervals, and the
   survivorship-bias caveat from phase 14 unchanged.

## Honesty limits

- 60 of 500 filings labelled: sampling error is real and reported.
- Human labels are judgement, not truth; kappa travels with every
  model-vs-human score shown to judges.
- Current-constituent sample: survivorship bias unchanged.
- No card, no billing, no model output in the sheets. Ever.
