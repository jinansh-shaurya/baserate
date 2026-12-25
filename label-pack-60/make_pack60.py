"""Phase 16: generate the 60-filing blind human-label pack.

Implements baserate-phase15-label-pack-plan.md exactly:
  Stage A: 20 filings, BOTH labellers label all 20 (agreement core,
           kappa >= 0.4 gate before Stage B is released).
  Stage B: 40 more filings, single-labelled, 20 disjoint each.
Drawn ONLY from the phase-14 sample_500.json so human labels, mock
output, and the future Nebius rerun score identical filings.

Blinding (the whole point):
  Sheets contain filing metadata + EDGAR link + blank label fields ONLY.
  No mock status (ok/insufficient_evidence/section_missing), no mock
  categories/quotes, no sector-stratum hints, no stage assignment of the
  other labeller. Stage A and Stage B are separate files so Stage B can
  be withheld until the kappa gate passes. assert_no_leak() scans every
  sheet for forbidden keys/values before anything is written.

Selection: deterministic seed, stratified by year band
(2016-18/2019-21/2022-24/2025-26) x base form (10-K/10-Q) with sector
spread, <=1 filing per ticker in Stage A and <=1 per ticker per
labeller in Stage B; greedy also keeps all 60 tickers distinct when the
sample allows (stronger than the plan, recorded in the manifest).
Amendments eligible, flagged in manifest only. No redraws.

Usage: python3 make_pack60.py [--sample PATH] [--seed STR] [--force]
Refuses to overwrite any sheet that already contains human labels.
Stdlib only. No network, no billing, no push.
"""
import argparse, hashlib, json, os, random
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SAMPLE = os.path.join(
    HERE, "..", "baserate-extraction", "output_phase14", "sample_500.json")
LABELLERS = ["jinansh", "shaurya"]
SEED = "phase16-20261225"
N_CORE, N_SPLIT_EACH = 20, 20

# Anything from the mock/model world that must never reach a sheet.
FORBIDDEN_KEYS = {"status", "extraction", "extraction_method", "categories",
                  "signal_count", "citations_total", "citations_verbatim",
                  "validator_valid", "sector", "sub_industry", "tier",
                  "stage", "is_amendment", "ledger_key", "excerpt_tokens"}
FORBIDDEN_VALUES = {"mock_keyword_pipeline", "section_missing",
                    "insufficient_evidence_section"}  # note: bare
# "insufficient_evidence" IS the blank overall_uncertainty default, so it
# is allowed only in that field (checked structurally in assert_no_leak).
SHEET_FILING_KEYS = {"accession", "ticker", "form", "filed_at",
                     "report_date", "edgar_url", "overall_uncertainty",
                     "minutes_spent", "notes", "signals"}


def year_band(year):
    return ("2016-2018" if year <= 2018 else "2019-2021" if year <= 2021
            else "2022-2024" if year <= 2024 else "2025-2026")


def base_form(form):
    return form.replace("/A", "")


