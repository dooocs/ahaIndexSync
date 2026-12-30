"""1.1 LLM API Specialist Verification Agent (`agent.ai.llm_api`).

Standardizes heterogeneous LLM API free tiers (per-call points, token packs,
one-off cash credits, GPU compute units / Neurons, and rate-limited ¥0/$0
models) onto a dual benchmark unit:
  - Flash benchmark: `DeepSeek-V4.1-Flash-1214` free calls (per day / month / one-off)
  - Pro benchmark:   `DeepSeek-V4-Pro` free calls (per day / month / one-off)

Also enforces a 7-gate constraint checklist and deterministic wooden-barrel
capacity capping (`L0` ~ `L3`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import re
from typing import Any

from stages.agents.taxonomy import (
    BaseL2DealAgent,
    CommonDealEnvelope,
    EvidenceProof,
    register_specialist_agent,
)

DEEPSEEK_FLASH_ANCHOR = "DeepSeek-V4.1-Flash-1214"
DEEPSEEK_PRO_ANCHOR = "DeepSeek-V4-Pro"

# Standard horizontal comparison profile: 4,000 input tokens + 1,000 output tokens = 5,000 tokens / call
STANDARD_CALL_INPUT_TOKENS = 4_000
STANDARD_CALL_OUTPUT_TOKENS = 1_000
STANDARD_CALL_TOTAL_TOKENS = STANDARD_CALL_INPUT_TOKENS + STANDARD_CALL_OUTPUT_TOKENS

VALID_MATCH_MODES = frozenset(
    {
        "exact",
        "same_family_nearest",
        "vendor_equivalent",
        "legacy_or_small_model_only",
        "small_model_only",
        "byok_excluded",
        "paid_method_gated",
        "not_offered",
    }
)

BANNED_UNLIMITED_CLAIM_RE = re.compile(r"不限次|无限次|无限调用|无限制调用")
VALID_PERIODS = frozenset({"per_day", "per_month", "one_off", "none"})
VALID_KYC_GATES = frozenset(
    {
        "none_email",
        "cn_phone",
        "platform_realname",
        "linked_cloud_realname",
        "enterprise_only",
        "overseas_card_or_phone",
    }
)
VALID_CLAIM_ACTIONS = frozenset(
    {
        "auto_grant",
        "activate_once",
        "daily_web_login",
        "deposit_to_unlock",
        "community_task",
    }
)
VALID_EXPIRY_POLICIES = frozenset({"expire_24h", "expire_monthly", "one_off_ttl_days", "never_expire"})
VALID_OVERAGE_RISKS = frozenset({"hard_stop_429", "auto_payg_charge", "ban_on_abuse_retry"})

NEGATIVE_FREE_PATTERNS = re.compile(
    r"Free\s+Users\s+None[\s-]+yes\s*\(credits\s+purchase\s+required\)|"
    r"免费(?:版|额度|套餐)(?:已|即将)?(?:下线|取消|停止)|停止发放新的免费资源包",
    re.I,
)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


@dataclass(frozen=True)
class AnchorCallQuota:
    benchmark_model: str
    match_mode: str
    actual_model: str
    free_calls: int | str  # int calls or "unlimited_rate_capped"
    period: str
    headline: str
    formula: str
    one_off_bonus: str = ""


@dataclass(frozen=True)
class LlmApiMeteringResult:
    flash: AnchorCallQuota
    pro: AnchorCallQuota
    equivalent_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_family": "deepseek_call_benchmark_v1",
            "standard_call_tokens": {
                "input": STANDARD_CALL_INPUT_TOKENS,
                "output": STANDARD_CALL_OUTPUT_TOKENS,
                "total": STANDARD_CALL_TOTAL_TOKENS,
            },
            "flash_quota": {
                "benchmark_model": self.flash.benchmark_model,
                "match_mode": self.flash.match_mode,
                "actual_model": self.flash.actual_model,
                "free_calls": self.flash.free_calls,
                "period": self.flash.period,
                "headline": self.flash.headline,
                "formula": self.flash.formula,
                "one_off_bonus": self.flash.one_off_bonus,
            },
            "pro_quota": {
                "benchmark_model": self.pro.benchmark_model,
                "match_mode": self.pro.match_mode,
                "actual_model": self.pro.actual_model,
                "free_calls": self.pro.free_calls,
                "period": self.pro.period,
                "headline": self.pro.headline,
                "formula": self.pro.formula,
                "one_off_bonus": self.pro.one_off_bonus,
            },
            "equivalent_note": self.equivalent_note,
        }


@dataclass(frozen=True)
class LlmApiConstraintSchema:
    headline_tags: tuple[str, ...]
    kyc_gate: str
    claim_action: str
    expiry_policy: str
    max_concurrency: int | None
    rpm: int | None
    rpd: int | None
    tpm: int | None
    overage_risk: str
    network: str  # "cn_direct" | "overseas_proxy_needed"
    protocols: tuple[str, ...]
    commercial_ok: bool
    trains_on_free_inputs: bool | None
    rolling_deprecation: bool

    def validate(self) -> None:
        if self.kyc_gate not in VALID_KYC_GATES:
            raise ValueError(f"Invalid kyc_gate: {self.kyc_gate!r}")
        if self.claim_action not in VALID_CLAIM_ACTIONS:
            raise ValueError(f"Invalid claim_action: {self.claim_action!r}")
        if self.expiry_policy not in VALID_EXPIRY_POLICIES:
            raise ValueError(f"Invalid expiry_policy: {self.expiry_policy!r}")
        if self.overage_risk not in VALID_OVERAGE_RISKS:
            raise ValueError(f"Invalid overage_risk: {self.overage_risk!r}")
        if self.network not in ("cn_direct", "overseas_proxy_needed"):
            raise ValueError(f"Invalid network: {self.network!r}")
        if not self.headline_tags:
            raise ValueError("headline_tags must not be empty")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return {
            "headline_tags": list(self.headline_tags),
            "kyc_gate": self.kyc_gate,
            "claim_action": self.claim_action,
            "expiry_policy": self.expiry_policy,
            "rate_wall": {
                "max_concurrency": self.max_concurrency,
                "rpm": self.rpm,
                "rpd": self.rpd,
                "tpm": self.tpm,
            },
            "overage_risk": self.overage_risk,
            "access_compat": {
                "network": self.network,
                "protocols": list(self.protocols),
            },
            "legal_privacy": {
                "commercial_ok": self.commercial_ok,
                "trains_on_free_inputs": self.trains_on_free_inputs,
                "rolling_deprecation": self.rolling_deprecation,
            },
        }


class LlmApiQuotaCalculator:
    """Deterministic calculator converting vendor units into standard call counts."""

    @staticmethod
    def from_points(daily_or_monthly_points: float, cost_per_call: float) -> int:
        if daily_or_monthly_points <= 0 or cost_per_call <= 0:
            return 0
        return math.floor(daily_or_monthly_points / cost_per_call)

    @staticmethod
    def from_tokens(
        total_tokens: int | None = None,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> int:
        if total_tokens is not None:
            return max(0, total_tokens // STANDARD_CALL_TOTAL_TOKENS)
        if input_tokens is not None and output_tokens is not None:
            return max(
                0,
                min(
                    input_tokens // STANDARD_CALL_INPUT_TOKENS,
                    output_tokens // STANDARD_CALL_OUTPUT_TOKENS,
                ),
            )
        return 0

    @staticmethod
    def from_cash_credit(credit_amount: float, price_per_m_input: float, price_per_m_output: float) -> int:
        if credit_amount <= 0:
            return 0
        per_call_cost = (
            (STANDARD_CALL_INPUT_TOKENS / 1_000_000.0) * price_per_m_input
            + (STANDARD_CALL_OUTPUT_TOKENS / 1_000_000.0) * price_per_m_output
        )
        if per_call_cost <= 0:
            return 0
        return math.floor(credit_amount / per_call_cost)

    @staticmethod
    def from_compute_units(total_units: float, units_per_m_input: float, units_per_m_output: float) -> int:
        if total_units <= 0:
            return 0
        units_per_call = (
            (STANDARD_CALL_INPUT_TOKENS / 1_000_000.0) * units_per_m_input
            + (STANDARD_CALL_OUTPUT_TOKENS / 1_000_000.0) * units_per_m_output
        )
        if units_per_call <= 0:
            return 0
        return math.floor(total_units / units_per_call)

    @staticmethod
    def from_rate_limits(*, rpd: int | None = None, tpd: int | None = None) -> int | str:
        caps: list[int] = []
        if rpd is not None and rpd >= 0:
            caps.append(rpd)
        if tpd is not None and tpd >= 0:
            caps.append(tpd // STANDARD_CALL_TOTAL_TOKENS)
        if not caps:
            return "low_concurrency_throttled"
        return min(caps)


def compute_llm_barrel_level(
    metering: LlmApiMeteringResult,
    constraints: LlmApiConstraintSchema,
    *,
    effective_daily_calls: int,
) -> str:
    """Deterministically enforce wooden-barrel capacity ceilings (`L0` ~ `L3`)."""
    constraints.validate()
    if constraints.kyc_gate == "enterprise_only":
        return "L0"
    if constraints.claim_action in ("daily_web_login", "community_task"):
        return "L0"
    if not constraints.commercial_ok or constraints.trains_on_free_inputs is True:
        return "L0"
    if constraints.max_concurrency is not None and constraints.max_concurrency <= 1:
        return "L0"
    if metering.flash.match_mode in ("small_model_only", "legacy_or_small_model_only"):
        return "L0"
    if metering.flash.period == "one_off" and not metering.equivalent_note:
        return "L0"
    if effective_daily_calls <= 50:
        return "L0"
    if effective_daily_calls >= 500 and (
        (constraints.max_concurrency is not None and constraints.max_concurrency >= 10)
        or (constraints.rpm is not None and constraints.rpm >= 60)
    ):
        return "L2"
    return "L1"


def _compute_anchor(spec: dict[str, Any], benchmark_model: str) -> AnchorCallQuota:
    mode = spec["match_mode"]
    if mode not in VALID_MATCH_MODES:
        raise ValueError(f"Invalid match_mode: {mode!r}")
    period = spec.get("period", "none")
    if period not in VALID_PERIODS:
        raise ValueError(f"Invalid period: {period!r}")
    actual_model = spec.get("actual_model", benchmark_model)

    if mode in (
        "byok_excluded",
        "paid_method_gated",
        "not_offered",
        "small_model_only",
        "legacy_or_small_model_only",
    ) or (mode == "vendor_equivalent" and "billing_mode" not in spec):
        calls: int | str = 0
        formula = spec.get("reason", "无当代主力同档免费额度")
    else:
        billing = spec["billing_mode"]
        if billing == "per_call_points":
            calls = LlmApiQuotaCalculator.from_points(spec["points_budget"], spec["points_per_call"])
            formula = f"floor({spec['points_budget']} 积分 ÷ {spec['points_per_call']} 积分/次) = {calls}"
        elif billing == "token_pack":
            calls = LlmApiQuotaCalculator.from_tokens(
                spec.get("total_tokens"),
                input_tokens=spec.get("input_tokens"),
                output_tokens=spec.get("output_tokens"),
            )
            formula = f"floor({spec.get('total_tokens')} Tokens ÷ {STANDARD_CALL_TOTAL_TOKENS} Tokens/次) = {calls}"
        elif billing == "cash_credit":
            calls = LlmApiQuotaCalculator.from_cash_credit(
                spec["credit_amount"], spec["price_per_m_input"], spec["price_per_m_output"]
            )
            formula = f"floor({spec['credit_amount']} 赠金 ÷ 单次标准调用成本) = {calls}"
        elif billing == "compute_units":
            calls = LlmApiQuotaCalculator.from_compute_units(
                spec["units_budget"], spec["units_per_m_input"], spec["units_per_m_output"]
            )
            formula = f"floor({spec['units_budget']} 算力单元 ÷ 单次 4K入+1K出消耗) = {calls}"
        elif billing == "rate_limited_free_model":
            calls = LlmApiQuotaCalculator.from_rate_limits(rpd=spec.get("rpd"), tpd=spec.get("tpd"))
            formula = f"min(RPD={spec.get('rpd')}, floor(TPD={spec.get('tpd')}/5000)) = {calls}"
        else:
            raise ValueError(f"Unknown billing_mode: {billing!r}")

    period_suffix = {
        "per_day": " / 天",
        "per_month": " / 月",
        "one_off": "（一次性）",
        "none": "",
    }[period]
    headline = spec.get("headline") or (
        f"{calls} 次{period_suffix}" if isinstance(calls, int) else f"动态限频{period_suffix}"
    )
    return AnchorCallQuota(
        benchmark_model=benchmark_model,
        match_mode=mode,
        actual_model=actual_model,
        free_calls=calls,
        period=period,
        headline=headline,
        formula=formula,
        one_off_bonus=spec.get("one_off_bonus", ""),
    )


class LlmApiDealAgent(BaseL2DealAgent):
    """Specialist verification agent for `(ai, LLM API)`."""

    group = "ai"
    sub_dimension = "LLM API"
    agent_id = "agent.ai.llm_api"
    agent_version = "1.0.0"

    def evaluate(self, payload: dict[str, Any], docs: dict[str, str], now: datetime) -> CommonDealEnvelope:
        provider_id = payload["provider_id"]
        provider_name = payload["provider_name"]
        market = payload.get("market", "cn")

        # 1. Check all supplied documents for explicit free-tier withdrawal / zero-credit notices
        for url, raw_text in docs.items():
            if NEGATIVE_FREE_PATTERNS.search(raw_text):
                return CommonDealEnvelope(
                    group=self.group,
                    sub_dimension=self.sub_dimension,
                    agent_id=self.agent_id,
                    agent_version=self.agent_version,
                    market=market,
                    provider_id=provider_id,
                    provider_name=provider_name,
                    checked_at=now.isoformat(),
                    barrel_level="rejected",
                    metering={"rejected_reason": f"negative_free_policy_detected:{url}"},
                    constraints={},
                    proofs=(),
                )

        # 2. Verify every evidence proof carries a verbatim contiguous substring in its official doc
        verified_proofs: list[EvidenceProof] = []
        for p in payload.get("proofs", ()):
            url = p["url"]
            quote = p.get("quote", "")
            api_assertion = p.get("api_assertion", "")
            if url not in docs:
                return self._reject(payload, now, f"missing_doc:{url}")
            if quote and _compact(quote) not in _compact(docs[url]):
                return self._reject(payload, now, f"verbatim_quote_mismatch:{p['field']}")
            if not quote and not api_assertion:
                return self._reject(payload, now, f"empty_proof:{p['field']}")
            verified_proofs.append(
                EvidenceProof(field=p["field"], url=url, quote=quote, api_assertion=api_assertion)
            )

        if not verified_proofs:
            return self._reject(payload, now, "no_proofs_supplied")

        # 3. Deterministic quota conversion onto DeepSeek-V4.1-Flash-1214 & DeepSeek-V4-Pro
        flash_q = _compute_anchor(payload["flash_spec"], DEEPSEEK_FLASH_ANCHOR)
        pro_q = _compute_anchor(payload["pro_spec"], DEEPSEEK_PRO_ANCHOR)
        eq_note = payload.get("equivalent_note", "")
        if any(BANNED_UNLIMITED_CLAIM_RE.search(txt) for txt in (flash_q.headline, pro_q.headline, eq_note)):
            return self._reject(payload, now, "banned_unlimited_claim")
        metering = LlmApiMeteringResult(
            flash=flash_q,
            pro=pro_q,
            equivalent_note=eq_note,
        )

        # 4. Validate 7-gate constraints and compute wooden-barrel capacity level
        c_raw = payload["constraints"]
        constraints = LlmApiConstraintSchema(
            headline_tags=tuple(c_raw["headline_tags"]),
            kyc_gate=c_raw["kyc_gate"],
            claim_action=c_raw["claim_action"],
            expiry_policy=c_raw["expiry_policy"],
            max_concurrency=c_raw.get("max_concurrency"),
            rpm=c_raw.get("rpm"),
            rpd=c_raw.get("rpd"),
            tpm=c_raw.get("tpm"),
            overage_risk=c_raw["overage_risk"],
            network=c_raw["network"],
            protocols=tuple(c_raw.get("protocols", ("openai_sdk",))),
            commercial_ok=bool(c_raw["commercial_ok"]),
            trains_on_free_inputs=c_raw.get("trains_on_free_inputs"),
            rolling_deprecation=bool(c_raw.get("rolling_deprecation", False)),
        )
        effective_daily = int(
            payload.get(
                "effective_daily_calls",
                200
                if flash_q.free_calls == "low_concurrency_throttled" and flash_q.period == "per_day"
                else flash_q.free_calls
                if isinstance(flash_q.free_calls, int) and flash_q.period == "per_day"
                else 0,
            )
        )
        level = compute_llm_barrel_level(metering, constraints, effective_daily_calls=effective_daily)

        return CommonDealEnvelope(
            group=self.group,
            sub_dimension=self.sub_dimension,
            agent_id=self.agent_id,
            agent_version=self.agent_version,
            market=market,
            provider_id=provider_id,
            provider_name=provider_name,
            checked_at=now.isoformat(),
            barrel_level=level,
            metering=metering.to_dict(),
            constraints=constraints.to_dict(),
            proofs=tuple(verified_proofs),
        )

    def _reject(self, payload: dict[str, Any], now: datetime, reason: str) -> CommonDealEnvelope:
        return CommonDealEnvelope(
            group=self.group,
            sub_dimension=self.sub_dimension,
            agent_id=self.agent_id,
            agent_version=self.agent_version,
            market=payload.get("market", "cn"),
            provider_id=payload["provider_id"],
            provider_name=payload["provider_name"],
            checked_at=now.isoformat(),
            barrel_level="rejected",
            metering={"rejected_reason": reason},
            constraints={},
            proofs=(),
        )


register_specialist_agent(LlmApiDealAgent())
