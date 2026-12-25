"""Generate the blind ground-truth labelling pack from filings.jsonl.

Selects N filings stratified by ticker x form x era (deterministic seed),
then writes one blank label sheet per labeller containing the SAME filings
in a DIFFERENT shuffled order (order effects differ; content identical).
Sheets contain filing metadata + EDGAR link only -- NO model extraction,
NO other labeller's answers. That is the blinding.

Usage: python3 make_pack.py [--filings PATH] [--n 15] [--seed 20261225]
Writes pack_manifest.json, labels_jinansh.json, labels_shaurya.json
next to this script. Refuses to overwrite sheets that already contain
labelled signals (protects human work).
"""
import argparse, json, os, random
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILINGS = os.path.join(HERE, "..", "baserate-data", "output", "filings.jsonl")
LABELLERS = ["jinansh", "shaurya"]

def era(year):
    return "2016-2019" if year <= 2019 else "2020-2022" if year <= 2022 else "2023-2026"

def select(rows, n, seed):
    """Round-robin over (ticker, form, era) strata, seeded shuffle inside."""
    rng = random.Random(seed)
    strata = defaultdict(list)
    for r in rows:
        strata[(r["ticker"], r["form"], era(int(r["filing_date"][:4])))].append(r)
    for v in strata.values():
        v.sort(key=lambda r: r["accession"]); rng.shuffle(v)
    # Greedy balance: always draw from the stratum whose ticker/form/era is
    # currently least represented (seeded tie-break). Plain round-robin over
    # sorted keys starves late-alphabet tickers when n < #strata.
    from collections import Counter
    tie = {k: rng.random() for k in strata}
    picked = []
    while len(picked) < min(n, len(rows)):
        avail = [k for k, v in strata.items() if v]
        if not avail:
            break
        tc = Counter(p["ticker"] for p in picked)
        fc = Counter(p["form"] for p in picked)
        ec = Counter(era(int(p["filing_date"][:4])) for p in picked)
        k = min(avail, key=lambda k: (tc[k[0]], fc[k[1]], ec[k[2]], tie[k]))
        picked.append(strata[k].pop())
    return picked

def sheet(labeller, pack_id, filings, seed):
    order = list(filings)
    random.Random(seed + hash(labeller) % 10000).shuffle(order)
    return {
        "labeller": labeller, "pack_id": pack_id,
        "labelled_at": "FILL_ME_ISO_DATE",
        "blind_attestation": "I labelled alone, without seeing the other "
                             "labeller's answers or any model extraction.",
        "filings": [{
            "accession": f["accession"], "ticker": f["ticker"], "form": f["form"],
            "filed_at": f["filing_date"], "report_date": f.get("report_date"),
            "edgar_url": f.get("url"),
            "overall_uncertainty": "insufficient_evidence",
            "minutes_spent": None, "notes": "",
            "signals": [],
        } for f in order],
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--filings", default=DEFAULT_FILINGS)
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--seed", type=int, default=20261225)
    ap.add_argument("--force", action="store_true", help="overwrite labelled sheets")
    args = ap.parse_args()
    rows = [json.loads(l) for l in open(args.filings) if l.strip()]
    picked = select(rows, args.n, args.seed)
    pack_id = f"gt-{args.seed}-n{len(picked)}"
    manifest = {"pack_id": pack_id, "seed": args.seed, "n": len(picked),
                "source": os.path.relpath(args.filings, HERE),
                "stratification": "ticker x form x era round-robin",
                "filings": [{"accession": f["accession"], "ticker": f["ticker"],
                             "form": f["form"], "filed_at": f["filing_date"],
                             "edgar_url": f.get("url")} for f in
                            sorted(picked, key=lambda r: r["accession"])]}
    json.dump(manifest, open(os.path.join(HERE, "pack_manifest.json"), "w"), indent=2)
    for lab in LABELLERS:
        path = os.path.join(HERE, f"labels_{lab}.json")
        if os.path.exists(path) and not args.force:
            try:
                old = json.load(open(path))
                if any(f.get("signals") for f in old.get("filings", [])):
                    print(f"REFUSING to overwrite labelled {path} (use --force)")
                    continue
            except Exception:
                pass
        json.dump(sheet(lab, pack_id, picked, args.seed), open(path, "w"), indent=2)
        print(f"wrote {path}")
    print(f"pack {pack_id}: {len(picked)} filings, "
          f"tickers={sorted({f['ticker'] for f in picked})}, "
          f"forms={sorted({f['form'] for f in picked})}")

if __name__ == "__main__":
    main()
