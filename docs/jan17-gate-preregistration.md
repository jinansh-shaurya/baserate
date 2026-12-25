# BaseRate Jan-17 gate — pre-registration (C vs B)

**Pre-registered:** 2026-12-25 · **Gate date:** 2027-01-17 ·
**Spec:** `baserate-jan17-c-vs-b` v1 · **Code:** `gate_jan17.py`
Spec SHA-256 `b3d2cf435fd19a955c8794a2e910f06a2da8808c482d094052172671daac0f76`;
model-identity SHA-256 `1fdbdfe7db2eee48c5635d36410b5e3a4258600ec4aacc57d0f5566529fc6c7d`
(computed in code, stored in every ledger entry; if this document and
the code ever disagree, the code hashes are what verification checks).

## Decision rule

**SHIP_C only if ALL of the following hold, else SHIP_B** (fail-closed:
missing metrics, identity mismatch, or a broken ledger can never ship C):

| Check | Rule |
|---|---|
| Primary | h=1 C beats B on CRPS by **≥1% relative** (`relative_diff ≤ −0.01`) |
| Primary | h=1 date-cluster bootstrap 95% CI **upper bound < 0** |
| Guard | h=5 C not materially worse: `relative_diff ≤ +0.005` |
| Guard | 80% coverage error of C within **0.05** of B's — overall, h=1, h=5 |
| Guard | C actually conditions: overall fallback rate **< 0.8** |
| Guard | h=1 paired sample **n ≥ 30** across **≥ 20** distinct dates |

Sign convention: negative `relative_diff` = C error lower than B =
improvement. CRPS is the quantile-grid proxy `2 × mean pinball` over
tau {.1,.25,.5,.75,.9}; its relative difference equals the relative
pinball difference exactly. Absolute values are labelled proxy, never
exact CRPS.

## Model identity (what B and C are)

- **A** same ticker+horizon past-outcome quantiles, pooled fallback.
- **B** A width scaled by same-signal conditional width ratio, shrunk
  toward 1.0 (log-space, k=20); median never moves.
- **C** B width scaled by same-signal **and** same-regime conditional
  width ratio, same shrinkage; fallback C→B→A, pooled ratio second.
- **Signal (today):** filing form (10-K vs 10-Q) — a *proxy*; historical
  filing content is not extracted yet.
- **Regime:** trailing-20d vol percentile tercile vs the ticker's own
  prior vols, point-in-time (≥60 prior obs).
- Walk-forward expanding, purged by explicit `outcome_end`;
  config min_train=30, min_conditional=8, embargo=0, shrinkage_k=20,
  no recency weighting.

**Identity rule:** if the Jan-17 C differs from this identity (e.g.
extracted filing signals replace the form proxy, or shrinkage/config
changes), the identity hash changes and ledger verification fails.
That is intentional: publish spec **v2 before running it**, with the
new identity, rather than relabelling the model after seeing results.

## Gate ledger

Append-only `gate_ledger.jsonl`, hash-chained (`prev_hash` +
`entry_hash` over canonical content). Each entry stores spec hash,
model-identity hash, data fingerprint (hash of the gated event set),
the full metric snapshot, per-check pass/fail, and the decision.
`verify_ledger()` recomputes the chain, both identity hashes, config
match, and the decision from the stored metrics alone — tampering with
metrics, decision, identity, or entry order is detected.

```bash
python3 gate_jan17.py                # dry-run on available real data + append ledger
python3 gate_jan17.py --verify-only  # audit the ledger
python3 -m unittest test_gate_jan17 -v
```

## Dry-run on available real data (2026-12-25, NOT the gate run)

3 tickers (NVDA/AAPL/JPM), 119 filing events, 267 evaluated
observations; B = filing form, C = form + vol-regime proxy.
Full output: `jan17_gate_real_results.json`; ledger entry 1.

- **Decision: SHIP_B**
- Primary FAIL: h1 C_vs_B relative CRPS-proxy diff **+0.38%**
  (C slightly *worse*; need ≤ −1%), CI95 [−0.000028, +0.000107]
  (upper bound not < 0)
- Guards all PASS: h5 −0.02%; coverage80 error C vs B overall
  −0.081 vs −0.088, h1 −0.115 vs −0.115, h5 −0.081 vs −0.081;
  C fallback rate 0.708; h1 n=89, 86 dates

Honest read: on today's proxy C there is no h1 improvement to ship.
The Jan-17 question stays open only for a *better-identified* C
(extracted signals, Shaurya-side scale) under a v2 pre-registration —
the bar itself (≥1% h1 CRPS, CI upper < 0, h5/coverage guards, else
SHIP_B) does not move.
