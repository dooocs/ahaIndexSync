"""6D Controlled Atomic Tagging Schema & PersonDossier Contract (`people-weekly.json`).

Design principle:
  - Top-level UI tabs (`独立开发者` / `内容社区` / `其他`) are derived deterministically
    from `deliverable` (`derive_top_category`), never hand-assigned independently.
  - Adding a new top-level tab in the future requires changing one mapping rule
    without re-scraping or re-tagging historical profiles.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

PEOPLE_TOP_CATEGORIES: tuple[str, ...] = ("独立开发者", "内容社区", "其他")

# Dimension 1: Core deliverable medium (drives top-level category deterministically)
DELIVERABLE_TO_CATEGORY: dict[str, str] = {
    "software_saas_app": "独立开发者",
    "open_source_tool": "独立开发者",
    "newsletter_media": "内容社区",
    "podcast_video": "内容社区",
    "community_network": "内容社区",
    "digital_asset": "内容社区",
    "consulting_design": "其他",
    "offline_shop_craft": "其他",
    "career_transition": "其他",
    "body_personal_os": "其他",
}
DELIVERABLE_TYPES = frozenset(DELIVERABLE_TO_CATEGORY)

# Dimension 2: Organization & operating scale (preserves OPC badge/filtering orthogonally)
ORG_SCALES = frozenset({"opc_solo", "micro_team_2_5", "in_job_builder", "career_role"})

# Dimension 3: Evidence & ledger verification hardness
PROOF_LEVELS = frozenset({"tier1_platform_verified", "tier2_cross_interview", "tier3_self_ledger"})

# Dimension 4: Closed-loop maturity stage (People equivalent of Wooden-Barrel L0~L3)
STAGES = frozenset(
    {
        "S3_compounding_exit",
        "S2_fulltime_closed_loop",
        "S1_first_revenue_loop",
        "S0_zero_to_one_or_postmortem",
    }
)
STAGE_TO_DOSSIER_LABEL: dict[str, str] = {
    "S3_compounding_exit": "中阶标杆",
    "S2_fulltime_closed_loop": "中阶标杆",
    "S1_first_revenue_loop": "0→1 已跑通",
    "S0_zero_to_one_or_postmortem": "0→1 已跑通",
}

# Dimension 5: Origin context (up to 2 per person)
ORIGIN_CONTEXTS = frozenset(
    {
        "student_campus",
        "non_cs_self_taught",
        "ai_assisted_coder",
        "parenting_high_load",
        "reboot_after_loss",
        "low_cost_geo",
    }
)

# Dimension 6: Market & 180-day metabolic freshness state
MARKETS = frozenset({"cn", "overseas"})
FRESHNESS_STATES = frozenset(
    {
        "active_growing",
        "steady_running",
        "pivoted_new",
        "honest_postmortem",
        "stale_inactive",
        "disqualified",
    }
)

VALID_DOSSIER_STAGES = frozenset({"0→1 已跑通", "中阶标杆", "进行中"})
VALID_WORK_STATUSES = frozenset({"主力在跑", "已退出", "已开源交接", "已关停", "持续迭代", "成果凭证"})
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


_TRACKING_QUERY_KEYS = frozenset({"ref", "fbclid", "gclid", "mc_cid", "mc_eid", "spm", "s", "t"})


def is_https_url(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 512 or any(ch.isspace() for ch in value):
        return False
    parts = urlsplit(value)
    return parts.scheme == "https" and bool(parts.netloc) and "." in parts.netloc


def clean_public_https_url(value: object) -> str:
    """Normalizes an HTTPS URL and strips UTM/affiliate tracking query parameters."""
    if not isinstance(value, str):
        return ""
    trimmed = value.strip()
    if not is_https_url(trimmed):
        return ""
    parts = urlsplit(trimmed)
    kept_qs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_KEYS
    ]
    cleaned = urlunsplit(("https", parts.netloc.lower(), parts.path, urlencode(kept_qs), ""))
    return cleaned if is_https_url(cleaned) else ""


def derive_top_category(deliverable: str) -> str:
    if deliverable not in DELIVERABLE_TO_CATEGORY:
        raise ValueError(f"Invalid deliverable tag: {deliverable!r}")
    return DELIVERABLE_TO_CATEGORY[deliverable]


@dataclass(frozen=True)
class PersonTagBundle:
    deliverable: str
    org_scale: str
    proof_level: str
    stage: str
    market: str
    freshness: str
    origins: tuple[str, ...] = field(default_factory=tuple)
    updated_at: str = ""

    @property
    def category(self) -> str:
        return derive_top_category(self.deliverable)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "deliverable": self.deliverable,
            "category": self.category,
            "org_scale": self.org_scale,
            "proof_level": self.proof_level,
            "stage": self.stage,
            "origins": list(self.origins),
            "market": self.market,
            "freshness": self.freshness,
        }
        if self.updated_at:
            payload["updatedAt"] = self.updated_at
        return payload


@dataclass
class PersonCandidateLead:
    slug: str
    name: str
    role: str = ""
    x_handle: str = ""
    github_handle: str = ""
    primary_domain: str = ""
    work_name: str = ""
    work_url: str = ""
    source_urls: list[str] = field(default_factory=list)
    source_titles: dict[str, str] = field(default_factory=dict)
    evidence_texts: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    channels: set[str] = field(default_factory=set)
    first_seen_at: str = ""
    last_seen_at: str = ""


def validate_tag_bundle(raw: object) -> tuple[bool, str]:
    if not isinstance(raw, dict):
        return False, "tag_bundle_not_object"
    deliverable = raw.get("deliverable")
    if deliverable not in DELIVERABLE_TYPES:
        return False, f"invalid_deliverable:{deliverable!r}"
    expected_cat = derive_top_category(deliverable)
    if raw.get("category") is not None and raw.get("category") != expected_cat:
        return False, f"category_deliverable_mismatch:{raw.get('category')!r}!={expected_cat!r}"
    if raw.get("org_scale") not in ORG_SCALES:
        return False, f"invalid_org_scale:{raw.get('org_scale')!r}"
    if raw.get("proof_level") not in PROOF_LEVELS:
        return False, f"invalid_proof_level:{raw.get('proof_level')!r}"
    if raw.get("stage") not in STAGES:
        return False, f"invalid_stage:{raw.get('stage')!r}"
    if raw.get("market") not in MARKETS:
        return False, f"invalid_market:{raw.get('market')!r}"
    if raw.get("freshness") not in FRESHNESS_STATES:
        return False, f"invalid_freshness:{raw.get('freshness')!r}"
    origins = raw.get("origins", [])
    if (
        not isinstance(origins, list)
        or len(origins) > 2
        or len(origins) != len(set(origins))
        or any(o not in ORIGIN_CONTEXTS for o in origins)
    ):
        return False, f"invalid_origins:{origins!r}"
    return True, "ok"


def validate_person_dossier(raw: object, tags: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Enforces 1:1 compatibility with dooocs/ahaIndex2 `PersonDossier` TypeScript contract."""
    if not isinstance(raw, dict):
        return False, "dossier_not_object"
    slug = raw.get("slug")
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        return False, f"invalid_dossier_slug:{slug!r}"
    for req_str in ("name", "role", "headline", "cardWorks", "cardSummary", "tryThis", "verifiedAt"):
        val = raw.get(req_str)
        if not isinstance(val, str) or len(val.strip()) < 2:
            return False, f"missing_dossier_field:{slug}.{req_str}"
    if len(raw["cardSummary"].strip()) <= 10:
        return False, f"card_summary_too_short:{slug}"

    cat = raw.get("category")
    if cat not in PEOPLE_TOP_CATEGORIES:
        return False, f"invalid_dossier_category:{slug}.{cat!r}"
    if tags and derive_top_category(tags["deliverable"]) != cat:
        return False, f"dossier_tag_category_mismatch:{slug}"

    if raw.get("stage") not in VALID_DOSSIER_STAGES:
        return False, f"invalid_dossier_stage:{slug}.{raw.get('stage')!r}"

    facts = raw.get("cardFacts")
    if (
        not isinstance(facts, list)
        or len(facts) != 3
        or not all(
            isinstance(pair, list)
            and len(pair) == 2
            and all(isinstance(x, str) and x.strip() for x in pair)
            for pair in facts
        )
    ):
        return False, f"invalid_card_facts:{slug}"

    works = raw.get("works")
    if not isinstance(works, list) or len(works) < 1:
        return False, f"missing_works:{slug}"
    for w in works:
        if not isinstance(w, dict):
            return False, f"invalid_work_object:{slug}"
        if (
            not isinstance(w.get("name"), str)
            or not w["name"].strip()
            or not isinstance(w.get("tagline"), str)
            or not w["tagline"].strip()
            or w.get("status") not in VALID_WORK_STATUSES
            or not isinstance(w.get("metric"), str)
            or not w["metric"].strip()
        ):
            return False, f"invalid_work_fields:{slug}"
        if w.get("url") is not None and not is_https_url(w["url"]):
            return False, f"work_non_https_url:{slug}"

    ledger = raw.get("ledger")
    if not isinstance(ledger, dict):
        return False, f"missing_ledger:{slug}"
    items = ledger.get("items")
    caveat = ledger.get("caveat")
    if (
        not isinstance(ledger.get("title"), str)
        or not isinstance(ledger.get("asOf"), str)
        or not isinstance(items, list)
        or len(items) < 3
        or not isinstance(caveat, str)
        or len(caveat.strip()) <= 10
    ):
        return False, f"invalid_ledger:{slug}"

    verdict = raw.get("verdict")
    if not isinstance(verdict, dict) or not isinstance(verdict.get("summary"), str) or len(verdict["summary"].strip()) <= 30:
        return False, f"invalid_verdict:{slug}"

    steps = raw.get("steps")
    if not isinstance(steps, list) or len(steps) < 3:
        return False, f"insufficient_steps:{slug}"

    pitfalls = raw.get("pitfalls")
    if not isinstance(pitfalls, list) or len(pitfalls) < 2:
        return False, f"insufficient_pitfalls:{slug}"

    toolkit = raw.get("toolkit")
    if not isinstance(toolkit, list) or len(toolkit) < 3:
        return False, f"insufficient_toolkit:{slug}"

    profiles = raw.get("profiles", [])
    if not isinstance(profiles, list) or any(not isinstance(p, dict) or not is_https_url(p.get("url")) for p in profiles):
        return False, f"invalid_profiles:{slug}"

    sources = raw.get("sources")
    if (
        not isinstance(sources, list)
        or len(sources) < 2
        or any(
            not isinstance(s, dict)
            or not isinstance(s.get("title"), str)
            or not s["title"].strip()
            or not isinstance(s.get("platform"), str)
            or not s["platform"].strip()
            or not is_https_url(s.get("url"))
            for s in sources
        )
    ):
        return False, f"invalid_sources:{slug}"

    return True, "ok"
