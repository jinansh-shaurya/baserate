"""BaseRate Nebius AI Cloud client stub.

Batch filing-extraction interface for the Nebius AI Builder Hackathon.

Design constraints (decided 25 Dec 2026, Jinansh + Shaurya):
- No bank card, no paid billing: Nebius AI Cloud promo credits only.
  Token Factory is excluded (its billing requires a card).
- Credits are small ($25/member, non-transferable, 90-day expiry), so
  extraction is an offline *batch* job with hard cost guardrails, cached
  by accession + section + model + prompt_version + schema_version.
  Never re-extract the same section; different sections of one filing
  (e.g. MD&A vs Risk Factors) are distinct extractions.
- Every extraction must pass baserate.validator before it
  can reach the frontend: verbatim cited quotes, max 5 signals, no
  buy/sell/directional language. This stub produces validator-shaped output
  in mock mode and refuses work that would breach the budget in any mode.

Modes:
- mock (default): deterministic, offline, no key, no network. Heuristic
  sentence picking so the whole pipeline can be tested end to end.
- live: POSTs to an OpenAI-compatible chat-completions endpoint on Nebius
  AI Cloud. Requires NEBIUS_API_KEY, NEBIUS_BASE_URL, NEBIUS_MODEL in the
  environment. The exact AI Cloud serving endpoint/model must be confirmed
  in the 3 Jan "hello extraction" proof; nothing here hard-codes a guess
  as fact, and live mode fails loudly instead of silently falling back.

No secrets in code or repo: config comes from the environment only, the
API key is masked in repr/summaries, and .env.example carries placeholders.
Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
from dataclasses import dataclass, field

PROMPT_VERSION = "extract-v1"
SCHEMA_VERSION = "signals-v1"

# Tiered excerpt caps from the phase-3 cost model: targeted excerpts for
# historical filings, richer context only for the latest filing per ticker.
TIER_INPUT_TOKEN_CAPS = {"historical": 3_000, "latest": 12_000}
MAX_OUTPUT_TOKENS = 400  # <=250-400 output tokens per extraction

# Flash-tier planning prices (USD per 1M tokens) from the cost model.
# Estimates for guardrails only -- override via env when real AI Cloud
# pricing for the chosen model is confirmed. Plan against the low end of
# the credit envelope, never the headline number.
DEFAULT_INPUT_USD_PER_1M = 0.30
DEFAULT_OUTPUT_USD_PER_1M = 1.20


class ConfigError(RuntimeError):
    """Missing/invalid configuration. Raised, never silently worked around."""


class BudgetExceeded(RuntimeError):
    """A request or batch would breach a cost guardrail."""


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 chars/token). Guardrail-grade, not billing."""
    return max(1, (len(text or "") + 3) // 4)


@dataclass
class NebiusConfig:
    mode: str = "mock"  # "mock" | "live"
    api_key: str | None = None
    base_url: str | None = None
    model: str = "mock-extractor"
    # Cost guardrails. Default budget = one member's $25 AI Cloud credit;
    # credits are non-transferable, so each account guards its own envelope.
    budget_usd: float = 25.0
    max_batch_usd: float = 5.0
    max_requests_per_batch: int = 500
    max_output_tokens: int = MAX_OUTPUT_TOKENS
    input_usd_per_1m: float = DEFAULT_INPUT_USD_PER_1M
    output_usd_per_1m: float = DEFAULT_OUTPUT_USD_PER_1M
    timeout_s: float = 60.0

    def __repr__(self) -> str:  # never leak the key into logs
        return (f"NebiusConfig(mode={self.mode!r}, model={self.model!r}, "
                f"base_url={self.base_url!r}, api_key={'set' if self.api_key else None}, "
                f"budget_usd={self.budget_usd}, max_batch_usd={self.max_batch_usd})")

    @classmethod
    def from_env(cls, env: dict | None = None) -> "NebiusConfig":
        env = os.environ if env is None else env
        mode = (env.get("NEBIUS_MODE") or "mock").strip().lower()
        if mode not in ("mock", "live"):
            raise ConfigError(f"NEBIUS_MODE must be 'mock' or 'live', got {mode!r}")

        def _float(name, default):
            raw = env.get(name)
            if raw in (None, ""):
                return default
            try:
                value = float(raw)
            except ValueError:
                raise ConfigError(f"{name} must be a number, got {raw!r}")
            if value < 0:
                raise ConfigError(f"{name} must be >= 0, got {value}")
            return value

        def _int(name, default):
            raw = env.get(name)
            if raw in (None, ""):
                return default
            try:
                value = int(raw)
            except ValueError:
                raise ConfigError(f"{name} must be an integer, got {raw!r}")
            if value <= 0:
                raise ConfigError(f"{name} must be > 0, got {value}")
            return value

        cfg = cls(
            mode=mode,
            api_key=env.get("NEBIUS_API_KEY") or None,
            base_url=(env.get("NEBIUS_BASE_URL") or "").rstrip("/") or None,
            model=env.get("NEBIUS_MODEL") or ("mock-extractor" if mode == "mock" else ""),
            budget_usd=_float("BASERATE_BUDGET_USD", 25.0),
            max_batch_usd=_float("BASERATE_MAX_BATCH_USD", 5.0),
            max_requests_per_batch=_int("BASERATE_MAX_REQUESTS_PER_BATCH", 500),
            max_output_tokens=_int("BASERATE_MAX_OUTPUT_TOKENS", MAX_OUTPUT_TOKENS),
            input_usd_per_1m=_float("NEBIUS_INPUT_USD_PER_1M", DEFAULT_INPUT_USD_PER_1M),
            output_usd_per_1m=_float("NEBIUS_OUTPUT_USD_PER_1M", DEFAULT_OUTPUT_USD_PER_1M),
        )
        if cfg.max_batch_usd > cfg.budget_usd:
            raise ConfigError("BASERATE_MAX_BATCH_USD cannot exceed BASERATE_BUDGET_USD")
        if mode == "live":
            missing = [n for n, v in (("NEBIUS_API_KEY", cfg.api_key),
                                      ("NEBIUS_BASE_URL", cfg.base_url),
                                      ("NEBIUS_MODEL", cfg.model)) if not v]
            if missing:
                raise ConfigError(
                    "live mode requires " + ", ".join(missing) +
                    " in the environment (no card / no paid billing: AI Cloud "
                    "promo credits only). Refusing to fall back to mock silently.")
        return cfg

    def summary(self) -> dict:
        """Log-safe config summary (key presence only, never the value)."""
        return {"mode": self.mode, "model": self.model, "base_url": self.base_url,
                "api_key_set": bool(self.api_key), "budget_usd": self.budget_usd,
                "max_batch_usd": self.max_batch_usd,
                "max_requests_per_batch": self.max_requests_per_batch}


@dataclass
class ExtractionRequest:
    ticker: str
    accession_number: str
    filing_type: str  # 10-K / 10-Q (+ /A)
    filed_at: str     # EDGAR acceptance timestamp, never period-end
    excerpt: str      # targeted MD&A / Risk Factors excerpt
    section: str = "MD&A"
    tier: str = "historical"  # "historical" (<=3k in) | "latest" (<=12k in)
    period_end: str | None = None

    def cache_key(self, model: str) -> str:
        # Section is part of the key: MD&A and Risk Factors from the same
        # filing have different excerpts/quotes, so serving one section's
        # cached extraction for the other fails citation validation.
        raw = "|".join([self.accession_number, self.section, model,
                        PROMPT_VERSION, SCHEMA_VERSION])
        return hashlib.sha256(raw.encode()).hexdigest()[:24]


@dataclass
class ExtractionResult:
    request: ExtractionRequest
    status: str  # ok | insufficient_evidence | skipped_budget | rejected_oversize | error
    extraction: dict | None = None
    estimated_input_tokens: int = 0
    estimated_output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    cache_key: str = ""
    from_cache: bool = False
    detail: str = ""


@dataclass
class BudgetTracker:
    """Cumulative spend guard. Estimates, charged before work runs."""
    budget_usd: float
    spent_usd: float = 0.0
    requests_made: int = 0

    @property
    def remaining_usd(self) -> float:
        return round(self.budget_usd - self.spent_usd, 6)

    def charge(self, cost_usd: float) -> None:
        if cost_usd > self.remaining_usd + 1e-12:
            raise BudgetExceeded(
                f"estimated ${cost_usd:.4f} exceeds remaining budget "
                f"${self.remaining_usd:.4f} of ${self.budget_usd:.2f}")
        self.spent_usd = round(self.spent_usd + cost_usd, 6)
        self.requests_made += 1


SYSTEM_PROMPT = (
    "You extract uncertainty-relevant signals from an SEC filing excerpt. "
    "Return ONLY JSON matching this schema: {\"ticker\": str, "
    "\"accession_number\": str, \"filing_type\": str, \"filed_at\": str, "
    "\"signals\": [{\"category\": one of guidance|demand|margins|liquidity|"
    "supply_chain|regulation|litigation|competition|capital_allocation|other, "
    "\"change_vs_prior\": one of new|increased|decreased|unchanged|removed|unclear, "
    "\"summary\": <=30 words, no numbers unless in the quote, "
    "\"uncertainty_effect\": one of wider|narrower|unchanged|unclear, "
    "\"evidence_quote\": verbatim excerpt text, <=40 words, "
    "\"section\": str}], \"overall_uncertainty\": one of "
    "wider|narrower|unchanged|insufficient_evidence, \"overall_rationale\": str}. "
    "Max 5 signals. Every quote must appear verbatim in the excerpt. "
    "No buy/sell/hold, no price direction, no recommendations, no scores. "
    "If nothing material, return signals=[] and "
    "overall_uncertainty=\"insufficient_evidence\"."
)


def build_prompt(req: ExtractionRequest, repair_errors: list[str] | None = None,
                 previous_extraction: dict | None = None) -> list[dict]:
    user = (f"Ticker: {req.ticker}\nAccession: {req.accession_number}\n"
            f"Filing type: {req.filing_type}\nFiled at: {req.filed_at}\n"
            f"Section: {req.section}\n\nExcerpt:\n{req.excerpt}")
    if repair_errors:
        # One repair retry only (proof harness enforces the count): give the
        # model the validator's exact errors + its previous output, and
        # forbid inventing replacement content. Quotes must stay verbatim.
        user += ("\n\nYour previous extraction FAILED validation with these "
                 "errors:\n- " + "\n- ".join(str(e) for e in repair_errors) +
                 "\nReturn a corrected extraction in the same JSON schema. "
                 "Fix only what the errors name; every evidence_quote must "
                 "still appear verbatim in the excerpt above; do not invent "
                 "signals, numbers, or quotes to replace rejected ones -- "
                 "drop a signal instead if it cannot be cited verbatim.")
        if previous_extraction is not None:
            user += ("\n\nPrevious extraction:\n"
                     + json.dumps(previous_extraction, sort_keys=True))
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


# --- mock extraction: deterministic, validator-shaped, offline -------------

_KEYWORD_CATEGORIES = [
    ("supply_chain", ("supply constraint", "supply chain", "shortage", "shipment")),
    ("guidance", ("guidance", "outlook", "expects", "forecast")),
    ("demand", ("demand", "orders", "backlog")),
    ("margins", ("margin", "pricing pressure", "cost increase")),
    ("liquidity", ("liquidity", "debt", "covenant", "cash flow")),
    ("regulation", ("regulation", "regulatory", "compliance")),
    ("litigation", ("litigation", "lawsuit", "legal proceeding")),
    ("competition", ("competition", "competitive")),
]
_UNCERTAINTY_WORDS = ("uncertain", "uncertainty", "risk", "volatile", "volatility",
                      "constraint", "shortage", "pressure", "decline", "adverse")


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text or "").strip())
    return [p.strip() for p in parts if len(p.split()) >= 5]


