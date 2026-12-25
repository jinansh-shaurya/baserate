#!/usr/bin/env python3
"""BaseRate analogue engine (stdlib only, no paid APIs).

Retrieves historically similar filing events by volatility regime + cited
signal categories, then compares the conditional outcome distribution with
the ticker's unconditional base rate.

Design rules (see README.md):
- Point-in-time: an event is usable only if it was filed before the query
  as-of date AND its outcome window had fully realised by then.
- Tiered retrieval: same ticker/same filing type -> same ticker -> sector
  peers -> broader universe. Composition is always disclosed.
- No forced matches: a maximum-distance cutoff plus effective-sample-size
  thresholds produce an honest "insufficient_cases" state.
- The verdict is about distribution *width* (wider / narrower / no clear
  change), never direction, price targets, or buy/sell advice.
- Case weights (distance kernel + group caps) are actually used: horizon
  statistics are weighted percentiles/medians, not raw counts.
- Missing data is not a match: a component present on one side only
  (vol, signals, filing type, sector, VIX) scores a neutral 0.5, and the
  result discloses whether signal matching really happened
  (`signal_matching.mode`), so vol-only matching cannot masquerade as
  signal-matched analogues.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Optional, Sequence

HORIZONS = (1, 5, 20)

# Evidence thresholds (effective sample size, not raw count).
MIN_EVENTS = 10          # below this: insufficient
MIN_N_EFF = 8.0          # below this: insufficient
EXPLORATORY_N_EFF = 15.0  # 8..15 exploratory (distribution, no verdict)
TAIL_N_EFF = 50.0        # p5/p95 only at/above this

WIDER_RATIO = 1.15
NARROWER_RATIO = 0.87
MAX_DISTANCE = 0.65
MAX_CASES = 50
TARGET_CASES = 15


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    # Accept ISO dates and datetimes (with optional Z).
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()


def add_business_days(start: date, n: int) -> date:
    """Approximate trading-day addition (Mon-Fri; holidays ignored)."""
    d, added = start, 0
    while added < n:
        d += timedelta(days=1)
        if d.weekday() < 5:
            added += 1
    return d


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile, q in [0, 100]."""
    if not values:
        raise ValueError("percentile of empty sequence")
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    rank = (q / 100.0) * (len(s) - 1)
    lo, hi = math.floor(rank), math.ceil(rank)
    if lo == hi:
        return float(s[int(rank)])
    return float(s[lo] + (s[hi] - s[lo]) * (rank - lo))


def effective_sample_size(weights: Sequence[float]) -> float:
    total = sum(weights)
    if total <= 0:
        return 0.0
    return (total * total) / sum(w * w for w in weights)


def weighted_percentile(values: Sequence[float], weights: Sequence[float],
                        q: float) -> float:
    """Weighted percentile (q in [0,100]), midpoint cumulative-weight method.

    Each observation sits at cumulative weight (cum_before + w/2) / total;
    linear interpolation between those points, clamped at the ends. With
    equal weights this matches the ordinary percentile closely.
    """
    if not values:
        raise ValueError("weighted_percentile of empty sequence")
    if len(values) != len(weights):
        raise ValueError("values/weights length mismatch")
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    if total <= 0:
        raise ValueError("weights must sum to a positive value")
    points, cum = [], 0.0
    for v, w in pairs:
        points.append(((cum + w / 2.0) / total * 100.0, float(v)))
        cum += w
    if q <= points[0][0]:
        return points[0][1]
    if q >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= q <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (q - x0) / (x1 - x0)
    return points[-1][1]  # unreachable


def normalise_signals(signals: Any) -> frozenset:
    """Accept ['guidance', ...], [{'category':..,'direction':..}], or a dict."""
    out = set()
    if not signals:
        return frozenset()
    if isinstance(signals, Mapping):
        items = [{"category": k, "direction": v} for k, v in signals.items()]
    else:
        items = list(signals)
    for item in items:
        if isinstance(item, Mapping):
            cat = str(item.get("category", "")).strip()
            direction = item.get("direction") or item.get("change_vs_prior")
            if cat:
                out.add(f"{cat}:{direction}" if direction else cat)
        elif item:
            out.add(str(item).strip())
    return frozenset(x for x in out if x)


