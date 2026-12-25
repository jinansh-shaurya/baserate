#!/usr/bin/env python3
"""Phase 16: inject calibrated ranges into frontend/data.json.

Repo copy: reads docs/phase16/calibration_63.json, updates only this
repo's frontend/data.json. Idempotent.

Keeps raw historical quantiles (descriptive, correct in-sample) and adds
a clearly-labelled calibrated filing-event range per horizon from
calibration_63.json. UI copy must distinguish the two.
"""
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CAL = json.loads((REPO / "docs/phase16/calibration_63.json").read_text())
CHOSEN = CAL["chosen_variant"]
DEMO = CAL["demo_calibrated_ranges"]
BY_H = CAL["variants"][CHOSEN]["by_horizon"]
NOTE = (
    f"Calibrated ranges: {CHOSEN} (all-days rolling-5y quantiles + online "
    f"conformal widening, leakage-purged). Filing-event backtest on 63 "
    f"tickers: 80% range covered {CAL['variants'][CHOSEN]['overall']['coverage_80']:.1%}, "
    f"middle half covered {CAL['variants'][CHOSEN]['overall']['coverage_50']:.1%} "
    f"(nominal 80%/50% -- still slightly under, h1 weakest). Raw p25-p75 "
    f"are unconditional historical quantiles, not filing-event predictions. "
    f"Historical ranges, not a forecast. Not financial advice."
)

for rel in ("frontend/data.json",):
    path = REPO / rel
    data = json.loads(path.read_text())
    data["calibrationNote"] = NOTE
    data["calibrationMethod"] = CHOSEN
    for ticker, t in data["tickers"].items():
        if ticker not in DEMO:
            continue
        for r in t["ranges"]:
            d = DEMO[ticker][str(r["days"])]
            cal = d["calibrated_pct"]
            r["calibrated"] = {
                "method": CHOSEN,
                "typical": round(d["typical_abs_move_pct"], 1),
                "middleHalf": [round(cal["0.25"], 1), round(cal["0.75"], 1)],
                "range80": [round(cal["0.1"], 1), round(cal["0.9"], 1)],
                "nWindows": d["n_windows"],
                "backtestCoverage50": BY_H[str(r["days"])]["coverage_50"],
                "backtestCoverage80": BY_H[str(r["days"])]["coverage_80"],
            }
        # Verdict mentions the raw 20d middle half; point it at calibrated.
        cal20 = DEMO[ticker]["20"]["calibrated_pct"]
        t["verdict"] = re.sub(
            r"(?:calibrated )?middle half of months [^,()]+(?:\s*\(filing-event backtest covered \d+% at nominal 50%\))*",
            f"calibrated middle half of months {cal20['0.25']:+.1f}% to "
            f"{cal20['0.75']:+.1f}% (filing-event backtest covered "
            f"{BY_H['20']['coverage_50']:.0%} at nominal 50%)",
            t["verdict"])
    path.write_text(json.dumps(data, indent=2) + "\n")
    print("updated", rel)
print(NOTE)