def _pick(pool, n, rng, used_tickers, hard_ticker_exclusion):
    """Greedy stratified pick: minimise band/form/sector imbalance vs the
    pool proportions; seeded tie-break; ticker cap is hard within the
    pick, and (if hard_ticker_exclusion) vs used_tickers too."""
    total = len(pool)
    band_target = {b: n * c / total for b, c in
                   Counter(year_band(int(r["filing_date"][:4]))
                           for r in pool).items()}
    form_target = {f: n * c / total for f, c in
                   Counter(base_form(r["form"]) for r in pool).items()}
    sector_target = {s: n * c / total for s, c in
                     Counter(r["sector"] for r in pool).items()}
    order = sorted(pool, key=lambda r: r["accession"])
    rng.shuffle(order)
    tie = {r["accession"]: i for i, r in enumerate(order)}
    picked, picked_tickers = [], set()
    remaining = list(pool)
    while len(picked) < n:
        bc = Counter(year_band(int(r["filing_date"][:4])) for r in picked)
        fc = Counter(base_form(r["form"]) for r in picked)
        sc = Counter(r["sector"] for r in picked)

        def cost(r):
            b = year_band(int(r["filing_date"][:4]))
            return (2.0 * max(0.0, bc[b] + 1 - band_target.get(b, 0))
                    + 2.0 * max(0.0, fc[base_form(r["form"])] + 1
                                - form_target.get(base_form(r["form"]), 0))
                    + 1.0 * max(0.0, sc[r["sector"]] + 1
                                - sector_target.get(r["sector"], 0))
                    + (5.0 if r["ticker"] in used_tickers else 0.0))

        cands = [r for r in remaining
                 if r["ticker"] not in picked_tickers
                 and not (hard_ticker_exclusion
                          and r["ticker"] in used_tickers)]
        if not cands:  # relax cross-stage ticker exclusion, never the cap
            cands = [r for r in remaining
                     if r["ticker"] not in picked_tickers]
        if not cands:
            raise ValueError(f"cannot pick {n} filings with ticker cap")
        best = min(cands, key=lambda r: (cost(r), tie[r["accession"]]))
        picked.append(best)
        picked_tickers.add(best["ticker"])
        remaining.remove(best)
    return picked


def select(rows, seed=SEED):
    """Return (core20, split_jinansh20, split_shaurya20), disjoint."""
    rng = random.Random(seed)
    core = _pick(rows, N_CORE, rng, used_tickers=set(),
                 hard_ticker_exclusion=True)
    used_acc = {r["accession"] for r in core}
    used_tickers = {r["ticker"] for r in core}
    splits = {}
    for lab in LABELLERS:
        pool = [r for r in rows if r["accession"] not in used_acc]
        splits[lab] = _pick(pool, N_SPLIT_EACH, rng, used_tickers,
                            hard_ticker_exclusion=True)
        used_acc |= {r["accession"] for r in splits[lab]}
        used_tickers |= {r["ticker"] for r in splits[lab]}
    return core, splits["jinansh"], splits["shaurya"]


def sheet(labeller, pack_id, stage_label, filings, seed):
    order = list(filings)
    # Deterministic per-labeller shuffle (string seed; hash() is salted).
    random.Random(f"{seed}:{labeller}:{stage_label}").shuffle(order)
    return {
        "labeller": labeller, "pack_id": pack_id,
        "labelled_at": "FILL_ME_ISO_DATE",
        "blind_attestation": "I labelled alone, without seeing the other "
                             "labeller's answers or any model extraction.",
        "filings": [{
            "accession": f["accession"], "ticker": f["ticker"],
            "form": f["form"], "filed_at": f["filing_date"],
            "report_date": f.get("report_date"),
            "edgar_url": f.get("url"),
            "overall_uncertainty": "insufficient_evidence",
            "minutes_spent": None, "notes": "", "signals": [],
        } for f in order],
    }