# --------------------------------------------------------------------------- #
# Event model
# --------------------------------------------------------------------------- #
@dataclass
class FilingEvent:
    ticker: str
    filed_at: date
    sector: str = ""
    filing_type: str = ""
    accession: str = ""
    vol_20: Optional[float] = None          # trailing 20d realised vol (annualised or daily, consistent units)
    vol_percentile: Optional[float] = None  # 0..100 vs own history
    vix: Optional[float] = None
    signals: frozenset = frozenset()
    outcomes: dict = field(default_factory=dict)  # {1: ret, 5: ret, 20: ret} fractions
    outcome_end: Optional[date] = None      # explicit end of longest window, if known

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "FilingEvent":
        outcomes = {}
        for h in HORIZONS:
            for key in (h, str(h), f"return_{h}d", f"ret_{h}"):
                if key in (raw.get("outcomes") or {}):
                    outcomes[h] = float(raw["outcomes"][key])
                elif key in raw:
                    outcomes[h] = float(raw[key])
        return cls(
            ticker=str(raw["ticker"]).upper(),
            filed_at=parse_date(raw["filed_at"]),
            sector=str(raw.get("sector", "") or ""),
            filing_type=str(raw.get("filing_type", "") or raw.get("form", "") or ""),
            accession=str(raw.get("accession", "") or raw.get("event_id", "") or ""),
            vol_20=_opt_float(raw.get("vol_20")),
            vol_percentile=_opt_float(raw.get("vol_percentile")),
            vix=_opt_float(raw.get("vix")),
            signals=normalise_signals(raw.get("signals")),
            outcomes=outcomes,
            outcome_end=parse_date(raw["outcome_end"]) if raw.get("outcome_end") else None,
        )

    def realised_by(self, as_of: date, horizon: int = 20) -> bool:
        if self.outcome_end is not None:
            return self.outcome_end <= as_of
        # No explicit end: business-day approximation ignores market
        # holidays, which would put the end too early (look-ahead). Add a
        # conservative calendar buffer; callers with price history should
        # always pass the explicit outcome_end trading day.
        end = add_business_days(self.filed_at, horizon) + timedelta(days=7)
        return end <= as_of


def _opt_float(v: Any) -> Optional[float]:
    return None if v is None or v == "" else float(v)


# --------------------------------------------------------------------------- #
# Distance / retrieval
# --------------------------------------------------------------------------- #
@dataclass
class AnalogueConfig:
    max_distance: float = MAX_DISTANCE
    max_cases: int = MAX_CASES
    target_cases: int = TARGET_CASES
    bootstrap_iters: int = 500
    seed: int = 42
    # distance weights (renormalised over available components)
    w_vol: float = 0.35
    w_signal: float = 0.40
    w_filing: float = 0.10
    w_sector: float = 0.10
    w_vix: float = 0.05


def _vol_distance(a: FilingEvent, b: FilingEvent) -> Optional[float]:
    if a.vol_percentile is not None and b.vol_percentile is not None:
        return min(1.0, abs(a.vol_percentile - b.vol_percentile) / 100.0)
    if a.vol_20 and b.vol_20 and a.vol_20 > 0 and b.vol_20 > 0:
        return min(1.0, abs(math.log(a.vol_20 / b.vol_20)))
    return None


MISSING_COMPONENT = 0.5  # present on one side only: unknown, not a match


def distance(query: FilingEvent, event: FilingEvent, cfg: AnalogueConfig) -> float:
    parts: list[tuple[float, float]] = []  # (weight, component 0..1)
    vol = _vol_distance(query, event)
    if vol is not None:
        parts.append((cfg.w_vol, vol))
    elif (query.vol_percentile is None and query.vol_20 is None) != \
            (event.vol_percentile is None and event.vol_20 is None):
        parts.append((cfg.w_vol, MISSING_COMPONENT))
    if query.signals and event.signals:
        union = query.signals | event.signals
        jaccard = len(query.signals & event.signals) / len(union)
        parts.append((cfg.w_signal, 1.0 - jaccard))
    elif bool(query.signals) != bool(event.signals):
        # One side unextracted: unknown similarity, not zero similarity.
        parts.append((cfg.w_signal, MISSING_COMPONENT))
    for weight, qv, ev in ((cfg.w_filing, query.filing_type, event.filing_type),
                           (cfg.w_sector, query.sector, event.sector)):
        if qv and ev:
            parts.append((weight, 0.0 if qv == ev else 1.0))
        elif bool(qv) != bool(ev):
            parts.append((weight, MISSING_COMPONENT))
    if query.vix is not None and event.vix is not None:
        parts.append((cfg.w_vix, min(1.0, abs(query.vix - event.vix) / 20.0)))
    elif (query.vix is None) != (event.vix is None):
        parts.append((cfg.w_vix, MISSING_COMPONENT))
    if not parts:
        return 1.0
    return sum(w * c for w, c in parts) / sum(w for w, _ in parts)