def mock_extract(req: ExtractionRequest) -> dict:
    """Pick up to 5 keyword sentences as verbatim-cited signals.

    Summaries are generic templates (no numbers, no directional language),
    so mock output passes the extraction validator against the excerpt.
    """
    signals, seen_categories = [], set()
    for sentence in _sentences(req.excerpt):
        if len(signals) >= 5:
            break
        low = sentence.lower()
        category = next((c for c, words in _KEYWORD_CATEGORIES
                         if any(w in low for w in words)), None)
        if category is None or category in seen_categories:
            continue
        quote = " ".join(sentence.split()[:40])  # validator cap: <=40 words
        wider = any(w in low for w in _UNCERTAINTY_WORDS)
        signals.append({
            "category": category,
            "change_vs_prior": "unclear",
            "summary": f"Filing excerpt discusses {category.replace('_', ' ')} matters.",
            "uncertainty_effect": "wider" if wider else "unclear",
            "evidence_quote": quote,
            "section": req.section,
        })
        seen_categories.add(category)
    overall = ("insufficient_evidence" if not signals else
               "wider" if any(s["uncertainty_effect"] == "wider" for s in signals)
               else "unchanged")
    extraction = {
        "ticker": req.ticker,
        "accession_number": req.accession_number,
        "filing_type": req.filing_type,
        "filed_at": req.filed_at,
        "signals": signals,
        "overall_uncertainty": overall,
        "overall_rationale": ("Mock extraction (offline stub): keyword-matched "
                              "verbatim sentences only." if signals else
                              "Mock extraction found no keyword-matched sentences."),
    }
    if req.period_end:
        extraction["period_end"] = req.period_end
    return extraction


