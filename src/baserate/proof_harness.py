"""BaseRate Nebius AI Cloud proof harness (ready for the 3 Jan 2027 proof).

Wraps nebius_client.py with everything the proof plan
(../baserate-nebius-proof-plan-jan3.md) needs beyond the stub:

- batch extraction job over a manifest (proof set: 3 filings x 2 sections)
- persistent append-only ledger (JSONL, fsync per event): every attempt,
  charge estimate, validator verdict, balance check and shutdown check is
  recorded, and a re-run RESUMES from the ledger instead of re-extracting
  or re-charging work already done (cache + spend survive process death)
- validator gate on every extraction, with at most ONE repair retry that
  sends the validator's exact errors back to the model; still-invalid
  output is quarantined, never hand-fixed and never shipped
- balance checks before/after with a hard proof spend cap ($2.50 default)
  and a wall-clock cap (3h default), checked before every request
- shutdown verification: the run cannot PASS unless everything started is
  confirmed stopped (provider callable or explicit manual attestation)
- live-mode preflight stop rules: explicit --live flag (ambient env alone
  never spends), no-payment-method / no-auto-charge confirmations,
  visible balance, known shutdown path, Token Factory endpoints rejected

No live spend happens by default: mock mode is offline and deterministic,
and even live mode only runs when a human passes --live plus the
confirmations on the day, with credits already activated by hand.
No card, no paid billing, no guessed Nebius endpoint/model/pricing:
balance/shutdown come from injected providers or manual console readings,
because the exact AI Cloud serving shape is what the proof confirms.

Stdlib only. Works standalone (sibling ../baserate-extraction/validator.py)
and in baserate-repo layout (baserate.validator).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "baserate-extraction", HERE.parent / "baserate-repo" / "src"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

if (HERE / "nebius_client.py").exists():
    # Standalone layout: the client beside this file wins. (Preferring the
    # repo package here once silently loaded an older client without
    # repair-retry support -- the CLI caught what unit tests, which inject
    # their own client, did not.)
    from nebius_client import (  # type: ignore
        PROMPT_VERSION, SCHEMA_VERSION, TIER_INPUT_TOKEN_CAPS,
        ExtractionRequest, NebiusClient, NebiusConfig)
    from validator import validate as _validate  # type: ignore
else:  # repo package layout (baserate/proof_harness.py beside validator.py)
    from baserate.nebius_client import (  # type: ignore
        PROMPT_VERSION, SCHEMA_VERSION, TIER_INPUT_TOKEN_CAPS,
        ExtractionRequest, NebiusClient, NebiusConfig)
    from baserate.validator import validate as _validate  # type: ignore

# Statuses where the client charged its worst-case estimate before running.
_CHARGED_STATUSES = {"ok", "insufficient_evidence", "error"}


class PreflightError(RuntimeError):
    """A stop rule fired before any request ran. Nothing was spent."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


# --- manifest ----------------------------------------------------------------

@dataclass
class ProofItem:
    request: ExtractionRequest
    source_text: str  # full text quotes must validate against (not just excerpt)

    @property
    def excerpt_hash(self) -> str:
        return _sha(self.request.excerpt)

    @property
    def source_hash(self) -> str:
        return _sha(self.source_text)