def _tier(query: FilingEvent, event: FilingEvent) -> int:
    if event.ticker == query.ticker:
        return 1 if event.filing_type == query.filing_type else 2
    if query.sector and event.sector == query.sector:
        return 3
    return 4


def _reasons(query: FilingEvent, event: FilingEvent) -> list[str]:
    reasons = []
    if event.ticker == query.ticker:
        reasons.append("same ticker")
    elif query.sector and event.sector == query.sector:
        reasons.append(f"sector peer ({query.sector})")
    if query.filing_type and event.filing_type == query.filing_type:
        reasons.append(f"same filing type ({query.filing_type})")
    if (query.vol_percentile is not None and event.vol_percentile is not None
            and abs(query.vol_percentile - event.vol_percentile) <= 10):
        reasons.append("similar volatility percentile")
    shared = sorted(query.signals & event.signals)
    if shared:
        reasons.append("shared signals: " + ", ".join(shared))
    return reasons


def _cap_group_weights(cases: list[dict], key: str, max_share: float) -> None:
    """Scale down any group holding more than max_share of total weight."""
    groups = {c[key] for c in cases}
    if len(groups) <= 1:
        return
    for _ in range(10):  # iterate: capping one group raises others' share
        total = sum(c["weight"] for c in cases)
        if total <= 0:
            return
        by_group: dict[Any, float] = defaultdict(float)
        for c in cases:
            by_group[c[key]] += c["weight"]
        over = {g: w for g, w in by_group.items() if w / total > max_share}
        if not over:
            return
        for g, w in over.items():
            scale = (max_share * total) / w
            for c in cases:
                if c[key] == g:
                    c["weight"] *= scale


def retrieve(query: FilingEvent, events: Iterable[FilingEvent],
             as_of: date, cfg: AnalogueConfig) -> list[dict]:
    """Point-in-time, tiered retrieval. Returns scored case dicts."""
    # Eligibility first, then dedupe: a future/unrealised duplicate must
    # not block an earlier usable disclosure with the same accession.
    eligible: list[FilingEvent] = []
    for ev in events:
        if ev.ticker == query.ticker and ev.filed_at == query.filed_at:
            continue  # the query event itself
        if query.accession and ev.accession == query.accession:
            continue  # same filing (e.g. amendment): its outcome is the query's
        if ev.filed_at >= as_of or not ev.realised_by(as_of, max(HORIZONS)):
            continue  # look-ahead guard: outcome must be fully realised
        if not ev.outcomes:
            continue
        eligible.append(ev)
    seen: set[str] = set()
    pool: list[tuple[int, float, FilingEvent]] = []
    for ev in sorted(eligible, key=lambda e: e.filed_at):
        if ev.accession:
            if ev.accession in seen:
                continue  # dedupe amendments / repeated disclosures
            seen.add(ev.accession)
        d = distance(query, ev, cfg)
        if d <= cfg.max_distance:
            pool.append((_tier(query, ev), d, ev))

    # Expand tiers only as far as needed to reach the target pool size.
    selected: list[tuple[int, float, FilingEvent]] = []
    for tier in (1, 2, 3, 4):
        selected.extend(sorted([p for p in pool if p[0] == tier], key=lambda p: p[1]))
        if len(selected) >= cfg.target_cases:
            break
    selected = sorted(selected, key=lambda p: (p[0], p[1]))[: cfg.max_cases]

    cases = [{
        "ticker": ev.ticker, "sector": ev.sector, "filing_type": ev.filing_type,
        "filed_at": ev.filed_at.isoformat(), "accession": ev.accession,
        "tier": tier, "distance": round(d, 4),
        "weight": math.exp(-2.0 * d),
        "reasons": _reasons(query, ev),
        "signals": sorted(ev.signals),
        "outcomes": {str(h): ev.outcomes[h] for h in HORIZONS if h in ev.outcomes},
        "_event": ev,
    } for tier, d, ev in selected]

    _cap_group_weights(cases, "filed_at", 0.25)   # no crisis-date domination
    _cap_group_weights(cases, "ticker", 0.50)     # no single-ticker domination (peers)
    return cases


