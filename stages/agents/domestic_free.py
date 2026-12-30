"""L2 Specialist Verification Agents for Mainland China Developer Free Tiers.

Registers deterministic specialist agents across 10 core non-LLM sub-dimensions
of the 6x21 demand taxonomy:
  - storage: Supabase / BaaS (`agent.storage.baas`), 云数据库 (`agent.storage.db`),
             Redis / KV 缓存 (`agent.storage.kv`), 对象存储与图床 (`agent.storage.oss`)
  - reach:   邮件发送 (`agent.reach.email`), 用户登录 Auth (`agent.reach.auth`)
  - data:    AI 联网搜索 (`agent.data.search`)
  - ai:      机器翻译 (`agent.ai.mt`)
  - ops:     代码与 CI 构建 (`agent.ops.ci`), 报错与运维告警 (`agent.ops.alert`)

Every specialist agent enforces:
  1. Negative-policy / withdrawal rejection across all fetched official docs.
  2. Verbatim contiguous substring matching for every supplied official proof.
  3. Sub-dimension-specific metering validation and anti-hype rejection.
  4. Deterministic wooden-barrel capacity level (`L0` ~ `L3`).
"""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from stages.agents.taxonomy import (
    BaseL2DealAgent,
    CommonDealEnvelope,
    EvidenceProof,
    classify_demand_route,
    get_specialist_agent,
    register_specialist_agent,
)

NEGATIVE_POLICY_RE = re.compile(
    r"免费(?:版|额度|套餐)(?:已|即将)?(?:下线|取消|停止)|停止发放新的免费资源包|"
    r"仅限新用户|仅限试用|不再支持新用户|不支持中国大陆|仅限企业实名|强制自动续费",
    re.I,
)

DECEPTIVE_CLAIM_RE = re.compile(r"无限免费|永久不限量存储|永久无限额")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text).replace(",", "，").lower()


class _BaseDomesticFreeAgent(BaseL2DealAgent):
    """Shared deterministic verification harness for L2 domestic free-tier agents."""

    required_metering_fields: tuple[str, ...] = ()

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

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        raise NotImplementedError

    def evaluate(self, payload: dict[str, Any], docs: dict[str, str], now: datetime) -> CommonDealEnvelope:
        for url, raw_text in docs.items():
            if NEGATIVE_POLICY_RE.search(raw_text):
                return self._reject(payload, now, f"negative_policy_detected:{url}")

        verified_proofs: list[EvidenceProof] = []
        for proof in payload.get("proofs", ()):
            url = proof["url"]
            quote = proof.get("quote", "")
            api_assertion = proof.get("api_assertion", "")
            if url not in docs:
                return self._reject(payload, now, f"missing_doc:{url}")
            if quote and _compact(quote) not in _compact(docs[url]):
                return self._reject(payload, now, f"verbatim_quote_mismatch:{proof['field']}")
            if not quote and not api_assertion:
                return self._reject(payload, now, f"empty_proof:{proof['field']}")
            verified_proofs.append(
                EvidenceProof(field=proof["field"], url=url, quote=quote, api_assertion=api_assertion)
            )
        if not verified_proofs:
            return self._reject(payload, now, "no_proofs_supplied")

        metering = dict(payload.get("metering") or {})
        for req_key in self.required_metering_fields:
            if req_key not in metering or metering[req_key] in (None, ""):
                return self._reject(payload, now, f"missing_metering_field:{req_key}")
        if any(
            isinstance(v, str) and DECEPTIVE_CLAIM_RE.search(v)
            for v in metering.values()
        ):
            return self._reject(payload, now, "deceptive_unlimited_claim")

        constraints = dict(payload.get("constraints") or {})
        if not constraints.get("headline_tags"):
            return self._reject(payload, now, "missing_headline_tags")
        if constraints.get("is_one_off_trial_only"):
            return self._reject(payload, now, "one_off_trial_excluded")

        level = self._compute_barrel_level(metering, constraints)
        return CommonDealEnvelope(
            group=self.group,
            sub_dimension=self.sub_dimension,
            agent_id=self.agent_id,
            agent_version=self.agent_version,
            market=payload.get("market", "cn"),
            provider_id=payload["provider_id"],
            provider_name=payload["provider_name"],
            checked_at=now.isoformat(),
            barrel_level=level,
            metering=metering,
            constraints=constraints,
            proofs=tuple(verified_proofs),
        )


class BaasDealAgent(_BaseDomesticFreeAgent):
    """4.1 Supabase / BaaS specialist verifier."""

    group = "storage"
    sub_dimension = "Supabase / BaaS"
    agent_id = "agent.storage.baas"
    required_metering_fields = ("spec_summary", "storage_gb", "cycle")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        if constraints.get("dev_test_only") or constraints.get("expires_after_launch_days"):
            return "L1"
        if constraints.get("idle_pause_days") or not constraints.get("has_sla"):
            return "L1"
        if float(metering["storage_gb"]) >= 2.0 and constraints.get("supports_upgrade"):
            return "L2"
        return "L1"


class CloudDbDealAgent(_BaseDomesticFreeAgent):
    """4.2 Cloud database specialist verifier."""

    group = "storage"
    sub_dimension = "云数据库"
    agent_id = "agent.storage.db"
    required_metering_fields = ("engine", "storage_gb", "max_connections")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        if constraints.get("shared_instance") or constraints.get("locks_on_overage") or not constraints.get("has_auto_backup"):
            return "L1" if float(metering["storage_gb"]) >= 0.1 else "L0"
        if float(metering["storage_gb"]) >= 1.0 and int(metering["max_connections"]) >= 50:
            return "L2"
        return "L1"


