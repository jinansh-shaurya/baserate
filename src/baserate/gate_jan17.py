#!/usr/bin/env python3
"""BaseRate Jan-17 C-vs-B gate: pre-registration + identity-checked ledger.

Pre-registered 2026-12-25, before the 2027-01-17 gate run, so the ship
decision cannot be chosen after seeing the numbers:

  SHIP_C only if ALL hold, else SHIP_B:
    primary  h=1 C beats B on CRPS by >= 1% relative
             (relative_diff <= -0.01; negative = C error lower)
             AND the date-cluster bootstrap 95% CI upper bound < 0
    guard    h=5 C is not materially worse than B
             (relative_diff <= +0.005)
    guard    80% coverage error of C is within 0.05 of B's, overall
             and at h=1 and h=5 (C must not buy sharpness by
             under-covering)
    guard    C actually conditions: overall fallback_rate < 0.8
    guard    h=1 paired sample n >= 30 across >= 20 distinct dates

CRPS note: the harness emits mean pinball over tau {.1,.25,.5,.75,.9}.
CRPS = 2 * integral_0^1 pinball(tau) dtau, so 2*mean-pinball is the
quantile-grid CRPS proxy and its *relative* difference equals the
relative pinball difference exactly. The gate therefore reads
relative_diff as relative CRPS-proxy difference; absolute CRPS values
are reported as 2*pinball and labelled proxy, never exact CRPS.

Model identity: what "C" (and "B") *is* is part of the registration.
The identity block below pins the feature definition, width-only rule,
fallback chain, shrinkage and config. Its SHA-256 (canonical JSON) is
stored in every ledger entry. If the Jan-17 run uses a different C --
e.g. extracted filing signals instead of today's filing-form +
vol-regime proxy -- the identity hash changes, verification fails, and
the team must publish a new pre-registration version *before* running
it, not silently relabel the model after the fact.

Gate ledger: append-only JSONL, hash-chained (each entry carries
prev_hash and entry_hash over its canonical content). Verification
recomputes: chain links, spec hash, model-identity hash, and the gate
decision from the stored metric snapshot. Any tampering with metrics,
decision, identity or ordering fails verification. A failed identity
check can never produce SHIP_C: it forces SHIP_B with the failure
recorded (fail-closed).

Stdlib only, offline, no billing. Sign convention everywhere:
negative relative_diff = C error lower than B = improvement.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

GATE_SPEC = {
    "spec_id": "baserate-jan17-c-vs-b",
    "spec_version": 1,
    "pre_registered_on": "2026-12-25",
    "gate_date": "2027-01-17",
    "decision_default": "SHIP_B",
    "decision_if_all_pass": "SHIP_C",
    "primary": {
        "horizon_days": 1,
        "comparison": "C_vs_B",
        "metric": "crps_proxy_relative_diff",
        "metric_definition": "2*mean pinball over tau {.1,.25,.5,.75,.9}; "
                             "relative diff equals relative pinball diff",
        "min_relative_improvement": 0.01,
        "require_ci95_upper_below": 0.0,
        "ci_method": "date-cluster block bootstrap 95% (eval_harness)",
    },
    "guards": {
        "h5_max_relative_worsening": 0.005,
        "coverage80_error_tolerance_vs_b": 0.05,
        "coverage_scopes": ["overall", "h1", "h5"],
        "max_c_fallback_rate_exclusive": 0.8,
        "min_h1_paired_n": 30,
        "min_h1_distinct_dates": 20,
    },
    "sign_convention": "negative relative_diff = C error lower (improvement)",
}

# What B and C *are* for this registration. Changing any field changes
# the identity hash and invalidates entries made under this version.
MODEL_IDENTITY = {
    "tier_a": "same ticker+horizon past-outcome quantiles, pooled fallback",
    "tier_b": "A width scaled by same-signal conditional width ratio, "
              "shrunk toward 1.0 (log-space, k=20); median unchanged",
    "tier_c": "B width scaled by same-signal AND same-regime conditional "
              "width ratio, shrunk toward 1.0 (log-space, k=20); "
              "median unchanged; fallback C->B->A, pooled ratio second",
    "signal_definition": "filing form (10-K vs 10-Q) -- PROXY: historical "
                         "filing content not extracted yet",
    "regime_definition": "trailing-20d vol percentile tercile vs ticker's "
                         "own prior vols, point-in-time (>=60 prior obs)",
    "taus": [0.10, 0.25, 0.50, 0.75, 0.90],
    "walk_forward": "expanding, purged by explicit outcome_end trading day",
    "config": {"min_train": 30, "min_conditional": 8, "embargo_days": 0,
               "shrinkage_k": 20.0, "recency_half_life_days": None},
}


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def sha256_of(obj) -> str:
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


SPEC_HASH = sha256_of(GATE_SPEC)
MODEL_IDENTITY_HASH = sha256_of(MODEL_IDENTITY)


def data_fingerprint(observations) -> str:
    """Hash the evaluated event set so a ledger entry is tied to its data.

    Only identity fields (event, ticker, horizon, date, signal, regime),
    not outcomes -- the fingerprint proves *which* events were gated.
    """
    rows = sorted(
        [o.event_id, o.ticker, o.horizon_days, o.date, o.signal, o.regime]
        for o in observations)
    return sha256_of(rows)


def _check(name, passed, detail):
    return {"check": name, "passed": bool(passed), "detail": detail}


def jan17_gate(result: dict) -> dict:
    """Apply the pre-registered rule to an eval_harness result dict.

    Fail-closed: any missing metric is a failed check -> SHIP_B.
    """
    spec, guards = GATE_SPEC, GATE_SPEC["guards"]
    by_h = result.get("comparisons_by_horizon") or {}
    tiers = result.get("tiers") or {}
    tiers_by_h = result.get("by_horizon") or {}
    h1 = (by_h.get("1") or {}).get("C_vs_B") or {}
    h5 = (by_h.get("5") or {}).get("C_vs_B") or {}
    checks = []

    rel1, ci1 = h1.get("relative_diff"), h1.get("ci95")
    checks.append(_check(
        "primary_h1_crps_improvement_ge_1pct",
        rel1 is not None and rel1 <= -spec["primary"]["min_relative_improvement"],
        f"h1 C_vs_B relative CRPS-proxy diff={rel1} "
        f"(need <= -0.01; negative = C better)"))
    checks.append(_check(
        "primary_h1_ci95_upper_below_0",
        bool(ci1) and ci1[1] < 0,
        f"h1 C_vs_B CI95={ci1} (need upper < 0)"))
    checks.append(_check(
        "guard_h5_not_materially_worse",
        h5.get("relative_diff") is not None
        and h5["relative_diff"] <= guards["h5_max_relative_worsening"],
        f"h5 C_vs_B relative diff={h5.get('relative_diff')} "
        f"(need <= +0.005) CI95={h5.get('ci95')}"))
    for scope, c_tier, b_tier in (
            ("overall", tiers.get("C") or {}, tiers.get("B") or {}),
            ("h1", (tiers_by_h.get("1") or {}).get("C") or {},
             (tiers_by_h.get("1") or {}).get("B") or {}),
            ("h5", (tiers_by_h.get("5") or {}).get("C") or {},
             (tiers_by_h.get("5") or {}).get("B") or {})):
        cov_c = c_tier.get("coverage_error_80")
        cov_b = b_tier.get("coverage_error_80")
        checks.append(_check(
            f"guard_coverage80_{scope}",
            cov_c is not None and cov_b is not None
            and cov_c >= cov_b - guards["coverage80_error_tolerance_vs_b"],
            f"{scope} coverage_error_80 C={cov_c} B={cov_b} "
            f"(need C >= B - 0.05)"))
    fb = (tiers.get("C") or {}).get("fallback_rate")
    checks.append(_check(
        "guard_c_actually_conditions",
        fb is not None and fb < guards["max_c_fallback_rate_exclusive"],
        f"C fallback_rate={fb} (need < 0.8)"))
    checks.append(_check(
        "guard_h1_sample_size",
        (h1.get("n") or 0) >= guards["min_h1_paired_n"]
        and (h1.get("n_dates") or 0) >= guards["min_h1_distinct_dates"],
        f"h1 paired n={h1.get('n')} n_dates={h1.get('n_dates')} "
        f"(need n>=30, dates>=20)"))

    passed = all(c["passed"] for c in checks)
    return {
        "decision": "SHIP_C" if passed else "SHIP_B",
        "spec_id": spec["spec_id"], "spec_version": spec["spec_version"],
        "spec_hash": SPEC_HASH,
        "model_identity_hash": MODEL_IDENTITY_HASH,
        "checks": checks,
        "failed_checks": [c["check"] for c in checks if not c["passed"]],
        "h1_crps_proxy": _crps_proxy(tiers_by_h.get("1") or {}),
        "sign_convention": spec["sign_convention"],
    }


def _crps_proxy(tiers_at_horizon: dict) -> dict:
    out = {}
    for tier in ("B", "C"):
        pin = (tiers_at_horizon.get(tier) or {}).get("pinball")
        out[tier] = round(2 * pin, 6) if pin is not None else None
    return out


def metric_snapshot(result: dict) -> dict:
    """The exact metrics the decision was computed from (for re-verification)."""
    return {
        "tiers": result.get("tiers"),
        "by_horizon": result.get("by_horizon"),
        "comparisons_by_horizon": result.get("comparisons_by_horizon"),
        "n_observations": result.get("n_observations"),
        "n_evaluated": result.get("n_evaluated"),
        "config": result.get("config"),
    }


def identity_problems(entry: dict, expected_data_fingerprint: str | None = None):
    """Return list of identity mismatches; empty list = identity verified."""
    problems = []
    if entry.get("spec_hash") != SPEC_HASH:
        problems.append("spec_hash mismatch: entry was not made under the "
                        "pre-registered Jan-17 spec v1")
    if entry.get("model_identity_hash") != MODEL_IDENTITY_HASH:
        problems.append("model_identity_hash mismatch: B/C definition differs "
                        "from the registered identity (new pre-registration "
                        "version required before gating a different C)")
    cfg = (entry.get("metrics") or {}).get("config") or {}
    for key, want in MODEL_IDENTITY["config"].items():
        if cfg.get(key) != want:
            problems.append(f"config {key}={cfg.get(key)!r} != registered {want!r}")
    if cfg.get("taus") != MODEL_IDENTITY["taus"]:
        problems.append(f"config taus={cfg.get('taus')!r} != registered "
                        f"{MODEL_IDENTITY['taus']!r}")
    if expected_data_fingerprint is not None and \
            entry.get("data_fingerprint") != expected_data_fingerprint:
        problems.append("data_fingerprint mismatch: entry gated a different "
                        "event set than expected")
    if not entry.get("data_fingerprint"):
        problems.append("data_fingerprint missing")
    return problems


def make_ledger_entry(result: dict, fingerprint: str, run_label: str,
                      prev_hash: str | None = None) -> dict:
    gate = jan17_gate(result)
    entry = {
        "run_label": run_label,
        "spec_id": GATE_SPEC["spec_id"],
        "spec_version": GATE_SPEC["spec_version"],
        "spec_hash": SPEC_HASH,
        "model_identity_hash": MODEL_IDENTITY_HASH,
        "data_fingerprint": fingerprint,
        "metrics": metric_snapshot(result),
        "gate": gate,
        "decision": gate["decision"],
        "prev_hash": prev_hash,
    }
    problems = identity_problems(entry, fingerprint)
    if problems:  # fail-closed: identity failure can never ship C
        entry["decision"] = "SHIP_B"
        entry["identity_problems"] = problems
    entry["entry_hash"] = sha256_of(
        {k: v for k, v in entry.items() if k != "entry_hash"})
    return entry


def append_ledger(path, entry: dict) -> dict:
    """Append entry, chaining to the current tail. Returns stored entry."""
    path = Path(path)
    prev = None
    if path.exists() and path.read_text().strip():
        prev = json.loads(path.read_text().strip().splitlines()[-1])["entry_hash"]
    entry = dict(entry, prev_hash=prev)
    entry["entry_hash"] = sha256_of(
        {k: v for k, v in entry.items() if k != "entry_hash"})
    with path.open("a") as fh:
        fh.write(canonical(entry) + "\n")
    return entry


def verify_ledger(path) -> dict:
    """Recompute chain, identity hashes and decisions. Fail-closed report."""
    lines = [l for l in Path(path).read_text().splitlines() if l.strip()]
    entries, problems, prev = [], [], None
    for i, line in enumerate(lines):
        try:
            e = json.loads(line)
        except json.JSONDecodeError as exc:
            problems.append(f"entry {i}: invalid JSON ({exc})")
            continue
        entries.append(e)
        if e.get("prev_hash") != prev:
            problems.append(f"entry {i}: prev_hash chain broken")
        recomputed = sha256_of({k: v for k, v in e.items()
                                if k != "entry_hash"})
        if e.get("entry_hash") != recomputed:
            problems.append(f"entry {i}: entry_hash mismatch (tampered?)")
        for p in identity_problems(e):
            problems.append(f"entry {i}: {p}")
        # Decision must be reproducible from the stored metrics alone.
        redo = jan17_gate(e.get("metrics") or {})
        expected = "SHIP_B" if identity_problems(e) else redo["decision"]
        if e.get("decision") != expected:
            problems.append(f"entry {i}: decision {e.get('decision')!r} != "
                            f"recomputed {expected!r} from stored metrics")
        if (e.get("gate") or {}).get("failed_checks") != redo["failed_checks"]:
            problems.append(f"entry {i}: stored failed_checks do not match "
                            f"recomputation from stored metrics")
        prev = e.get("entry_hash")
    return {"n_entries": len(entries), "valid": not problems,
            "problems": problems,
            "decisions": [e.get("decision") for e in entries]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", default=None,
                    help="baserate-data/output dir (default: ../baserate-data/output)")
    ap.add_argument("--ledger", default=str(Path(__file__).with_name(
        "gate_ledger.jsonl")))
    ap.add_argument("--out", default=str(Path(__file__).with_name(
        "jan17_gate_real_results.json")))
    ap.add_argument("--run-label", default="real-data-dry-run-2026-12-25")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args(argv)

    if args.verify_only:
        print(json.dumps(verify_ledger(args.ledger), indent=2))
        return 0 if verify_ledger(args.ledger)["valid"] else 1

    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    try:
        from eval_harness import evaluate
        from real_abc_eval import build_observations
    except ImportError:  # repo layout
        from baserate.eval_harness import evaluate  # type: ignore
        sys.path.insert(0, str(here.parent.parent / "scripts"))
        from real_abc_eval import build_observations  # type: ignore

    candidates = [here.parent / "baserate-data" / "output",
                  here.parent.parent.parent / "baserate-data" / "output"]
    data_dir = args.data_dir or str(next(
        (c for c in candidates if c.exists()), candidates[0]))
    obs, excluded = build_observations(data_dir)
    result = evaluate(obs, **{k: v for k, v in MODEL_IDENTITY["config"].items()
                              if k != "recency_half_life_days"})
    fingerprint = data_fingerprint(obs)
    entry = append_ledger(args.ledger, make_ledger_entry(
        result, fingerprint, args.run_label))
    verification = verify_ledger(args.ledger)
    summary = {
        "method": "jan17_gate_dry_run_on_available_real_data_NOT_the_gate_run",
        "honesty": [
            "3 tickers NVDA/AAPL/JPM; B=filing form, C=form+vol-regime "
            "proxy (historical filing content not extracted yet)",
            "this dry-run does not decide Jan 17; it proves the gate + "
            "ledger machinery on today's real data",
            "prices Yahoo adjclose unofficial, licence check pending",
        ],
        "excluded_filings": excluded,
        "data_fingerprint": fingerprint,
        "gate": entry["gate"], "decision": entry["decision"],
        "ledger_entry_hash": entry["entry_hash"],
        "ledger_verification": verification,
        "metrics": entry["metrics"],
    }
    Path(args.out).write_text(json.dumps(summary, indent=2) + "\n")
    print(f"decision={entry['decision']} failed={entry['gate']['failed_checks']}")
    for c in entry["gate"]["checks"]:
        print(f"  [{'PASS' if c['passed'] else 'FAIL'}] {c['check']}: {c['detail']}")
    print(f"ledger {args.ledger}: {verification}")
    print(f"wrote {args.out}")
    return 0 if verification["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