# --------------------------------------------------------------------------- #
# Distribution + verdict
# --------------------------------------------------------------------------- #
def _normalise_unconditional(unconditional: Optional[Mapping[str, Any]]) -> dict:
    """Accept {horizon: {median_abs_move|typical_abs_move, iqr}} or {horizon: [returns]}."""
    out: dict[int, dict] = {}
    if not unconditional:
        return out
    for h in HORIZONS:
        raw = unconditional.get(h, unconditional.get(str(h)))
        if raw is None:
            continue
        if isinstance(raw, Sequence) and not isinstance(raw, (str, Mapping)):
            vals = [float(x) for x in raw]
            out[h] = {"median_abs_move": statistics.median(abs(v) for v in vals),
                      "iqr": percentile(vals, 75) - percentile(vals, 25)}
        else:
            med = raw.get("median_abs_move", raw.get("typical_abs_move"))
            iqr = raw.get("iqr")
            if iqr is None and raw.get("p25") is not None and raw.get("p75") is not None:
                iqr = float(raw["p75"]) - float(raw["p25"])
            out[h] = {"median_abs_move": float(med) if med is not None else None,
                      "iqr": float(iqr) if iqr is not None else None}
    return out


def _bootstrap_ratio_ci(cases: list[dict], horizon: int,
                        unconditional_median_abs: float, cfg: AnalogueConfig) -> Optional[list]:
    vals = [(abs(c["_event"].outcomes[horizon]), c["weight"])
            for c in cases if horizon in c["_event"].outcomes]
    if len(vals) < 5 or not unconditional_median_abs:
        return None
    rng = random.Random(cfg.seed + horizon)  # decorrelate horizons
    population = [v for v, _ in vals]
    weights = [w for _, w in vals]
    ratios = []
    for _ in range(cfg.bootstrap_iters):
        # Uniform resample + weighted median: resampling proportional to
        # weight AND weighting again would double-count the weights.
        idx = [rng.randrange(len(population)) for _ in population]
        sample = [population[i] for i in idx]
        sample_w = [weights[i] for i in idx]
        ratios.append(weighted_percentile(sample, sample_w, 50)
                      / unconditional_median_abs)
    return [round(percentile(ratios, 2.5), 4), round(percentile(ratios, 97.5), 4)]


def _horizon_stats(cases: list[dict], horizon: int, unconditional: dict,
                   cfg: AnalogueConfig, allow_verdict: bool) -> Optional[dict]:
    vals = [c["_event"].outcomes[horizon] for c in cases if horizon in c["_event"].outcomes]
    weights = [c["weight"] for c in cases if horizon in c["_event"].outcomes]
    if not vals:
        return None
    n_eff = effective_sample_size(weights)
    total_w = sum(weights)
    median_abs = weighted_percentile([abs(v) for v in vals], weights, 50)
    p25 = weighted_percentile(vals, weights, 25)
    p75 = weighted_percentile(vals, weights, 75)
    stats = {
        "n": len(vals), "n_eff": round(n_eff, 2),
        "median": round(weighted_percentile(vals, weights, 50), 6),
        "p25": round(p25, 6), "p75": round(p75, 6),
        "iqr": round(p75 - p25, 6),
        "median_abs_move": round(median_abs, 6),
        "pct_up": round(100.0 * sum(w for v, w in zip(vals, weights) if v > 0)
                        / total_w, 1),
        "width_ratio": None, "width_ratio_ci": None, "verdict": "insufficient_cases",
    }
    if n_eff >= TAIL_N_EFF:
        stats["p10"] = round(weighted_percentile(vals, weights, 10), 6)
        stats["p90"] = round(weighted_percentile(vals, weights, 90), 6)
    base = unconditional.get(horizon, {})
    base_abs = base.get("median_abs_move")
    if base_abs:
        stats["pct_exceed_typical"] = round(
            100.0 * sum(w for v, w in zip(vals, weights) if abs(v) > base_abs)
            / total_w, 1)
        ratio = median_abs / base_abs
        ci = _bootstrap_ratio_ci(cases, horizon, base_abs, cfg)
        stats["width_ratio"] = round(ratio, 4)
        stats["width_ratio_ci"] = ci
        if not allow_verdict:
            stats["verdict"] = "exploratory"
        elif ratio >= WIDER_RATIO and ci and ci[0] > 1.0:
            stats["verdict"] = "wider"
        elif ratio <= NARROWER_RATIO and ci and ci[1] < 1.0:
            stats["verdict"] = "narrower"
        else:
            stats["verdict"] = "no_clear_change"
    elif allow_verdict:
        stats["verdict"] = "no_clear_change"  # no base rate to compare against
    return stats