class KvCacheDealAgent(_BaseDomesticFreeAgent):
    """4.3 Redis / KV cache specialist verifier."""

    group = "storage"
    sub_dimension = "Redis / KV 缓存"
    agent_id = "agent.storage.kv"
    required_metering_fields = ("reads_per_month", "writes_per_month", "storage_gb")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        reads = int(metering["reads_per_month"])
        writes = int(metering["writes_per_month"])
        if reads >= 500_000 and writes >= 10_000 and float(metering["storage_gb"]) >= 0.5:
            return "L2"
        return "L1"


class ObjectStorageDealAgent(_BaseDomesticFreeAgent):
    """4.4 Object storage & image hosting specialist verifier."""

    group = "storage"
    sub_dimension = "对象存储与图床"
    agent_id = "agent.storage.oss"
    required_metering_fields = ("storage_gb", "egress_gb_per_month")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        storage = float(metering["storage_gb"])
        egress = float(metering["egress_gb_per_month"])
        if storage >= 10.0 and egress >= 10.0:
            return "L2"
        return "L1"


class EmailReachDealAgent(_BaseDomesticFreeAgent):
    """5.2 Transactional email specialist verifier."""

    group = "reach"
    sub_dimension = "邮件发送"
    agent_id = "agent.reach.email"
    required_metering_fields = ("daily_quota", "cycle")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        daily = int(metering["daily_quota"])
        if constraints.get("requires_manual_upgrade_request") or daily < 100:
            return "L1"
        if daily >= 200:
            return "L2"
        return "L1"


class AuthReachDealAgent(_BaseDomesticFreeAgent):
    """5.3 User Auth / IDaaS specialist verifier."""

    group = "reach"
    sub_dimension = "用户登录 Auth"
    agent_id = "agent.reach.auth"
    required_metering_fields = ("free_mau_or_accounts",)

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        users = int(metering["free_mau_or_accounts"])
        if users <= 50:
            return "L0"
        if users >= 5_000:
            return "L2"
        return "L1"


class AiSearchDealAgent(_BaseDomesticFreeAgent):
    """2.2 AI Web Search specialist verifier."""

    group = "data"
    sub_dimension = "AI 联网搜索"
    agent_id = "agent.data.search"
    required_metering_fields = ("monthly_calls", "cycle")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        monthly = int(metering["monthly_calls"])
        if monthly < 300:
            return "L0"
        if monthly >= 3_000 and not constraints.get("daily_drip_cap"):
            return "L2"
        return "L1"


class MachineTranslationDealAgent(_BaseDomesticFreeAgent):
    """1.3 Machine Translation specialist verifier."""

    group = "ai"
    sub_dimension = "机器翻译"
    agent_id = "agent.ai.mt"
    required_metering_fields = ("monthly_chars", "qps")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        chars = int(metering["monthly_chars"])
        qps = int(metering["qps"])
        if chars >= 1_000_000 and qps >= 5:
            return "L2"
        if chars >= 50_000:
            return "L1"
        return "L0"


class CiBuildDealAgent(_BaseDomesticFreeAgent):
    """6.3 Code hosting, CI/CD & container registry specialist verifier."""

    group = "ops"
    sub_dimension = "代码与 CI 构建"
    agent_id = "agent.ops.ci"
    required_metering_fields = ("kind", "headline_quota")

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        kind = metering["kind"]
        if kind == "container_registry":
            return "L1" if not constraints.get("has_sla") else "L2"
        if kind == "ci_cd":
            core_hours = float(metering.get("monthly_core_hours", 0))
            if core_hours >= 100 and not constraints.get("seat_cap"):
                return "L3"
            if float(metering.get("monthly_build_minutes", 0)) >= 300:
                return "L2"
        return "L1"


class AlertObservabilityDealAgent(_BaseDomesticFreeAgent):
    """6.1 Error tracking, APM & observability specialist verifier."""

    group = "ops"
    sub_dimension = "报错与运维告警"
    agent_id = "agent.ops.alert"
    required_metering_fields = ("monthly_free_gb",)

    def _compute_barrel_level(self, metering: dict[str, Any], constraints: dict[str, Any]) -> str:
        gb = float(metering["monthly_free_gb"])
        if gb >= 20.0 and not constraints.get("daily_min_floor_gb"):
            return "L3"
        if gb >= 10.0:
            return "L2"
        return "L1"


for _agent_cls in (
    BaasDealAgent,
    CloudDbDealAgent,
    KvCacheDealAgent,
    ObjectStorageDealAgent,
    EmailReachDealAgent,
    AuthReachDealAgent,
    AiSearchDealAgent,
    MachineTranslationDealAgent,
    CiBuildDealAgent,
    AlertObservabilityDealAgent,
):
    register_specialist_agent(_agent_cls())


def verify_domestic_offer_payload(
    candidate: dict[str, Any],
    payload: dict[str, Any],
    docs: dict[str, str],
    now: datetime,
) -> CommonDealEnvelope:
    """Route a domestic offer through the 6x21 taxonomy and run its L2 specialist agent."""
    group, sub = classify_demand_route(candidate)
    agent = get_specialist_agent(group, sub)
    if agent is None:
        raise LookupError(f"No specialist agent registered for route {(group, sub)!r}")
    return agent.evaluate(payload, docs, now)