def load_manifest(path: str | Path) -> list[ProofItem]:
    """Load a proof manifest: JSON list or JSONL, one filing section per row.

    Row fields: ticker, accession_number, filing_type, filed_at, section,
    tier, period_end (optional), excerpt or excerpt_path, and source_text
    or source_path (defaults to the excerpt). Paths resolve relative to
    the manifest. Duplicate accession+section rows are rejected: the proof
    must never pay twice for the same section.
    """
    p = Path(path)
    raw = p.read_text()
    rows = json.loads(raw) if raw.lstrip().startswith("[") else \
        [json.loads(line) for line in raw.splitlines() if line.strip()]
    items, seen = [], set()
    for i, row in enumerate(rows):
        def _text(inline_key, path_key):
            if row.get(inline_key):
                return row[inline_key]
            if row.get(path_key):
                return (p.parent / row[path_key]).read_text(errors="replace")
            return None
        excerpt = _text("excerpt", "excerpt_path")
        if not excerpt:
            raise ValueError(f"manifest row {i}: excerpt or excerpt_path required")
        source = _text("source_text", "source_path") or excerpt
        req = ExtractionRequest(
            ticker=row["ticker"], accession_number=row["accession_number"],
            filing_type=row["filing_type"], filed_at=row["filed_at"],
            excerpt=excerpt, section=row.get("section", "MD&A"),
            tier=row.get("tier", "latest"), period_end=row.get("period_end"))
        if req.tier not in TIER_INPUT_TOKEN_CAPS:
            raise ValueError(f"manifest row {i}: unknown tier {req.tier!r}")
        key = (req.accession_number, req.section)
        if key in seen:
            raise ValueError(f"manifest row {i}: duplicate accession+section {key}")
        seen.add(key)
        items.append(ProofItem(request=req, source_text=source))
    if not items:
        raise ValueError("manifest is empty")
    return items


# --- persistent ledger ---------------------------------------------------------

