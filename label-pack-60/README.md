# BaseRate 60-filing blind label pack (phase 16)

Implements `../baserate-phase15-label-pack-plan.md`; scoring frozen in
`SCORING_PREREGISTRATION.md` before labels or Nebius output exist.
Labelling guide/schema/protocol: `../baserate-groundtruth/README.md`
(MD&A + Risk Factors only, width not direction, 0–5 signals, verbatim
quote ≤40 words, summary ≤30 words, no directional language).

## Files

- `pack60_manifest.json` — coordinator-only (seed, strata, stage
  assignment, amendment flags). Labellers don't need it.
- `labels_jinansh_stageA.json` / `labels_shaurya_stageA.json` — same
  20 core filings, different shuffled order. **Label these first.**
- `labels_jinansh_stageB.json` / `labels_shaurya_stageB.json` — 20
  disjoint filings each. **Do not start until the kappa gate passes.**
- `make_pack60.py` — regenerates deterministically (refuses to
  overwrite labelled sheets); `assert_no_leak` proves sheets carry no
  mock status/categories/quotes.
- `scoring.py` — Stage A kappa gate + pre-registered model scoring.
- `schema.json`, `test_pack60.py`.

## Sequence

1. Both label Stage A alone (~10 min/filing, record `minutes_spent`),
   submit before either runs metrics.
2. `python3 scoring.py gate labels_jinansh_stageA.json labels_shaurya_stageA.json`
   — kappa ≥0.4 (n=20) releases Stage B; below, adjudicate + fix
   guide + relabel 10 fresh first.
3. Adjudicate Stage A → `labels_gold_stageA.json`; label Stage B.
4. Score mock floor now, Nebius extraction after the 3 Jan proof, same
   60 filings, same code:
   `python3 scoring.py score --gold-a labels_gold_stageA.json --gold-b labels_jinansh_stageB.json labels_shaurya_stageB.json --ledger <ledger.jsonl> --method <method>`

```bash
python3 -m unittest test_pack60 -v
```