def parse_model_json(content: str) -> dict:
    """Parse a model reply into an extraction dict. Raises ValueError."""
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("model reply is not a JSON object")
    return data


class NebiusClient:
    """Batch extraction client with cache + cost guardrails.

    transport: optional callable (url, headers, payload_dict) -> response
    dict, injected in tests so live mode is verified fully offline.
    """

    def __init__(self, config: NebiusConfig | None = None, transport=None,
                 tracker: BudgetTracker | None = None):
        self.config = config or NebiusConfig.from_env()
        self.transport = transport
        self.tracker = tracker or BudgetTracker(self.config.budget_usd)
        self._cache: dict[str, ExtractionResult] = {}

    # -- cost model ---------------------------------------------------------
    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        return round(input_tokens / 1e6 * self.config.input_usd_per_1m
                     + output_tokens / 1e6 * self.config.output_usd_per_1m, 6)

    def estimate_request(self, req: ExtractionRequest) -> tuple[int, int, float]:
        in_tok = estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(req.excerpt) + 64
        out_tok = self.config.max_output_tokens  # worst case, guardrail-grade
        return in_tok, out_tok, self.estimate_cost(in_tok, out_tok)

    def estimate_batch(self, requests: list[ExtractionRequest]) -> dict:
        """Dry-run cost estimate. No work runs, nothing is charged."""
        rows, total = [], 0.0
        for req in requests:
            in_tok, out_tok, cost = self.estimate_request(req)
            cap = TIER_INPUT_TOKEN_CAPS.get(req.tier)
            rows.append({"ticker": req.ticker, "accession_number": req.accession_number,
                         "tier": req.tier, "input_tokens": in_tok,
                         "output_tokens": out_tok, "cost_usd": cost,
                         "oversize": bool(cap and estimate_tokens(req.excerpt) > cap)})
            total = round(total + cost, 6)
        return {"requests": len(requests), "estimated_total_usd": total,
                "budget_usd": self.config.budget_usd,
                "remaining_usd": self.tracker.remaining_usd,
                "within_budget": total <= self.tracker.remaining_usd,
                "within_batch_cap": total <= self.config.max_batch_usd,
                "rows": rows}

    # -- extraction ---------------------------------------------------------
    def extract_one(self, req: ExtractionRequest,
                    repair_errors: list[str] | None = None,
                    previous_extraction: dict | None = None,
                    force_refresh: bool = False) -> ExtractionResult:
        """Extract one filing section.

        repair_errors/previous_extraction: validator-repair retry -- the
        errors are appended to the prompt. A repair retry must pass
        force_refresh=True, otherwise the (invalid) first result would be
        served from cache and the model would never see the errors.
        """
        if repair_errors and not force_refresh:
            raise ValueError("repair retry requires force_refresh=True "
                             "(cached invalid result would be re-served)")
        # Batch-cap guard for this single request (uncached work only).
        if force_refresh or req.cache_key(self.config.model) not in self._cache:
            estimate = self.estimate_batch([req])
            if estimate["estimated_total_usd"] > self.config.max_batch_usd:
                raise BudgetExceeded(
                    f"request estimate ${estimate['estimated_total_usd']:.4f} "
                    f"exceeds max_batch_usd ${self.config.max_batch_usd:.2f}")
        return self._extract(req, repair_errors=repair_errors,
                             previous_extraction=previous_extraction,
                             force_refresh=force_refresh)

    def extract_batch(self, requests: list[ExtractionRequest]) -> list[ExtractionResult]:
        if len(requests) > self.config.max_requests_per_batch:
            raise BudgetExceeded(
                f"batch of {len(requests)} exceeds max_requests_per_batch="
                f"{self.config.max_requests_per_batch}; split the batch")
        estimate = self.estimate_batch(
            [r for r in requests if r.cache_key(self.config.model) not in self._cache])
        if estimate["estimated_total_usd"] > self.config.max_batch_usd:
            raise BudgetExceeded(
                f"batch estimate ${estimate['estimated_total_usd']:.4f} exceeds "
                f"max_batch_usd ${self.config.max_batch_usd:.2f}; split or shrink excerpts")
        return [self._extract(req) for req in requests]

    def _extract(self, req: ExtractionRequest,
                 repair_errors: list[str] | None = None,
                 previous_extraction: dict | None = None,
                 force_refresh: bool = False) -> ExtractionResult:
        key = req.cache_key(self.config.model)
        if key in self._cache and not force_refresh:  # never re-extract: cached, free
            cached = self._cache[key]
            return ExtractionResult(**{**cached.__dict__, "from_cache": True})
        in_tok, out_tok, cost = self.estimate_request(req)
        base = dict(request=req, estimated_input_tokens=in_tok,
                    estimated_output_tokens=out_tok, estimated_cost_usd=cost,
                    cache_key=key)
        cap = TIER_INPUT_TOKEN_CAPS.get(req.tier)
        if cap is None:
            return ExtractionResult(status="error", detail=f"unknown tier {req.tier!r}", **base)
        if estimate_tokens(req.excerpt) > cap:
            # Refuse rather than silently truncate: truncation can sever the
            # very sentences citations must quote verbatim.
            return ExtractionResult(
                status="rejected_oversize",
                detail=(f"excerpt ~{estimate_tokens(req.excerpt)} tokens exceeds "
                        f"{req.tier} cap {cap}; section/target it first"), **base)
        try:
            self.tracker.charge(cost)
        except BudgetExceeded as exc:
            return ExtractionResult(status="skipped_budget", detail=str(exc), **base)
        try:
            extraction = (mock_extract(req) if self.config.mode == "mock"
                          else self._live_extract(
                              req, repair_errors=repair_errors,
                              previous_extraction=previous_extraction))
        except Exception as exc:  # one bad filing must not kill the batch
            return ExtractionResult(status="error", detail=f"{type(exc).__name__}: {exc}", **base)
        status = ("insufficient_evidence"
                  if extraction.get("overall_uncertainty") == "insufficient_evidence"
                  and not extraction.get("signals") else "ok")
        result = ExtractionResult(status=status, extraction=extraction, **base)
        self._cache[key] = result
        return result

    def _live_extract(self, req: ExtractionRequest,
                      repair_errors: list[str] | None = None,
                      previous_extraction: dict | None = None) -> dict:
        payload = {"model": self.config.model,
                   "messages": build_prompt(req, repair_errors=repair_errors,
                                            previous_extraction=previous_extraction),
                   "max_tokens": self.config.max_output_tokens, "temperature": 0}
        headers = {"Authorization": f"Bearer {self.config.api_key}",
                   "Content-Type": "application/json"}
        url = f"{self.config.base_url}/chat/completions"
        if self.transport is not None:
            response = self.transport(url, headers, payload)
        else:
            request = urllib.request.Request(
                url, data=json.dumps(payload).encode(), headers=headers, method="POST")
            with urllib.request.urlopen(request, timeout=self.config.timeout_s) as resp:
                response = json.loads(resp.read().decode())
        content = response["choices"][0]["message"]["content"]
        return parse_model_json(content)


def _demo() -> None:
    client = NebiusClient(NebiusConfig.from_env({}))  # mock, offline
    req = ExtractionRequest(
        ticker="DEMO", accession_number="0000000000-26-000001", filing_type="10-Q",
        filed_at="2026-11-19T21:05:00Z", section="MD&A", tier="latest",
        excerpt=("Supply constraints continued to limit shipments of certain "
                 "products during the quarter. Demand remained uncertain and "
                 "margin pressure increased across several product lines. "
                 "The company updated its guidance for the coming year."))
    print(json.dumps(client.config.summary(), indent=2))
    print(json.dumps(client.estimate_batch([req]), indent=2))
    result = client.extract_one(req)
    print(result.status, f"est ${result.estimated_cost_usd:.6f}",
          f"remaining ${client.tracker.remaining_usd:.4f}")
    print(json.dumps(result.extraction, indent=2))


if __name__ == "__main__":
    _demo()