def find_analogues(query: FilingEvent | Mapping[str, Any],
                   events: Iterable[FilingEvent | Mapping[str, Any]],
                   unconditional: Optional[Mapping[str, Any]] = None,
                   as_of: Optional[date] = None,
                   primary_horizon: int = 20,
                   config: Optional[AnalogueConfig] = None) -> dict:
    """Main entry point. Returns a JSON-serialisable result dict."""
    cfg = config or AnalogueConfig()
    q = query if isinstance(query, FilingEvent) else FilingEvent.from_dict(query)
    evs = [e if isinstance(e, FilingEvent) else FilingEvent.from_dict(e) for e in events]
    as_of = as_of or q.filed_at

    cases = retrieve(q, evs, as_of, cfg)
    weights = [c["weight"] for c in cases]
    n, n_eff = len(cases), effective_sample_size(weights)
    composition = Counter(
        "same_ticker" if c["tier"] <= 2 else "sector_peers" if c["tier"] == 3 else "broader"
        for c in cases)

    if n < MIN_EVENTS or n_eff < MIN_N_EFF:
        status, allow_verdict = "insufficient_cases", False
    elif n_eff < EXPLORATORY_N_EFF:
        status, allow_verdict = "exploratory", False
    else:
        status, allow_verdict = "ok", True

    base = _normalise_unconditional(unconditional)
    horizons = {str(h): _horizon_stats(cases, h, base, cfg, allow_verdict)
                for h in HORIZONS}
    primary = horizons.get(str(primary_horizon)) or {}
    verdict = primary.get("verdict", "insufficient_cases") if status == "ok" else status

    public_cases = [{k: v for k, v in c.items() if not k.startswith("_")} for c in cases]
    cases_with_signals = sum(1 for c in cases if c["signals"])
    cases_sharing = sum(1 for c in cases if q.signals & set(c["signals"]))
    if q.signals and cases_with_signals:
        signal_mode = "signal_matched"
    elif q.signals:
        signal_mode = "query_only_historical_not_extracted"
    elif cases_with_signals:
        signal_mode = "events_only_query_not_extracted"
    else:
        signal_mode = "none_no_signal_matching"
    return {
        "ticker": q.ticker, "as_of": as_of.isoformat(),
        "status": status,               # ok | exploratory | insufficient_cases
        "verdict": verdict,             # wider | narrower | no_clear_change | exploratory | insufficient_cases
        "primary_horizon": primary_horizon,
        "n": n, "n_eff": round(n_eff, 2),
        "distinct_tickers": len({c["ticker"] for c in cases}),
        "distinct_dates": len({c["filed_at"] for c in cases}),
        "composition": dict(composition),
        "signal_matching": {
            "mode": signal_mode,
            "query_signals": sorted(q.signals),
            "cases_with_signals": cases_with_signals,
            "cases_sharing_signal": cases_sharing,
        },
        "horizons": horizons,
        "cases": public_cases,
        "disclaimer": "Historical analogues, not a forecast. Not financial advice.",
    }


# --------------------------------------------------------------------------- #
# Synthetic demo
# --------------------------------------------------------------------------- #
def synthetic_events(n: int = 40, scale: float = 2.0, seed: int = 7) -> list[dict]:
    """Similar NVDA-like filings whose 20d moves are `scale`x the usual 5%."""
    rng = random.Random(seed)
    events = []
    for i in range(n):
        filed = date(2018, 1, 15) + timedelta(days=60 * i)
        move20 = rng.gauss(0, 0.05 * scale)
        events.append({
            "ticker": "NVDA", "sector": "Semiconductors", "filing_type": "10-Q",
            "filed_at": filed.isoformat(), "accession": f"acc-{i}",
            "vol_percentile": 70 + rng.uniform(-8, 8), "vix": 22 + rng.uniform(-3, 3),
            "signals": ["supply_constraints:increased", "guidance:maintained"],
            "outcomes": {"1": move20 / 4, "5": move20 / 2, "20": move20},
        })
    return events


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--demo", action="store_true", help="run synthetic wider-than-usual demo")
    args = ap.parse_args(argv)
    if not args.demo:
        ap.print_help()
        return 0
    query = {"ticker": "NVDA", "sector": "Semiconductors", "filing_type": "10-Q",
             "filed_at": "2026-11-19", "vol_percentile": 72, "vix": 22,
             "signals": ["supply_constraints:increased", "guidance:maintained"]}
    unconditional = {str(h): {"median_abs_move": m}
                     for h, m in ((1, 0.00843), (5, 0.01686), (20, 0.03372))}  # 0.6745*sigma
    result = find_analogues(query, synthetic_events(), unconditional)
    result["cases"] = result["cases"][:3]  # keep demo output readable
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