class PersistentLedger:
    """Append-only JSONL ledger; the proof's memory across processes.

    Events: run_started, attempt, resumed, balance_check, shutdown_check,
    run_finished. Attempt rows carry the extraction (valid or quarantined)
    so resume never needs the model again, plus the estimated charge so
    cumulative account spend is rebuilt exactly on restart. No secrets:
    config is recorded via NebiusConfig.summary() (key presence only).
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events: list[dict] = []
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    self.events.append(json.loads(line))

    def append(self, event: dict) -> dict:
        event = {"ts": _now_iso(), **event}
        with self.path.open("a") as fh:
            fh.write(json.dumps(event) + "\n")
            fh.flush()
            os.fsync(fh.fileno())  # a crash must not lose a charge record
        self.events.append(event)
        return event

    def attempts(self) -> list[dict]:
        return [e for e in self.events if e.get("event") == "attempt"]

    def prior_spend_usd(self, account: str) -> float:
        return round(sum(e.get("estimated_cost_usd", 0.0) for e in self.attempts()
                         if e.get("account") == account and e.get("charged")), 6)

    def prior_charged_requests(self, account: str) -> int:
        return sum(1 for e in self.attempts()
                   if e.get("account") == account and e.get("charged"))

    def find_completed(self, cache_key: str, excerpt_hash: str) -> dict | None:
        """Latest terminal attempt for this exact extraction input.

        Excerpt hash must match: same accession+section+model with a
        *changed* excerpt is different work and must not reuse old quotes.
        """
        found = None
        for e in self.attempts():
            if (e.get("cache_key") == cache_key
                    and e.get("excerpt_hash") == excerpt_hash
                    and e.get("status") in ("valid", "valid_after_repair",
                                            "quarantined")):
                found = e
        return found


# --- balance / shutdown providers ---------------------------------------------
# No Nebius API is guessed here. On 3 Jan a human reads the console (or a
# provider wraps whatever AI Cloud actually exposes) and these callables
# return the readings; the harness enforces caps and records evidence.

@dataclass
class ManualBalanceProvider:
    """Balance readings typed in from the console. None = not visible."""
    before_usd: float | None = None
    after_usd: float | None = None
    credit_expiry: str | None = None

    def __call__(self, phase: str) -> dict | None:
        value = self.before_usd if phase == "before" else self.after_usd
        if value is None:
            return None
        return {"balance_usd": value, "credit_expiry": self.credit_expiry,
                "source": "manual_console_reading"}


@dataclass
class ManualShutdownProvider:
    """Explicit attestation that everything started has been stopped."""
    verified: bool = False
    running_resources: list = field(default_factory=list)
    detail: str = ""

    def __call__(self) -> dict:
        return {"verified": bool(self.verified and not self.running_resources),
                "running_resources": list(self.running_resources),
                "detail": self.detail or "manual console attestation",
                "source": "manual_attestation"}


def _mock_balance(phase: str) -> dict:
    return {"balance_usd": 25.0, "credit_expiry": None,
            "source": "mock_synthetic_not_nebius"}


def _mock_shutdown() -> dict:
    return {"verified": True, "running_resources": [],
            "detail": "mock: nothing was started",
            "source": "mock_synthetic_not_nebius"}


# --- harness -------------------------------------------------------------------

@dataclass
class ProofConfig:
    account: str = "jinansh"  # label only (jinansh/shaurya) -- never codes/keys
    proof_spend_cap_usd: float = 2.50      # plan §5: 10% of one $25 credit
    max_wall_seconds: float = 3 * 3600     # plan §5: or 3h running
    max_requests: int = 10                 # proof batch guard (plan: <=6 + retries)
    max_repair_retries: int = 1            # plan: at most one repair retry each
    min_validator_pass_fraction: float = 5 / 6
    retry_quarantined: bool = False        # resume must not silently re-spend
    # Live stop-rule confirmations (human-attested on the day; plan §7).
    confirm_no_payment_method: bool = False
    confirm_no_auto_charge: bool = False
    confirm_shutdown_path_known: bool = False
    confirm_demo_works_endpoint_down: bool = False


class ProofHarness:
    def __init__(self, client: NebiusClient, ledger: PersistentLedger,
                 config: ProofConfig | None = None,
                 balance_provider=None, shutdown_provider=None,
                 validate_fn=None, clock=time.monotonic):
        self.client = client
        self.ledger = ledger
        self.cfg = config or ProofConfig()
        self.validate = validate_fn or _validate
        self.clock = clock
        live = client.config.mode == "live"
        self.balance_provider = balance_provider or (None if live else _mock_balance)
        self.shutdown_provider = shutdown_provider or (None if live else _mock_shutdown)
        self.run_id = uuid.uuid4().hex[:12]

    # -- preflight: stop rules fire before anything can spend ------------------
    def preflight(self, items: list[ProofItem]) -> dict:
        cfg, client_cfg = self.cfg, self.client.config
        problems = []
        if len(items) > cfg.max_requests:
            problems.append(f"manifest has {len(items)} items > max_requests "
                            f"{cfg.max_requests}; split the batch deliberately")
        if cfg.max_repair_retries > 1:
            problems.append("max_repair_retries > 1 violates the proof plan")
        if client_cfg.mode == "live":
            blob = f"{client_cfg.base_url or ''} {client_cfg.model}".lower()
            if "token-factory" in blob or "token_factory" in blob \
                    or "tokenfactory" in blob:
                problems.append("endpoint/model looks like Token Factory -- "
                                "excluded (card billing); AI Cloud only")
            if not cfg.confirm_no_payment_method:
                problems.append("no-payment-method not confirmed (stop rule 1)")
            if not cfg.confirm_no_auto_charge:
                problems.append("no-auto-charge not confirmed (stop rule 1)")
            if not cfg.confirm_shutdown_path_known:
                problems.append("shutdown path not confirmed known (stop rule 4)")
            if self.balance_provider is None:
                problems.append("no balance provider: balance must be visible "
                                "during the run (stop rule 3)")
            if self.shutdown_provider is None:
                problems.append("no shutdown provider: shutdown must be "
                                "verifiable (stop rule 4)")
        if problems:
            raise PreflightError("; ".join(problems))
        estimate = self.client.estimate_batch([i.request for i in items])
        return {"estimate": estimate,
                "prior_spend_usd": self.ledger.prior_spend_usd(cfg.account)}

    def _balance(self, phase: str) -> dict | None:
        reading = self.balance_provider(phase) if self.balance_provider else None
        self.ledger.append({"event": "balance_check", "run_id": self.run_id,
                            "account": self.cfg.account, "phase": phase,
                            "reading": reading})
        return reading

    # -- one item: resume -> extract -> validate -> <=1 repair -> quarantine ---
    def _run_item(self, item: ProofItem, started: float,
                  run_spend: float) -> tuple[dict, float]:
        req, cfg = item.request, self.cfg
        cache_key = req.cache_key(self.client.config.model)
        base = {"ticker": req.ticker, "accession_number": req.accession_number,
                "section": req.section, "tier": req.tier, "cache_key": cache_key}
        done = self.ledger.find_completed(cache_key, item.excerpt_hash)
        if done and (done["status"] != "quarantined" or not cfg.retry_quarantined):
            self.ledger.append({"event": "resumed", "run_id": self.run_id,
                                "account": cfg.account, **base,
                                "resumed_status": done["status"]})
            return ({**base, "status": f"resumed_{done['status']}",
                     "extraction": done.get("extraction"),
                     "validator_errors": done.get("validator_errors", []),
                     "attempts": 0, "estimated_cost_usd": 0.0}, run_spend)

        attempts, last_errors, extraction, item_spend = 0, [], None, 0.0
        while True:
            if self.clock() - started > cfg.max_wall_seconds:
                return ({**base, "status": "wall_clock_aborted",
                         "extraction": None, "validator_errors": last_errors,
                         "attempts": attempts, "estimated_cost_usd": item_spend},
                        run_spend)
            _, _, est_cost = self.client.estimate_request(req)
            if run_spend + est_cost > cfg.proof_spend_cap_usd + 1e-12:
                return ({**base, "status": "proof_cap_reached",
                         "extraction": None, "validator_errors": last_errors,
                         "attempts": attempts, "estimated_cost_usd": item_spend},
                        run_spend)
            attempts += 1
            result = self.client.extract_one(
                req,
                repair_errors=last_errors or None,
                previous_extraction=extraction,
                force_refresh=attempts > 1)
            charged = (not result.from_cache
                       and result.status in _CHARGED_STATUSES)
            if charged:
                run_spend = round(run_spend + result.estimated_cost_usd, 6)
                item_spend = round(item_spend + result.estimated_cost_usd, 6)
            extraction = result.extraction
            if extraction is not None:
                gate = self.validate(extraction, item.source_text)
                errors, warnings = gate["errors"], gate["warnings"]
                valid = gate["valid"]
            else:  # bad JSON / transport error: repairable once, then quarantine
                errors = [f"extraction failed: {result.detail}"]
                warnings, valid = [], False
            terminal = valid or attempts > cfg.max_repair_retries \
                or result.status in ("rejected_oversize", "skipped_budget")
            status = ("valid_after_repair" if valid and attempts > 1 else
                      "valid" if valid else
                      result.status if result.status in
                      ("rejected_oversize", "skipped_budget") else
                      "quarantined" if terminal else "invalid_will_repair")
            self.ledger.append({
                "event": "attempt", "run_id": self.run_id,
                "account": cfg.account, **base,
                "excerpt_hash": item.excerpt_hash,
                "source_hash": item.source_hash,
                "model": self.client.config.model,
                "mode": self.client.config.mode,
                "prompt_version": PROMPT_VERSION,
                "schema_version": SCHEMA_VERSION,
                "attempt": attempts, "status": status,
                "client_status": result.status, "detail": result.detail,
                "validator_valid": valid, "validator_errors": errors,
                "validator_warnings": warnings,
                "estimated_input_tokens": result.estimated_input_tokens,
                "estimated_output_tokens": result.estimated_output_tokens,
                "estimated_cost_usd": result.estimated_cost_usd,
                "charged": charged, "from_cache": result.from_cache,
                "extraction": extraction if terminal else None})
            if terminal:
                return ({**base, "status": status, "extraction": extraction,
                         "validator_errors": errors, "attempts": attempts,
                         "estimated_cost_usd": item_spend}, run_spend)
            last_errors = errors

    # -- full proof run ----------------------------------------------------------
    def run(self, items: list[ProofItem], out_dir: str | Path | None = None) -> dict:
        cfg = self.cfg
        pre = self.preflight(items)  # raises before any spend on stop rules
        # Cumulative guard: prior ledger charges count against this account's
        # budget, so a restarted process cannot re-spend the same credit.
        self.client.tracker.spent_usd = pre["prior_spend_usd"]
        self.client.tracker.requests_made = \
            self.ledger.prior_charged_requests(cfg.account)
        started = self.clock()
        self.ledger.append({"event": "run_started", "run_id": self.run_id,
                            "account": cfg.account, "items": len(items),
                            "config": self.client.config.summary(),
                            "proof_spend_cap_usd": cfg.proof_spend_cap_usd,
                            "max_wall_seconds": cfg.max_wall_seconds,
                            "prior_spend_usd": pre["prior_spend_usd"],
                            "estimate": pre["estimate"]})
        balance_before = self._balance("before")
        if self.client.config.mode == "live" and balance_before is None:
            raise PreflightError("live balance not visible before run "
                                 "(stop rule 3); nothing extracted")
        results, run_spend = [], 0.0
        for idx, item in enumerate(items):
            result, run_spend = self._run_item(item, started, run_spend)
            results.append(result)
            if result["status"] in ("wall_clock_aborted", "proof_cap_reached"):
                # Remaining items are recorded, not silently dropped.
                for rest in items[idx + 1:]:
                    r = rest.request
                    results.append({
                        "ticker": r.ticker,
                        "accession_number": r.accession_number,
                        "section": r.section, "tier": r.tier,
                        "cache_key": r.cache_key(self.client.config.model),
                        "status": result["status"], "extraction": None,
                        "validator_errors": [], "attempts": 0,
                        "estimated_cost_usd": 0.0})
                break
        balance_after = self._balance("after")
        shutdown = self.shutdown_provider() if self.shutdown_provider else None
        self.ledger.append({"event": "shutdown_check", "run_id": self.run_id,
                            "account": cfg.account, "shutdown": shutdown})
        report = self._report(items, results, run_spend, balance_before,
                              balance_after, shutdown,
                              wall_seconds=self.clock() - started)
        self.ledger.append({"event": "run_finished", "run_id": self.run_id,
                            "account": cfg.account,
                            "overall": report["overall"],
                            "estimated_run_spend_usd": run_spend,
                            "validator_pass": report["validator_pass"],
                            "validator_total": report["validator_total"]})
        if out_dir:
            self._write_outputs(Path(out_dir), results, report)
        return report

    def _report(self, items, results, run_spend, before, after, shutdown,
                wall_seconds) -> dict:
        cfg, mode = self.cfg, self.client.config.mode
        passed = [r for r in results if r["status"] in
                  ("valid", "valid_after_repair", "resumed_valid",
                   "resumed_valid_after_repair")]
        quarantined = [r for r in results if "quarantined" in r["status"]]
        need = math.ceil(cfg.min_validator_pass_fraction * len(items))
        delta = None
        if before and after:
            delta = round(before["balance_usd"] - after["balance_usd"], 6)
        # Actual balance delta is authoritative when visible; in mock mode
        # the synthetic balance never moves, so fall back to the estimate.
        spend_for_cap = delta if (delta is not None and mode == "live") \
            else run_spend
        gates = {
            "validator_pass": len(passed) >= need,
            "spend_within_proof_cap": spend_for_cap <= cfg.proof_spend_cap_usd + 1e-12,
            "wall_clock_within_cap": wall_seconds <= cfg.max_wall_seconds,
            "balance_visible": bool(before and after),
            "shutdown_verified": bool(shutdown and shutdown.get("verified")),
            "no_card_confirmed": mode == "mock" or bool(
                cfg.confirm_no_payment_method and cfg.confirm_no_auto_charge),
            "demo_works_endpoint_down": mode == "mock" or
                cfg.confirm_demo_works_endpoint_down,
        }
        if mode == "live" and not (gates["shutdown_verified"]
                                   and gates["balance_visible"]):
            overall = "BLOCKED"  # stop rules 3/4: evidence missing, not a pass
        elif all(gates.values()):
            overall = "MOCK_PASS" if mode == "mock" else "PASS"
        else:
            overall = "MOCK_FAIL" if mode == "mock" else "FAIL"
        return {
            "run_id": self.run_id, "mode": mode, "account": cfg.account,
            "model": self.client.config.model,
            "extraction_method": ("mock_keyword_pilot" if mode == "mock"
                                  else "nebius_ai_cloud"),
            "overall": overall, "gates": gates,
            "validator_pass": len(passed), "validator_total": len(items),
            "validator_pass_needed": need,
            "quarantined": [f"{r['ticker']}/{r['section']}" for r in quarantined],
            "status_counts": {s: sum(1 for r in results if r["status"] == s)
                              for s in sorted({r["status"] for r in results})},
            "estimated_run_spend_usd": run_spend,
            "estimated_cumulative_account_spend_usd":
                self.ledger.prior_spend_usd(cfg.account),
            "balance_before": before, "balance_after": after,
            "balance_delta_usd": delta,
            "proof_spend_cap_usd": cfg.proof_spend_cap_usd,
            "wall_seconds": round(wall_seconds, 3),
            "shutdown": shutdown,
            "results": [{k: v for k, v in r.items() if k != "extraction"}
                        for r in results],
            "honesty": ("mock output is plumbing validation only -- not Nebius "
                        "extraction, no spend, no card" if mode == "mock" else
                        "live AI Cloud run; balance delta is authoritative, "
                        "token costs are estimates until reconciled"),
        }

    def _write_outputs(self, out: Path, results, report) -> None:
        out.mkdir(parents=True, exist_ok=True)
        _atomic_write(out / "report.json", json.dumps(report, indent=2))
        _atomic_write(out / "results.json", json.dumps(results, indent=2))
        valid = [r for r in results if r.get("extraction") and
                 r["status"] in ("valid", "valid_after_repair", "resumed_valid",
                                 "resumed_valid_after_repair")]
        _atomic_write(out / "extractions.jsonl", "".join(
            json.dumps({"ticker": r["ticker"],
                        "accession_number": r["accession_number"],
                        "section": r["section"],
                        "extraction_method": report["extraction_method"],
                        "extraction": r["extraction"]}) + "\n" for r in valid))
        _atomic_write(out / "report.md", render_report_md(report))


def render_report_md(report: dict) -> str:
    """Milestone report in the proof-plan §9 shape."""
    b, a = report["balance_before"], report["balance_after"]
    lines = [
        f"BaseRate Nebius proof — {report['overall']}"
        + (" (mock, no Nebius spend)" if report["mode"] == "mock" else ""),
        f"- Mode/model: {report['mode']} / {report['model']}; "
        f"account label: {report['account']}",
        f"- Balance: {b['balance_usd'] if b else 'not visible'} -> "
        f"{a['balance_usd'] if a else 'not visible'} "
        f"(delta {report['balance_delta_usd']}, cap "
        f"${report['proof_spend_cap_usd']:.2f}; estimated run spend "
        f"${report['estimated_run_spend_usd']:.6f})",
        f"- Extraction: validator {report['validator_pass']}/"
        f"{report['validator_total']} pass (needed "
        f"{report['validator_pass_needed']}), quarantined: "
        f"{', '.join(report['quarantined']) or 'none'}",
        f"- Statuses: {report['status_counts']}",
        f"- Shutdown verified: "
        f"{bool(report['shutdown'] and report['shutdown'].get('verified'))}; "
        f"wall {report['wall_seconds']}s",
        f"- Gates: {report['gates']}",
        f"- Honesty: {report['honesty']}",
        "- Next: 500-filing validation sample -> 17 Jan A/B/C gate"
        if report["overall"] in ("PASS", "MOCK_PASS") else
        "- Next: fix failed gates offline; do not scale extraction",
    ]
    return "\n".join(lines) + "\n"


# --- CLI ------------------------------------------------------------------------

_DEMO_EXCERPTS = {
    "MD&A": ("Supply constraints continued to limit shipments of certain "
             "products during the quarter. Demand remained uncertain and "
             "margin pressure increased across several product lines. "
             "The company updated its guidance for the coming year."),
    "Risk Factors": ("Competition and regulatory compliance risks could "
                     "adversely affect results in future periods. Litigation "
                     "and legal proceeding exposure remains uncertain. "
                     "Supply chain shortage risk may increase costs."),
}


def demo_items() -> list[ProofItem]:
    """Synthetic 3x2 proof shape for mock testing. NOT real filings."""
    items = []
    for i, ticker in enumerate(("DEMOA", "DEMOB", "DEMOC")):
        for section, excerpt in _DEMO_EXCERPTS.items():
            items.append(ProofItem(
                request=ExtractionRequest(
                    ticker=ticker,
                    accession_number=f"000000000{i}-26-000001",
                    filing_type="10-Q", filed_at="2026-11-19T21:05:00Z",
                    excerpt=excerpt, section=section, tier="latest"),
                source_text=excerpt))
    return items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="BaseRate Nebius AI Cloud proof harness "
                    "(mock by default; --live + confirmations required to spend)")
    ap.add_argument("--manifest", help="proof manifest JSON/JSONL")
    ap.add_argument("--mock-demo", action="store_true",
                    help="run synthetic 3 filings x 2 sections in mock mode")
    ap.add_argument("--ledger", default="proof_ledger.jsonl")
    ap.add_argument("--out-dir", default="proof_output")
    ap.add_argument("--account", default="jinansh",
                    help="account label only (jinansh/shaurya), never codes")
    ap.add_argument("--live", action="store_true",
                    help="explicit live opt-in; ambient env alone never spends")
    ap.add_argument("--proof-cap-usd", type=float, default=2.50)
    ap.add_argument("--max-wall-seconds", type=float, default=3 * 3600)
    ap.add_argument("--max-requests", type=int, default=10)
    ap.add_argument("--retry-quarantined", action="store_true")
    ap.add_argument("--balance-before-usd", type=float)
    ap.add_argument("--balance-after-usd", type=float)
    ap.add_argument("--credit-expiry")
    ap.add_argument("--shutdown-verified", action="store_true",
                    help="attest everything started is stopped, none running")
    ap.add_argument("--confirm-no-payment-method", action="store_true")
    ap.add_argument("--confirm-no-auto-charge", action="store_true")
    ap.add_argument("--confirm-shutdown-path-known", action="store_true")
    ap.add_argument("--confirm-demo-works-endpoint-down", action="store_true")
    args = ap.parse_args(argv)
    if not args.manifest and not args.mock_demo:
        ap.error("--manifest or --mock-demo required")
    if args.mock_demo and args.live:
        ap.error("--mock-demo is synthetic; it must never run live")

    env = dict(os.environ)
    env["NEBIUS_MODE"] = "live" if args.live else "mock"
    if args.live:  # proof guardrails from the plan, tighter than defaults
        env.setdefault("BASERATE_MAX_BATCH_USD", "1")
        env.setdefault("BASERATE_MAX_REQUESTS_PER_BATCH", "10")
    client = NebiusClient(NebiusConfig.from_env(env))
    balance = shutdown = None
    if args.balance_before_usd is not None or args.balance_after_usd is not None:
        balance = ManualBalanceProvider(args.balance_before_usd,
                                        args.balance_after_usd,
                                        args.credit_expiry)
    if args.shutdown_verified:
        shutdown = ManualShutdownProvider(verified=True)
    harness = ProofHarness(
        client, PersistentLedger(args.ledger),
        ProofConfig(account=args.account,
                    proof_spend_cap_usd=args.proof_cap_usd,
                    max_wall_seconds=args.max_wall_seconds,
                    max_requests=args.max_requests,
                    retry_quarantined=args.retry_quarantined,
                    confirm_no_payment_method=args.confirm_no_payment_method,
                    confirm_no_auto_charge=args.confirm_no_auto_charge,
                    confirm_shutdown_path_known=args.confirm_shutdown_path_known,
                    confirm_demo_works_endpoint_down=
                    args.confirm_demo_works_endpoint_down),
        balance_provider=balance, shutdown_provider=shutdown)
    items = demo_items() if args.mock_demo else load_manifest(args.manifest)
    try:
        report = harness.run(items, out_dir=args.out_dir)
    except PreflightError as exc:
        print(f"PREFLIGHT BLOCKED (nothing spent): {exc}", file=sys.stderr)
        return 2
    print(render_report_md(report))
    print(f"Ledger: {args.ledger}  Outputs: {args.out_dir}/")
    return 0 if report["overall"] in ("PASS", "MOCK_PASS") else 1


if __name__ == "__main__":
    raise SystemExit(main())
