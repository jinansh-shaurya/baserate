#!/usr/bin/env python3
"""Demo data.json QA: 503 calibrated, filing/8-K tiers honest.

Phase 24 generalised this from '63 rich + 440 metadata-only' to
dynamic counts: rich = tickers with a latest8k tier; none_yet tickers
must have no signals and no 8-K tier; extracted tickers are mock
labelled with cited signals (0-4 periodic, 0-6 8-K).
"""
import json
import sys
from collections import Counter
from pathlib import Path

path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("frontend/data.json")
d = json.loads(path.read_text())
assert not d.get("sample") and "sampleSignals" not in d
assert len(d["tickers"]) == 503 and d["tickerCount"] == 503
rich = {s: t for s, t in d["tickers"].items() if t.get("latest8k")}
none = {s: t for s, t in d["tickers"].items()
        if t.get("extractionMethod") == "none_yet"}
assert d.get("richTickerCount", len(rich)) == len(rich)
assert d.get("extractionCounts", {}).get("none_yet", len(none)) == len(none)
for sym, t in d["tickers"].items():
    f = t["filing"]
    assert f and f["filed"] <= d["asOf"], sym
    assert f["accession"].replace("-", "") in f["edgarUrl"].replace("-", ""), sym
    assert [r["days"] for r in t["ranges"]] == [1, 5, 20], sym
    for r in t["ranges"]:
        c = r["calibrated"]
        assert c["method"] == "alldays_rolling5y_conformal", sym
        assert c["range80"][0] <= c["middleHalf"][0] <= c["middleHalf"][1] <= c["range80"][1], sym
    meta = t["analogueMeta"]
    assert "not by filing content" in t["analogueSummary"], sym
    if meta["status"] == "not_computed_yet":
        assert t["widthTested"] is False and t["analogues"] == [], sym
    else:
        assert meta["method"] == "filing_event_form_vol_phase18", sym
        assert (meta["status"] == "ok") == bool(t.get("widthTested")), sym
        if meta["verdict"] not in ("wider", "narrower"):
            assert meta["appliedScale"] == 1.0, sym
    assert all(a["ticker"] == sym for a in t["analogues"]), sym
    if sym in none:
        assert t["signals"] == [] and not t.get("latest8k"), sym
        continue
    exp = "mock_keyword_pilot" if sym in {"NVDA", "AAPL", "JPM"} \
        else "mock_keyword_pipeline"
    assert t.get("extractionMethod") == exp, sym
    assert len(t["signals"]) <= 4, sym
    assert all(sg["accession"] == f["accession"] and sg["quote"]
               and "not Nebius" in sg["citationNote"]
               for sg in t["signals"]), sym
    if sym not in rich:
        continue
    k = t["latest8k"]
    assert [x["tier"] for x in t["evidenceTiers"]] == \
        ["periodic_10k_q", "current_8k"], sym
    assert k["filing"]["type"] == "8-K" and k["filing"]["filed"] <= d["asOf"]
    assert k["widthTested"] is False, sym
    assert len(k["signals"]) <= 6, sym
    assert all(sg["accession"] == k["filing"]["accession"] and sg["quote"]
               for sg in k["signals"]), sym
    assert (k["status"] == "ok") == bool(k["signals"]), sym
c = Counter(t["analogueMeta"]["status"] for t in d["tickers"].values())
k8 = Counter(t["latest8k"]["status"] for t in rich.values())
print(f"frontend/data.json QA pass: 503 tickers calibrated, "
      f"{len(rich)} with 8-K tier {dict(k8)}, {len(none)} none_yet, "
      f"analogues {dict(c)}")