def assert_no_leak(sheet_data):
    """Raise AssertionError if a sheet carries any mock/model trace."""
    def walk(obj, path=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                assert k not in FORBIDDEN_KEYS, f"forbidden key {k} at {path}"
                walk(v, f"{path}.{k}")
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk(v, f"{path}[{i}]")
        elif isinstance(obj, str):
            assert obj not in FORBIDDEN_VALUES, f"forbidden value at {path}"
            assert "mock" not in obj.lower(), f"mock trace at {path}: {obj}"
    walk(sheet_data)
    for f in sheet_data["filings"]:
        assert set(f) == SHEET_FILING_KEYS, f"sheet filing keys {set(f)}"
        assert f["signals"] == [], "blank sheet must have no signals"
        assert f["overall_uncertainty"] == "insufficient_evidence"


def _manifest_entry(r, stage, labeller=None):
    e = {"accession": r["accession"], "ticker": r["ticker"],
         "form": r["form"], "filed_at": r["filing_date"],
         "report_date": r.get("report_date"), "sector": r["sector"],
         "year_band": year_band(int(r["filing_date"][:4])),
         "is_amendment": bool(r.get("is_amendment")),
         "edgar_url": r.get("url"), "stage": stage}
    if labeller:
        e["assigned_labeller"] = labeller
    return e


def build(rows, seed=SEED):
    core, split_j, split_s = select(rows, seed)
    pack_id = f"label60-{seed}"
    sheets = {
        "labels_jinansh_stageA.json": sheet("jinansh", pack_id, "A", core, seed),
        "labels_shaurya_stageA.json": sheet("shaurya", pack_id, "A", core, seed),
        "labels_jinansh_stageB.json": sheet("jinansh", pack_id, "B", split_j, seed),
        "labels_shaurya_stageB.json": sheet("shaurya", pack_id, "B", split_s, seed),
    }
    for s in sheets.values():
        assert_no_leak(s)
    all60 = core + split_j + split_s
    manifest = {
        "pack_id": pack_id, "seed": seed, "phase": 16,
        "plan": "../baserate-phase15-label-pack-plan.md",
        "source_sample": "baserate-extraction/output_phase14/sample_500.json",
        "source_sample_sha256": None,  # filled by main() from disk
        "design": {"stageA_core_double_labelled": len(core),
                   "stageB_split_each": N_SPLIT_EACH,
                   "total_filings": len(all60),
                   "per_labeller_load": N_CORE + N_SPLIT_EACH,
                   "kappa_gate_stageA": 0.4,
                   "stageB_released_only_if_kappa_gate_passes": True},
        "composition": {
            "distinct_tickers": len({r["ticker"] for r in all60}),
            "sectors": dict(sorted(Counter(r["sector"] for r in all60).items())),
            "year_bands": dict(sorted(Counter(
                year_band(int(r["filing_date"][:4])) for r in all60).items())),
            "forms": dict(sorted(Counter(r["form"] for r in all60).items())),
            "amendments": sum(1 for r in all60 if r.get("is_amendment")),
            "core_distinct_tickers": len({r["ticker"] for r in core}),
            "core_sectors": len({r["sector"] for r in core}),
        },
        "blinding": "sheets: metadata+EDGAR+blank fields only; no mock "
                    "status/categories/quotes; assert_no_leak enforced; "
                    "manifest is coordinator-only (stage/sector/amendment)",
        "filings": ([_manifest_entry(r, "A") for r in core]
                    + [_manifest_entry(r, "B", "jinansh") for r in split_j]
                    + [_manifest_entry(r, "B", "shaurya") for r in split_s]),
    }
    return manifest, sheets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", default=DEFAULT_SAMPLE)
    ap.add_argument("--seed", default=SEED)
    ap.add_argument("--force", action="store_true",
                    help="overwrite labelled sheets (destroys human work)")
    args = ap.parse_args()
    raw = open(args.sample, "rb").read()
    rows = json.loads(raw)
    manifest, sheets = build(rows, args.seed)
    manifest["source_sample_sha256"] = hashlib.sha256(raw).hexdigest()
    for name, data in sheets.items():
        path = os.path.join(HERE, name)
        if os.path.exists(path) and not args.force:
            try:
                old = json.load(open(path))
                if any(f.get("signals") for f in old.get("filings", [])):
                    print(f"REFUSING to overwrite labelled {path}")
                    return 1
            except Exception:
                pass
    json.dump(manifest, open(os.path.join(HERE, "pack60_manifest.json"), "w"),
              indent=2)
    for name, data in sheets.items():
        json.dump(data, open(os.path.join(HERE, name), "w"), indent=2)
        print(f"wrote {name} ({len(data['filings'])} filings)")
    c = manifest["composition"]
    print(f"pack {manifest['pack_id']}: 60 filings, "
          f"{c['distinct_tickers']} tickers, {len(c['sectors'])} sectors, "
          f"bands={c['year_bands']}, forms={c['forms']}, "
          f"amendments={c['amendments']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
