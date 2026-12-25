# BaseRate label-pack-60 scoring — pre-registration (phase 16)

Frozen **25 Dec 2026**, before any human labels and before any Nebius
extraction output exists. Implemented in `scoring.py`; the `SPEC` dict
there is SHA-256-hashed into every report. Changing any rule below
after labels/model output exist requires a dated spec v2 written
*before* re-scoring, with v1 results still reported. No silent edits.

## Pack (generated, `pack60_manifest.json`)

60 filings drawn only from phase-14 `sample_500.json`
(seed `phase16-20261225`, sample SHA-256 in manifest; no redraws):

- **Stage A core: 20 filings, both Jinansh and Shaurya label all 20.**
  Year bands 2016–18/2019–21/2022–24/2025–26 = 5/5/6/4; forms
  15× 10-Q + 5× 10-K; 20 distinct tickers; all 11 sectors.
- **Stage B split: 40 filings, 20 disjoint each**, single-labelled.
  Load per person 40 filings ≈ 6–7 h at the 10-min cap.
- Whole pack: 60 distinct tickers, 11 sectors, bands 15/15/18/12,
  forms 45× 10-Q / 13× 10-K / 2× 10-K/A (amendments kept, flagged in
  manifest only). Mock failure strata not oversampled (test-enforced).

## Blinding

Sheets = metadata + EDGAR link + blank fields only. No mock status
(`ok`/`insufficient_evidence`/`section_missing`), categories, quotes,
sector, or stage-of-other-labeller. `make_pack60.assert_no_leak`
enforces this structurally; Stage B sheets are separate files and are
**released only after the Stage A kappa gate passes**.

## Stage A gate

Cohen's kappa on `overall_uncertainty`, n=20, **≥ 0.4 releases
Stage B**. Below 0.4: adjudicate, fix the labelling guide, relabel
10 fresh filings, re-gate — do not push on. Kappa and signal F1 are
always reported **with n=20**, never as a bare percentage.
`scoring.py gate` refuses to run on unlabelled sheets.

## Gold labels

Adjudicated Stage A consensus (20) + Stage B single labels (40).
Stage B disagreements cannot be adjudicated; that cost is disclosed
wherever scores are reported (`by_gold_source` breakdown included).

## Model scoring (identical code for mock floor and Nebius)

- Model signals pooled across MD&A + Risk Factors (≤10/filing vs
  human ≤5): over-extraction is penalised in precision by design.
  A first-5 sensitivity is reported alongside, never instead.
- Match = same canonical category (validator aliases mapped:
  supply_constraints→supply_chain, liquidity_debt→liquidity,
  legal_regulatory→regulation, macro→other) **or** evidence-quote
  token-Jaccard ≥ 0.5; greedy best-first (`agreement.match_signals`).
- Precision/recall with **Wilson 95% intervals**; F1 with
  **filing-cluster bootstrap 95% CI** (2,000 resamples, seed 16).
- Model `overall_uncertainty` by frozen derivation: majority of
  wider/narrower signal effects; tie/none → `unchanged` if any
  signals else `insufficient_evidence`. Exact agreement + kappa vs
  gold, n=60.
- **Citation-validity gate ≥98% is separate**: evidence is the
  independent verbatim proof (`verify_citations.py`) on the same
  model output. Ledger-reported citation counts in the score report
  are a cross-check only.
- **Mock keyword extraction is the floor**, scored now with the same
  code once gold exists. If Nebius extraction cannot beat mock F1,
  that is a finding, not a reason to move the goalposts.
- Scores feed the 17 Jan gate as extraction-quality evidence alongside
  the A/B/C walk-forward result; neither alone ships tier B/C.

## Honesty limits (travel with every number)

60/500 filings labelled — sampling error reported via intervals.
Human labels are judgement: Stage A human–human kappa accompanies
every model-vs-human score. Current-constituent sample: survivorship
bias unchanged. No card, no billing, no model output in sheets. Ever.
