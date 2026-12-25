# BaseRate ground-truth labelling pack — Jinansh + Shaurya, blind

**Why:** extraction quality gates the 17 Jan A/B/C go/no-go. Before we score
the model against humans, the two humans must agree with *each other*.
This pack measures that. It is the concrete version of human tasks J5/S4
(`../baserate-human-tasks.md`), upgraded from "judge model output" to
independent extraction — judging model output anchors you to the model;
extracting blind is real ground truth.

## The pack (already generated)

- `pack_manifest.json` — 15 filings, stratified ticker × form × era from
  `../baserate-data/output/filings.jsonl` (NVDA/AAPL/JPM, 10-K + 10-Q,
  2016–2026). Regenerate: `python3 make_pack.py [--n 15] [--seed S]`
  (refuses to overwrite a sheet that already has labels).
- `labels_jinansh.json` / `labels_shaurya.json` — blank sheets. **Same 15
  filings, different shuffled order.** Metadata + EDGAR link only: no model
  extraction, no partner answers. That is the blinding — keep it that way.
- `schema.json` — the contract. `agreement.py` — validator + metrics.
- `examples/` — fictional DEMO sheets so you can see a filled example and
  run the metrics before labelling for real. Never mix DEMO into results.

## Blind protocol (non-negotiable, or the numbers are worthless)

1. Label **alone**. Don't look at the other sheet, don't discuss filings,
   don't peek at demo/extraction output for these accessions.
2. Same pack, own order. ~10 min/filing cap, ~2.5 h total; split over
   2–3 sittings. Record `minutes_spent` honestly — it prices the
   500-filing validation later.
3. Submit (commit/send) your sheet **before** either of you runs
   `agreement.py`. First submission locks; no edits after seeing metrics.
4. Then adjudicate together (below). Disagreements are the product:
   they rewrite this guide.

## How to label one filing (~10 min)

1. Open `edgar_url`. Read **MD&A** and **Risk Factors** only
   (10-K: Items 7 + 1A; 10-Q: Items 2 + 1A). Skim, don't memorise.
2. Ask: *vs the prior comparable filing, what changed that could make
   this stock's usual move range wider or narrower?* You are labelling
   **uncertainty width, not direction**. "Profits up" is not a signal;
   "guidance range widened / new litigation / supply constraint eased" is.
3. Record **0–5 signals**, most important first. Fewer, real signals beat
   five padded ones. Each signal:
   - `category`: guidance · demand · margins · liquidity · supply_chain ·
     regulation · litigation · competition · capital_allocation · other
   - `change_vs_prior`: new · increased · decreased · unchanged ·
     removed · unclear (use `unclear` freely — guessing poisons kappa)
   - `uncertainty_effect`: wider · narrower · unchanged · unclear
   - `section`: `MD&A` or `Risk Factors`
   - `evidence_quote`: **copy-paste verbatim**, ≤40 words. Never retype.
   - `summary`: ≤30 words, plain English, no buy/sell/will-rise language,
     every number in the summary must appear in the quote.
4. `overall_uncertainty`: wider / narrower / unchanged — your net call
   across signals. `insufficient_evidence` **only** if signals is empty.
5. `notes`: one line on anything ambiguous. Ambiguity notes are gold
   for the adjudication call.

Worked example (fictional): `examples/labels_demo_a.json`.

## Validate, then measure agreement

```bash
python3 agreement.py --validate labels_jinansh.json   # fix errors first
python3 agreement.py --validate labels_shaurya.json
python3 agreement.py labels_jinansh.json labels_shaurya.json --json agreement_report.json
python3 agreement.py examples/labels_demo_a.json examples/labels_demo_b.json  # dry run
python3 -m unittest test_agreement -v
```

Metrics reported: overall-uncertainty exact agreement + **Cohen's kappa**
(chance-corrected; ≥0.6 strong, 0.4–0.6 moderate, <0.4 = fix the guide
before scaling), per-filing category-set Jaccard, signal matching
(same category or quote overlap ≥0.5) with symmetric precision/recall/F1,
field agreement on matched signals, and a full disagreement list.
n=15 is small: always report metrics **with n**, never as a bare %.

## Adjudication (45 min call, after both submit)

1. Walk `disagreements` in `agreement_report.json`. For each: guide
   ambiguity, missed evidence, or genuine judgement call?
2. Write the ruling into this README as a labelling rule (dated).
3. Produce `labels_gold.json`: adjudicated consensus per filing. Only
   gold labels score the model (precision/recall vs extraction, and the
   ≥98% citation-validity gate stays a separate validator check).
4. Decide the scale-up: if kappa ≥0.4, split the 500-filing validation
   sample; if <0.4, relabel 10 fresh filings with the fixed guide first.

## Honesty limits

- 3 tickers only (current manifest) — agreement here does not prove
  agreement across the S&P 500. Widen tickers when Shaurya-side fetch lands.
- Human labels are judgement, not truth: report kappa/F1 alongside any
  model-vs-human score, every time judges see one.
- No card, no billing, no model output in the sheets. Ever.
