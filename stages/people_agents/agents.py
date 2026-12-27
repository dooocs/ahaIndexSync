"""5-Agent Weekly People Discovery, Verification, 6D Tagging & 100-Seat Lifecycle Pipeline.

Agents:
  1. PersonScoutAgent          — Extracts & merges individual builder/creator entities, blocks PR/course spam
  2. PersonVerifierAgent       — Deliverable probe + Cross-Web 2-Source Gate + Verbatim Ledger Audit
  3. PersonTaggerAgent         — Assigns 6D controlled atomic tags & derives top-level category
  4. PersonDossierWriterAgent  — Compiles new `PersonDossier` records & applies incremental ledger deltas
  5. WeeklyLifecycleCurator    — Enforces 100-seat metabolic rotation ("去旧迎新") with Postmortem Immunity
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re
from typing import Any, Callable
from urllib.parse import urlsplit

from infra.llm import call_llm_raw, resolve_tier_endpoint
from stages.deal_devices import device_offer
from stages.people_agents.schema import (
    DELIVERABLE_TYPES,
    FRESHNESS_STATES,
    MARKETS,
    ORG_SCALES,
    ORIGIN_CONTEXTS,
    PROOF_LEVELS,
    STAGE_TO_DOSSIER_LABEL,
    STAGES,
    PersonCandidateLead,
    PersonTagBundle,
    clean_public_https_url,
    derive_top_category,
    is_https_url,
    validate_person_dossier,
    validate_tag_bundle,
)
from stages.people_agents.sources import DeliverableProbeResult, probe_deliverable_health

CN = timezone(timedelta(hours=8))
FEATURED_LIMIT = 100
MAX_WEEKLY_PROMOTIONS = 4
MIN_PROMOTION_SCORE = 75.0
WATCHLIST_TTL_DAYS = 21

# Deterministic anti-spam & disqualification patterns
DISQUALIFIED_SPAM_RE = re.compile(
    r"副业训练营|变现训练营|IP\s*私教|私域陪跑|带你日入|轻松月入过万|加微领资料|扫码进群领|"
    r"割韭菜|躺赚秘籍|无脑搬运|批量起号|get\s+rich\s+quick|passive\s+income\s+masterclass|"
    r"dm\s+me\s+['\"]?[a-z0-9]+['\"]?\s+to\s+get\s+access",
    re.I,
)
VC_MEGA_ROUND_RE = re.compile(
    r"raises?\s+\$(?:[2-9]\d|\d{3,})(?:\.\d+)?\s*m(?:illion)?\b|series\s+[b-f]\s+funding|"
    r"完成(?:数亿|超亿元|[2-9]亿|\d+亿美元)(?:[A-F]轮|融资)",
    re.I,
)
TRIVIAL_HABIT_RE = re.compile(
    r"^(?:早起打卡第\s*\d+\s*天|今日喝水打卡|省咖啡钱小妙招|通勤地铁抢座技巧)$",
    re.I,
)
TITLE_PREFIX_CLEAN_RE = re.compile(r"^(?:Show\s+HN|Launch\s+HN|Tell\s+HN|Ask\s+HN)\s*[:：\-–—]\s*", re.I)
META_LEAK_COPY_RE = re.compile(r"证据池|原文证据|尚未在原文中成文|静态资源清单|未提供更多|无法核实")
URL_EXTRACT_RE = re.compile(r"https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,24}(?:/[^\s\"'<>)\]]*)?")
X_URL_HANDLE_RE = re.compile(r"https?://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{2,15})(?:[/?#]|$)", re.I)
X_EXPLICIT_HANDLE_RE = re.compile(r"(?:\bX\s*@|\btwitter\s*@|@)([A-Za-z0-9_]{2,15})\b", re.I)
X_STRICT_CONTEXT_RE = re.compile(r"(?:\bX\s*@|\btwitter\s*@|\bI\s+am\s+@|\bby\s+@)([A-Za-z0-9_]{2,15})\b", re.I)
GH_HANDLE_RE = re.compile(r"https?://(?:www\.)?github\.com/([A-Za-z0-9-]+)(?:/([A-Za-z0-9._-]+))?")

RESERVED_X_HANDLES = frozenset(
    {
        "home",
        "i",
        "intent",
        "share",
        "search",
        "explore",
        "hashtag",
        "settings",
        "notifications",
        "messages",
        "status",
        "producthunt",
        "ycombinator",
        "hackernews",
        "github",
        "claude",
        "anthropic",
        "anthropics",
        "openai",
        "google",
        "gemini",
        "alibaba",
        "vercel",
        "cloudflare",
        "trustmrr",
    }
)

NON_HUMAN_ORG_SLUGS = frozenset(
    {
        "alibaba",
        "aliyun",
        "alipay",
        "antgroup",
        "google",
        "google-gemini",
        "googleapis",
        "google-deepmind",
        "deepmind",
        "anthropics",
        "anthropic",
        "claude",
        "openai",
        "microsoft",
        "azure",
        "meta",
        "meta-llama",
        "facebook",
        "facebookresearch",
        "apple",
        "amazon",
        "aws",
        "awslabs",
        "nvidia",
        "intel",
        "amd",
        "tencent",
        "bytedance",
        "tiktok",
        "baidu",
        "paddlepaddle",
        "huawei",
        "xiaomi",
        "deepseek",
        "deepseek-ai",
        "qwen",
        "qwenlm",
        "modelscope",
        "zhipuai",
        "thudm",
        "moonshotai",
        "01-ai",
        "mistralai",
        "huggingface",
        "vercel",
        "nextjs",
        "cloudflare",
        "supabase",
        "firebase",
        "stripe",
        "shopify",
        "github",
        "gitlab",
        "docker",
        "kubernetes",
        "apache",
        "linux",
        "mozilla",
        "canonical",
        "redhat",
        "hashicorp",
        "datadog",
        "sentry",
        "posthog",
        "langchain-ai",
        "run-llama",
        "crewaiinc",
        "agno-agi",
        "browser-use",
        "pydantic",
        "astral-sh",
        "shadcn-ui",
        "tailwindlabs",
        "radix-ui",
        "producthunt",
        "ycombinator",
        "hackernews",
        "trustmrr",
        "v2ex",
        "sspai",
        "thesysdev",
        "thesys",
        "nextlevelbuilder",
        "future-agi",
        "futureagi",
    }
)
NON_HUMAN_ORG_PREFIXES = (
    "google-",
    "alibaba-",
    "anthropic-",
    "openai-",
    "microsoft-",
    "meta-",
    "bytedance-",
    "tencent-",
    "deepseek-",
    "qwen-",
)
ORG_ENTITY_WORD_RE = re.compile(
    r"\b(?:inc|llc|ltd|corp|corporation|company|labs?|research|studios?|team|official|"
    r"foundation|institute|university|academy|agency|ventures|capital|partners|"
    r"technologies|technology|solutions|enterprise|collective|group)\b|"
    r"官方|团队|实验室|研究院|有限公司|集团|科技|工作室",
    re.I,
)
BRAND_HANDLE_SUFFIX_RE = re.compile(
    r"^[a-z0-9-]+(?:dev|devs|ai|agi|tech|labs|hq|bot|cli|sdk|ui|api|builder|builders|cloud|org)$"
)

AGGREGATOR_HOSTS = frozenset(
    {
        "trustmrr.com",
        "news.ycombinator.com",
        "v2ex.com",
        "www.v2ex.com",
        "linux.do",
        "producthunt.com",
        "www.producthunt.com",
        "reddit.com",
        "www.reddit.com",
        "x.com",
        "twitter.com",
        "sspai.com",
        "theygotacquired.com",
        "microlaunch.net",
        "uneed.best",
        "devhunt.org",
    }
)


CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def extract_clean_work_name(title: str) -> str:
    """Strips community post prefixes ('Show HN: ') before extracting the product/work name."""
    cleaned = TITLE_PREFIX_CLEAN_RE.sub("", (title or "").strip()).strip()
    if not cleaned:
        return ""
    # Split on subtitle separators (` – `, ` — `, `: `, ` - `)
    parts = re.split(r"\s+[–—\-]\s+|[:：]\s+", cleaned, maxsplit=1)
    candidate = parts[0].strip()
    return (candidate or cleaned)[:48].strip()
def _host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _slugify(raw: str) -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    if len(ascii_part) >= 3:
        return ascii_part[:48].strip("-")
    import hashlib

    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    return f"builder-{digest}"


def is_non_human_entity(name: str, slug: str = "", work_name: str = "") -> bool:
    """Blocks corporate/big-tech organizations, labs, research groups, and repo handles from /people."""
    clean_name = (name or "").strip()
    lower_name = clean_name.lower()
    lower_slug = (slug or "").strip().lower()
    if not clean_name:
        return True
    if lower_name in NON_HUMAN_ORG_SLUGS or lower_slug in NON_HUMAN_ORG_SLUGS:
        return True
    if any(lower_name.startswith(p) or lower_slug.startswith(p) for p in NON_HUMAN_ORG_PREFIXES):
        return True
    if ORG_ENTITY_WORD_RE.search(clean_name):
        return True
    # Repo `owner/repo` disguised as a person where display name is just the org/brand handle
    if "/" in (work_name or ""):
        owner_part = work_name.split("/", 1)[0].strip().lower()
        if owner_part == lower_name and " " not in clean_name and not CJK_RE.search(clean_name):
            return True
    # Single-token ASCII handle ending in brand/product suffixes (`thesysdev`, `nextlevelbuilder`, `futureagi`)
    if " " not in clean_name and not CJK_RE.search(clean_name) and BRAND_HANDLE_SUFFIX_RE.match(lower_name):
        return True
    return False


def _looks_like_richer_human_name(candidate: str, current: str) -> bool:
    cand = (candidate or "").strip()
    curr = (current or "").strip()
    if not cand or is_non_human_entity(cand):
        return False
    if (" " in cand or CJK_RE.search(cand)) and (" " not in curr and not CJK_RE.search(curr)):
        return True
    return False


def is_disqualified_lead(title: str, content: str, url: str = "") -> tuple[bool, str]:
    blob = f"{title}\n{content}"
    if device_offer({"title": title, "benefit": content, "url": url}):
        return True, "device_promo"
    if DISQUALIFIED_SPAM_RE.search(blob):
        return True, "course_or_affiliate_spam"
    if VC_MEGA_ROUND_RE.search(blob):
        return True, "vc_mega_round_pr"
    if TRIVIAL_HABIT_RE.search(title.strip()):
        return True, "trivial_single_tip"
    return False, "ok"


def verify_verbatim_quote(quote: str, evidence_pool: str) -> bool:
    """Enforces ahaIndexSync's mandatory contiguous verbatim substring rule."""
    clean_q = re.sub(r"\s+", "", (quote or "").strip())
    if len(clean_q) < 6:
        return False
    clean_pool = re.sub(r"\s+", "", evidence_pool or "")
    return clean_q in clean_pool


# ─── Agent 1: Scout & Entity Resolver ─────────────────────────────────────────


class PersonScoutAgent:
    """Extracts builder/creator identities from observations and merges cross-platform signals."""

    def extract_and_merge(self, observations: list[dict[str, Any]], now_iso: str) -> list[PersonCandidateLead]:
        by_key: dict[str, PersonCandidateLead] = {}
        alias_to_key: dict[str, str] = {}

        for obs in observations:
            title = str(obs.get("title") or "").strip()
            content = str(obs.get("content") or "").strip()
            obs_url = clean_public_https_url(obs.get("url") or "")
            if not title or not obs_url:
                continue

            extra = obs.get("extra") if isinstance(obs.get("extra"), dict) else {}
            metrics = obs.get("metrics") if isinstance(obs.get("metrics"), dict) else {}
            channel = str(obs.get("sub_source_type") or extra.get("source_tag") or "feed").strip().lower()
            src_type = str(obs.get("source_type") or "").strip().lower()
            if src_type == "code_host" or channel in ("github", "github_trending", "github_search"):
                continue

            bad, _ = is_disqualified_lead(title, content, obs_url)
            if bad:
                continue

            author_name = str(obs.get("author_id") or extra.get("founder_name") or "").strip()
            # Product Hunt multi-maker list: take the primary individual maker name
            if "," in author_name:
                author_name = author_name.split(",", 1)[0].strip()
            author_url = clean_public_https_url(obs.get("author_url") or "")
            website = clean_public_https_url(extra.get("website") or "")
            hn_thread_url = clean_public_https_url(extra.get("hn_url") or "")
            work_name = str(extra.get("startup_name") or "").strip()

            x_handle = ""
            if author_url and ("x.com/" in author_url or "twitter.com/" in author_url):
                m = X_URL_HANDLE_RE.search(author_url)
                if m and m.group(1).lower() not in RESERVED_X_HANDLES:
                    x_handle = m.group(1).lower()
            if not x_handle:
                m = X_URL_HANDLE_RE.search(content) or X_STRICT_CONTEXT_RE.search(content)
                if m and m.group(1).lower() not in RESERVED_X_HANDLES:
                    x_handle = m.group(1).lower()

            gh_handle = ""
            gh_match = GH_HANDLE_RE.search(f"{obs_url} {author_url} {content}")
            if gh_match and gh_match.group(1).lower() not in (
                "orgs",
                "topics",
                "trending",
                "settings",
                "features",
                "explore",
                "marketplace",
                "sponsors",
                *NON_HUMAN_ORG_SLUGS,
            ):
                gh_handle = gh_match.group(1).lower()

            embedded_urls = [
                clean_public_https_url(u.rstrip(".,;:!?)"))
                for u in URL_EXTRACT_RE.findall(content)
            ]
            embedded_urls = [u for u in embedded_urls if u]

            if website and _host_of(website) not in AGGREGATOR_HOSTS:
                work_url = website
            else:
                work_url = next((u for u in embedded_urls if _host_of(u) not in AGGREGATOR_HOSTS), "")
                if not work_url and _host_of(obs_url) not in AGGREGATOR_HOSTS:
                    work_url = obs_url
                # TrustMRR startup verification pages serve as verified deliverable proof when website is omitted
                elif (
                    not work_url
                    and channel == "trustmrr"
                    and obs_url.startswith("https://trustmrr.com/startup/")
                    and float(metrics.get("mrr") or 0) > 0
                ):
                    work_url = obs_url

            primary_domain = (
                _host_of(work_url)
                if work_url and _host_of(work_url) not in ("github.com", "trustmrr.com")
                else ""
            )

            if not author_name:
                if x_handle:
                    author_name = x_handle
                elif gh_handle:
                    author_name = gh_handle
                else:
                    continue

            if not work_name:
                work_name = extract_clean_work_name(title)

            slug_seed = x_handle or gh_handle or (primary_domain.split(".")[0] if primary_domain else "") or author_name
            if is_non_human_entity(author_name, _slugify(slug_seed), work_name):
                continue

            # Entity resolution across X handle, GitHub handle, or product domain
            identity_tokens = [
                f"x:{x_handle}" if x_handle else "",
                f"gh:{gh_handle}" if gh_handle else "",
                f"dom:{primary_domain}" if primary_domain else "",
                f"name:{author_name.lower()}",
            ]
            identity_tokens = [t for t in identity_tokens if t]

            canonical_key = next((alias_to_key[t] for t in identity_tokens if t in alias_to_key), None)
            if canonical_key is None:
                slug_seed = x_handle or gh_handle or primary_domain.split(".")[0] or author_name
                canonical_key = _slugify(slug_seed)
                if canonical_key in by_key:
                    canonical_key = _slugify(f"{slug_seed}-{author_name}")
                by_key[canonical_key] = PersonCandidateLead(
                    slug=canonical_key,
                    name=author_name,
                    role=f"{work_name} 创作者" if work_name else "独立构建者",
                    x_handle=x_handle,
                    github_handle=gh_handle,
                    primary_domain=primary_domain,
                    work_name=work_name,
                    work_url=work_url,
                    first_seen_at=now_iso,
                    last_seen_at=now_iso,
                )

            lead = by_key[canonical_key]
            for t in identity_tokens:
                alias_to_key[t] = canonical_key

            if _looks_like_richer_human_name(author_name, lead.name):
                lead.name = author_name
            if x_handle and not lead.x_handle:
                lead.x_handle = x_handle
            if gh_handle and not lead.github_handle:
                lead.github_handle = gh_handle
            if work_url and (not lead.work_url or _host_of(lead.work_url) == "trustmrr.com"):
                lead.work_url = work_url
            if primary_domain and not lead.primary_domain:
                lead.primary_domain = primary_domain

            for candidate_url in (obs_url, hn_thread_url, work_url, author_url):
                if is_https_url(candidate_url) and candidate_url not in lead.source_urls:
                    lead.source_urls.append(candidate_url)
            lead.source_titles[obs_url] = title
            lead.evidence_texts[obs_url] = f"{title}\n{content}"
            lead.channels.add(channel)
            lead.last_seen_at = now_iso
            for mk, mv in metrics.items():
                if mv is not None:
                    lead.metrics[mk] = mv

        return list(by_key.values())


# ─── Agent 2: Cross-Web Verifier & Ledger Auditor ─────────────────────────────


@dataclass
class VerificationOutcome:
    verified: bool
    watchlisted: bool
    disqualified: bool
    reason: str
    distinct_hosts: tuple[str, ...]
    verbatim_quote: str = ""
    probe: DeliverableProbeResult | None = None


class PersonVerifierAgent:
    """Enforces Deliverable Liveness + 2-Source Cross-Web Rule + Verbatim Evidence."""

    def __init__(self, probe_fn: Callable[[str], DeliverableProbeResult] = probe_deliverable_health):
        self.probe_fn = probe_fn

    def verify_candidate(self, lead: PersonCandidateLead) -> VerificationOutcome:
        combined_text = "\n".join(lead.evidence_texts.values())
        bad, bad_reason = is_disqualified_lead(lead.work_name, combined_text, lead.work_url)
        if bad:
            return VerificationOutcome(False, False, True, bad_reason, ())

        is_postmortem = bool(re.search(r"复盘|关停|讣告|postmortem|shut(?:ting)?\s+down|sunset", combined_text, re.I))

        probe: DeliverableProbeResult | None = None
        if lead.work_url:
            probe = self.probe_fn(lead.work_url)
            if probe.hijacked_or_parked:
                return VerificationOutcome(False, False, True, "hijacked_or_parked_domain", (), probe=probe)
            if not probe.reachable and not is_postmortem:
                return VerificationOutcome(False, True, False, f"deliverable_unreachable:{probe.error}", (), probe=probe)
            if probe.reachable and probe.snippet:
                lead.evidence_texts[lead.work_url] = probe.snippet
        elif not is_postmortem:
            return VerificationOutcome(False, True, False, "missing_deliverable_url", ())

        valid_urls = [u for u in lead.source_urls if is_https_url(u)]
        distinct_hosts = tuple(dict.fromkeys(_host_of(u) for u in valid_urls if _host_of(u)))
        if len(distinct_hosts) < 2:
            return VerificationOutcome(
                verified=False,
                watchlisted=True,
                disqualified=False,
                reason="single_source_watchlist_cooldown",
                distinct_hosts=distinct_hosts,
                probe=probe,
            )

        # Extract a contiguous verbatim evidence quote (>= 8 non-space chars)
        full_pool = "\n".join(lead.evidence_texts.values())
        # Reject bare asset manifests or ultra-thin link-only stubs without product prose or revenue metrics
        prose_chars = len(re.sub(r"https?://\S+|[^A-Za-z\u4e00-\u9fff]+", "", full_pool))
        if prose_chars < 45 and not float(lead.metrics.get("mrr") or 0):
            return VerificationOutcome(False, True, False, "insufficient_substantive_prose", distinct_hosts, probe=probe)

        sentences = [
            s.strip()
            for s in re.split(r"[\n。！？!?]", full_pool)
            if len(re.sub(r"\s+", "", s)) >= 8 and not re.search(r"\.(?:js|css|woff2?|png|svg)\b", s, re.I)
        ]
        quote = sentences[0][:80] if sentences else ""
        if not verify_verbatim_quote(quote, full_pool):
            return VerificationOutcome(False, True, False, "missing_verbatim_evidence", distinct_hosts, probe=probe)

        return VerificationOutcome(
            verified=True,
            watchlisted=False,
            disqualified=False,
            reason="ok",
            distinct_hosts=distinct_hosts,
            verbatim_quote=quote,
            probe=probe,
        )


# ─── Agent 3: 6D Atomic Tagger & Dynamic Category Deriver ─────────────────────


class PersonTaggerAgent:
    """Assigns controlled 6D atomic tags and deterministically derives top-level category."""

    def tag_candidate(self, lead: PersonCandidateLead, now_iso: str) -> PersonTagBundle:
        blob = "\n".join([lead.role, lead.work_name, *lead.evidence_texts.values()])
        lower = blob.lower()

        # 1. Deliverable medium
        if "github.com/" in (lead.work_url or "") or re.search(r"\bopen[- ]source\b|开源|stars?\b", lower):
            if lead.metrics.get("mrr") or re.search(r"\bmrr\b|\barr\b|订阅|付费|saas", lower):
                deliverable = "software_saas_app"
            else:
                deliverable = "open_source_tool"
        elif re.search(r"podcast|播客|youtuber|youtube\s+channel|视频专栏", lower):
            deliverable = "podcast_video"
        elif re.search(r"paid\s+community|付费社群|社区主理|社群主理|discord\s+community", lower):
            deliverable = "community_network"
        elif re.search(r"newsletter|substack|通讯|专栏|独立博客", lower) and not lead.metrics.get("mrr"):
            deliverable = "newsletter_media"
        elif re.search(r"模板|template|notion\s+pack|figma\s+kit", lower):
            deliverable = "digital_asset"
        elif re.search(r"马拉松|越野跑|ironman|减重|体能", lower) and not lead.work_url:
            deliverable = "body_personal_os"
        else:
            deliverable = "software_saas_app"

        # 2. Organization scale (OPC detection)
        if re.search(r"solo\s+founder|one-person|零雇员|一人独立|一个人做|独立开发", lower):
            org_scale = "opc_solo"
        elif re.search(r"下班|业余|周末|side\s+project|part-time", lower):
            org_scale = "in_job_builder"
        else:
            org_scale = "opc_solo" if deliverable in ("software_saas_app", "newsletter_media") else "micro_team_2_5"

        # 3. Proof level
        mrr = float(lead.metrics.get("mrr") or 0)
        if "trustmrr" in lead.channels or mrr > 0:
            proof_level = "tier1_platform_verified"
        elif len(lead.source_urls) >= 3 or "webworker_podcast" in lead.channels or "they_got_acquired" in lead.channels:
            proof_level = "tier2_cross_interview"
        else:
            proof_level = "tier3_self_ledger"

        # 4. Maturity stage (S0 ~ S3)
        is_postmortem = bool(re.search(r"复盘|关停|讣告|postmortem|sunset", lower))
        if mrr >= 50_000 or re.search(r"acquired|收购|\$1m\s+arr|百万美元", lower):
            stage = "S3_compounding_exit"
        elif mrr >= 3_000 or re.search(r"full-time|全职独立", lower):
            stage = "S2_fulltime_closed_loop"
        elif is_postmortem:
            stage = "S0_zero_to_one_or_postmortem"
        else:
            stage = "S1_first_revenue_loop"

        # 5. Origin contexts (max 2)
        origins: list[str] = []
        if re.search(r"学生|校园|本科|高中|college|high\s+school|dorm", lower):
            origins.append("student_campus")
        if re.search(r"非科班|跨行|自学编程|self-taught|设计师转|文科", lower):
            origins.append("non_cs_self_taught")
        if re.search(r"vibe\s+coding|cursor|claude\s+code|借\s*ai", lower) and len(origins) < 2:
            origins.append("ai_assisted_coder")
        if re.search(r"带娃|奶爸|宝妈|全职妈妈|通勤", lower) and len(origins) < 2:
            origins.append("parenting_high_load")
        if re.search(r"亏损|失败后|退学|裁员|伤病", lower) and len(origins) < 2:
            origins.append("reboot_after_loss")

        # 6. Market & Freshness
        market = "cn" if (CJK_RE.search(lead.name) or "community_v2ex" in lead.channels or "sspai_matrix" in lead.channels) else "overseas"
        freshness = "honest_postmortem" if is_postmortem else ("active_growing" if mrr > 0 else "steady_running")

        bundle = PersonTagBundle(
            deliverable=deliverable if deliverable in DELIVERABLE_TYPES else "software_saas_app",
            org_scale=org_scale if org_scale in ORG_SCALES else "opc_solo",
            proof_level=proof_level if proof_level in PROOF_LEVELS else "tier3_self_ledger",
            stage=stage if stage in STAGES else "S1_first_revenue_loop",
            origins=tuple(o for o in origins[:2] if o in ORIGIN_CONTEXTS),
            market=market if market in MARKETS else "overseas",
            freshness=freshness if freshness in FRESHNESS_STATES else "steady_running",
            updated_at=now_iso[:10],
        )
        ok, detail = validate_tag_bundle(bundle.to_dict())
        if not ok:
            raise ValueError(f"Generated invalid tag bundle: {detail}")
        return bundle


# ─── Agent 4: Dossier Compiler & Incremental Ledger Delta Writer ──────────────


class PersonDossierWriterAgent:
    """Compiles validated `PersonDossier` dicts and applies incremental weekly ledger deltas."""

    def __init__(self, *, use_llm: bool = False):
        self.use_llm = use_llm

    def _enrich_editorial_with_llm(
        self,
        base_dossier: dict[str, Any],
        lead: PersonCandidateLead,
        tags: PersonTagBundle,
        evidence_pool: str,
    ) -> dict[str, Any]:
        model, base_url, api_key = resolve_tier_endpoint("reasoning")
        if not api_key:
            return base_dossier
        prompt = (
            "你是 AmazingIndex 人物档案编纂员。请仅基于以下跨网核验原文证据，为该独立构建者/创作者提炼客观克制的中文档案字段。\n"
            "严禁编造原文未出现的收入、用户数或履历；必须从原文中逐字摘录一句 >=8 字的原话作为 verbatim_quote。\n"
            f"人物：{lead.name}\n作品：{lead.work_name} ({lead.work_url})\n"
            f"分类：{tags.category} | 交付物：{tags.deliverable} | 证据等级：{tags.proof_level}\n"
            f"核验指标：{json.dumps(lead.metrics, ensure_ascii=False)}\n"
            f"原文证据池：\n{evidence_pool[:3500]}\n\n"
            "请严格输出 JSON 对象，包含字段：\n"
            '{"verbatim_quote": "原文连续原话", "headline": "一句话定位(>15字)", '
            '"cardSummary": "卡片摘要(>18字)", "verdict_summary": "闭环判断总结(>35字)", '
            '"steps": [{"phase": "01 ...", "title": "...", "body": "..."}, {"phase": "02 ...", "title": "...", "body": "..."}, {"phase": "03 ...", "title": "...", "body": "..."}], '
            '"pitfalls": [{"title": "...", "body": "..."}, {"title": "...", "body": "..."}], '
            '"tryThis": "读者今天可照做的第一步动作"}'
        )
        payload = call_llm_raw(prompt, model=model, base_url=base_url, api_key=api_key, timeout=60)
        if not isinstance(payload, dict):
            return base_dossier
        serialized = json.dumps(payload, ensure_ascii=False)
        if META_LEAK_COPY_RE.search(serialized):
            return base_dossier
        llm_quote = str(payload.get("verbatim_quote") or "").strip()
        if not verify_verbatim_quote(llm_quote, evidence_pool):
            return base_dossier

        candidate = json.loads(json.dumps(base_dossier))
        for field_key in ("headline", "cardSummary", "tryThis"):
            val = payload.get(field_key)
            if isinstance(val, str) and len(val.strip()) > 12:
                candidate[field_key] = val.strip()
        verdict_summary = payload.get("verdict_summary")
        if isinstance(verdict_summary, str) and len(verdict_summary.strip()) > 32:
            candidate["verdict"] = {"summary": verdict_summary.strip()}
        steps = payload.get("steps")
        if (
            isinstance(steps, list)
            and len(steps) >= 3
            and all(
                isinstance(s, dict)
                and all(isinstance(s.get(k), str) and s[k].strip() for k in ("phase", "title", "body"))
                for s in steps[:4]
            )
        ):
            candidate["steps"] = steps[:4]
        pitfalls = payload.get("pitfalls")
        if (
            isinstance(pitfalls, list)
            and len(pitfalls) >= 2
            and all(
                isinstance(p, dict) and all(isinstance(p.get(k), str) and p[k].strip() for k in ("title", "body"))
                for p in pitfalls[:3]
            )
        ):
            candidate["pitfalls"] = pitfalls[:3]

        ok, _ = validate_person_dossier(candidate, tags.to_dict())
        return candidate if ok else base_dossier

    def build_dossier(self, lead: PersonCandidateLead, tags: PersonTagBundle, quote: str, now_date: str) -> dict[str, Any]:
        mrr = lead.metrics.get("mrr")
        mrr_str = f"${float(mrr):,.0f} MRR" if isinstance(mrr, (int, float)) and mrr > 0 else "公开作品已上线"
        added_30d = lead.metrics.get("mrr_added_30d")
        growth_str = f"+${float(added_30d):,.0f} / 30d" if isinstance(added_30d, (int, float)) and added_30d > 0 else "持续迭代中"
        proof_label = (
            "Stripe 平台验证"
            if tags.proof_level == "tier1_platform_verified"
            else ("跨网多源访谈核验" if tags.proof_level == "tier2_cross_interview" else "本人公开复盘账本")
        )

        origin_labels = {
            "student_campus": "校园起步",
            "non_cs_self_taught": "非科班自学",
            "ai_assisted_coder": "AI 辅助构建",
            "parenting_high_load": "高压家庭时间管理",
            "reboot_after_loss": "受挫后重启",
            "low_cost_geo": "低成本地域",
        }
        ui_tags = ["一人公司 OPC" if tags.org_scale == "opc_solo" else "微型团队", proof_label]
        ui_tags.extend(origin_labels[o] for o in tags.origins if o in origin_labels)

        profiles: list[dict[str, str]] = []
        if lead.work_url and is_https_url(lead.work_url):
            profiles.append({"label": lead.work_name or "作品主页", "url": lead.work_url})
        if lead.x_handle:
            profiles.append({"label": f"X @{lead.x_handle}", "url": f"https://x.com/{lead.x_handle}"})
        if lead.github_handle:
            profiles.append({"label": f"GitHub @{lead.github_handle}", "url": f"https://github.com/{lead.github_handle}"})

        sources = [
            {
                "title": lead.source_titles.get(u) or f"{lead.name} 公开核验信源 ({_host_of(u)})",
                "url": u,
                "platform": _host_of(u),
                "date": now_date[:7],
            }
            for u in lead.source_urls
            if is_https_url(u)
        ][:4]

        headline = (
            f"把 {lead.work_name} 做到 {mrr_str}（{proof_label}），靠聚焦真实痛点跑通独立价值闭环"
            if mrr
            else f"围绕真实痛点独立构建 {lead.work_name}，经跨网双源核验持续在线迭代"
        )

        dossier: dict[str, Any] = {
            "slug": lead.slug,
            "name": lead.name,
            "role": lead.role or f"{lead.work_name} 独立构建者",
            "category": tags.category,
            "stage": STAGE_TO_DOSSIER_LABEL[tags.stage],
            "originTags": ui_tags[:4],
            "headline": headline,
            "cardWorks": f"{lead.work_name}（{mrr_str}）" if mrr else lead.work_name,
            "cardSummary": f"核心交付物为 {lead.work_name}（{proof_label}）。原文记录：{quote[:68]}",
            "cardFacts": [
                ["代表作品", (lead.work_name or lead.name)[:18]],
                ["验证指标", mrr_str],
                ["近期状态", growth_str],
            ],
            "profiles": profiles,
            "works": [
                {
                    "name": lead.work_name or lead.name,
                    "tagline": quote[:90] or headline,
                    "status": "已关停" if tags.freshness == "honest_postmortem" else "主力在跑",
                    "metric": mrr_str,
                    "url": lead.work_url if is_https_url(lead.work_url) else sources[0]["url"],
                }
            ],
            "ledger": {
                "title": "公开经营与成果核验账本",
                "asOf": now_date[:7].replace("-", "."),
                "items": [
                    {"label": "核心指标", "value": mrr_str, "detail": proof_label, "tone": "accent"},
                    {"label": "近期变化", "value": growth_str, "detail": f"截至 {now_date} 周检采样"},
                    {"label": "经营形态", "value": "一人独立经营 (OPC)" if tags.org_scale == "opc_solo" else "微型团队协作"},
                ],
                "caveat": f"数据自动交叉核验自 {', '.join(dict.fromkeys(s['platform'] for s in sources))}（{now_date}）；区分平台验证营收与毛流水，不含未披露的税费与基础设施成本。",
            },
            "verdict": {
                "summary": f"{lead.name} 通过 {lead.work_name} 验证了具体细分需求下的独立交付闭环（证据等级：{proof_label}）。摘录核验依据：“{quote}”。",
            },
            "steps": [
                {"phase": "01 痛点切入", "title": f"锁定具体细分场景启动 {lead.work_name}", "body": f"从一线真实需求切入构建最小可用版本，早期公开线索记录：{quote}"},
                {"phase": "02 交付验证", "title": "上线可独立访问的产品或内容载体", "body": f"以 {lead.work_url or sources[0]['url']} 为核心载体持续收集真实用户反馈与付费信号。"},
                {"phase": "03 持续复利", "title": f"跑通 {mrr_str} 阶段性闭环", "body": f"在控制固定成本的前提下保持迭代，当前最新核验状态为：{growth_str}。"},
            ],
            "pitfalls": [
                {"title": "区分毛收入与真实可支配净利", "body": "公开榜单披露的 MRR 或流水通常未扣除支付通道费、云算力账单与获客支出，抄作业时需先算边际成本。"},
                {"title": "避免盲目复刻表层功能而忽略冷启动分发", "body": "同类工具的技术门槛正在快速下降，真正的壁垒在于持续触达首批精准用户的分发渠道与信任积累。"},
            ],
            "toolkit": [
                {"label": "核心载体", "value": lead.work_name or "独立产品"},
                {"label": "证据等级", "value": proof_label},
                {"label": "经营规模", "value": "一人公司 (OPC)" if tags.org_scale == "opc_solo" else "微型团队"},
            ],
            "tryThis": f"打开 {lead.work_name} 的公开页面与早期发布帖，拆解它用哪一句话说清核心价值、以及第一个付费档位如何定价。",
            "sources": sources,
            "verifiedAt": now_date,
        }
        ok, detail = validate_person_dossier(dossier, tags.to_dict())
        if not ok:
            raise ValueError(f"Compiled dossier failed contract check: {detail}")
        if self.use_llm:
            evidence_pool = "\n".join(lead.evidence_texts.values())
            dossier = self._enrich_editorial_with_llm(dossier, lead, tags, evidence_pool)
        return dossier

    @staticmethod
    def apply_ledger_delta(existing_dossier: dict[str, Any], lead: PersonCandidateLead, now_date: str) -> dict[str, Any] | None:
        """Applies an incremental metric update when an active person reaches a new verified milestone."""
        mrr = lead.metrics.get("mrr")
        if not isinstance(mrr, (int, float)) or mrr <= 0:
            return None
        updated = json.loads(json.dumps(existing_dossier))
        new_mrr_str = f"${float(mrr):,.0f} MRR"
        updated["ledger"]["asOf"] = now_date[:7].replace("-", ".")
        updated["ledger"]["items"][0] = {
            "label": "最新核验 MRR",
            "value": new_mrr_str,
            "detail": f"周度自动刷新（{now_date}）",
            "tone": "accent",
        }
        updated["verifiedAt"] = now_date
        for src_url in lead.source_urls:
            if is_https_url(src_url) and all(s.get("url") != src_url for s in updated.get("sources", [])):
                updated["sources"].append(
                    {
                        "title": lead.source_titles.get(src_url) or f"{now_date} 周度核验快照",
                        "url": src_url,
                        "platform": _host_of(src_url),
                        "date": now_date[:7],
                    }
                )
        return updated


# ─── Agent 5: 100-Seat Weekly Metabolic Lifecycle Curator ("去旧迎新") ────────


def compute_person_score(tags: PersonTagBundle, *, distinct_source_count: int = 2, days_since_verified: int = 0) -> float:
    """Computes composite 0-100 score with gentle freshness decay for 100-seat ranking."""
    proof_map = {
        "tier1_platform_verified": 100.0,
        "tier2_cross_interview": 86.0,
        "tier3_self_ledger": 72.0,
    }
    stage_map = {
        "S3_compounding_exit": 98.0,
        "S2_fulltime_closed_loop": 88.0,
        "S1_first_revenue_loop": 78.0,
        "S0_zero_to_one_or_postmortem": 74.0,
    }
    fresh_map = {
        "active_growing": 100.0,
        "pivoted_new": 92.0,
        "steady_running": 82.0,
        "honest_postmortem": 85.0,  # Postmortem immunity keeps strong score
        "stale_inactive": 15.0,
        "disqualified": 0.0,
    }
    proof_score = proof_map.get(tags.proof_level, 70.0)
    reusability_score = min(100.0, 74.0 + min(3, distinct_source_count) * 8.0)
    traction_score = stage_map.get(tags.stage, 75.0)
    freshness_score = fresh_map.get(tags.freshness, 75.0)

    raw = 0.35 * proof_score + 0.30 * reusability_score + 0.20 * traction_score + 0.15 * freshness_score
    # Gentle decay only after 180 days without refresh (never penalizes honest_postmortem)
    if tags.freshness != "honest_postmortem" and days_since_verified > 180:
        decay = max(0.75, 1.0 - (days_since_verified - 180) / 720.0)
        raw *= decay
    return round(raw, 2)


class WeeklyLifecycleCurator:
    """Manages weekly promotions, stale/disqualified evictions, and 100-seat cap rotation."""

    def __init__(
        self,
        *,
        featured_limit: int = FEATURED_LIMIT,
        max_weekly_promotions: int = MAX_WEEKLY_PROMOTIONS,
        min_promotion_score: float = MIN_PROMOTION_SCORE,
    ):
        self.featured_limit = featured_limit
        self.max_weekly_promotions = max_weekly_promotions
        self.min_promotion_score = min_promotion_score

    def curate(
        self,
        *,
        previous_catalog: dict[str, Any],
        verified_newcomers: list[tuple[float, PersonCandidateLead, PersonTagBundle, dict[str, Any]]],
        delta_dossiers: dict[str, dict[str, Any]],
        heartbeat_failures: set[str],
        hijacked_slugs: set[str],
        watchlisted_leads: list[dict[str, Any]],
        baseline_dossier_slugs: set[str],
        now_dt: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        now_iso = now_dt.isoformat()
        now_date = now_dt.strftime("%Y-%m-%d")

        tags_by_slug: dict[str, dict[str, Any]] = json.loads(json.dumps(previous_catalog.get("tagsBySlug") or {}))
        existing_dynamic_dossiers: dict[str, dict[str, Any]] = {
            d["slug"]: json.loads(json.dumps(d))
            for d in (previous_catalog.get("dossiers") or [])
            if isinstance(d, dict) and isinstance(d.get("slug"), str)
        }
        evicted_slugs: set[str] = set(previous_catalog.get("evictedSlugs") or [])

        promoted_slugs: list[str] = []
        updated_slugs: list[str] = []
        newly_evicted: list[dict[str, str]] = []

        # 0. Self-healing hygiene pass: purge any non-human org/repo or meta-leak dynamic dossiers from prior snapshots
        for dslug, ddoc in list(existing_dynamic_dossiers.items()):
            if dslug in baseline_dossier_slugs:
                continue
            cworks = str(ddoc.get("cardWorks") or "").strip()
            headline_blob = f"{ddoc.get('headline', '')} {ddoc.get('cardSummary', '')}"
            if (
                is_non_human_entity(str(ddoc.get("name") or ""), dslug, cworks)
                or cworks.lower() in ("show hn", "ask hn", "launch hn")
                or META_LEAK_COPY_RE.search(headline_blob)
            ):
                existing_dynamic_dossiers.pop(dslug, None)
                tags_by_slug.pop(dslug, None)
                evicted_slugs.discard(dslug)

        # 1. Apply delta updates to existing dossiers
        for slug, updated_doc in delta_dossiers.items():
            existing_dynamic_dossiers[slug] = updated_doc
            if slug in tags_by_slug:
                tags_by_slug[slug]["freshness"] = "active_growing"
                tags_by_slug[slug]["updatedAt"] = now_date
            updated_slugs.append(slug)

        # 2. Evict hijacked/disqualified or stale_inactive (protecting honest_postmortem!)
        for slug, raw_tag in list(tags_by_slug.items()):
            freshness = raw_tag.get("freshness", "steady_running")
            if slug in hijacked_slugs:
                raw_tag["freshness"] = "disqualified"
                raw_tag["updatedAt"] = now_date
                if slug not in evicted_slugs:
                    evicted_slugs.add(slug)
                    newly_evicted.append({"slug": slug, "reason": "disqualified_domain_or_spam"})
            elif slug in heartbeat_failures and freshness != "honest_postmortem":
                raw_tag["freshness"] = "stale_inactive"
                raw_tag["updatedAt"] = now_date
                if slug not in evicted_slugs:
                    evicted_slugs.add(slug)
                    newly_evicted.append({"slug": slug, "reason": "deliverable_unreachable_stale"})
            elif freshness in ("disqualified", "stale_inactive") and slug not in evicted_slugs:
                evicted_slugs.add(slug)
                newly_evicted.append({"slug": slug, "reason": freshness})

        # 3. Promote top verified newcomers (up to max_weekly_promotions, score >= min_promotion_score)
        ranked_new = sorted(verified_newcomers, key=lambda item: item[0], reverse=True)
        for score, lead, bundle, dossier in ranked_new:
            if len(promoted_slugs) >= self.max_weekly_promotions:
                break
            if score < self.min_promotion_score:
                continue
            if lead.slug in tags_by_slug and lead.slug not in evicted_slugs:
                continue
            existing_dynamic_dossiers[lead.slug] = dossier
            tags_by_slug[lead.slug] = bundle.to_dict()
            evicted_slugs.discard(lead.slug)
            promoted_slugs.append(lead.slug)

        # 4. Enforce 100-seat homepage cap (`FEATURED_LIMIT = 100`):
        #    Thin non-dossier cards with lowest score yield seats first; deep dossiers & postmortems stay protected.
        active_slugs = [s for s in tags_by_slug if s not in evicted_slugs]
        if len(active_slugs) > self.featured_limit:
            overflow = len(active_slugs) - self.featured_limit
            all_dossier_slugs = baseline_dossier_slugs | set(existing_dynamic_dossiers)

            def _eviction_priority(slug: str) -> tuple[int, float]:
                t = tags_by_slug[slug]
                is_deep_or_postmortem = int(slug in all_dossier_slugs or t.get("freshness") == "honest_postmortem")
                bundle = PersonTagBundle(
                    deliverable=t["deliverable"],
                    org_scale=t["org_scale"],
                    proof_level=t["proof_level"],
                    stage=t["stage"],
                    origins=tuple(t.get("origins") or ()),
                    market=t["market"],
                    freshness=t["freshness"],
                )
                return (is_deep_or_postmortem, compute_person_score(bundle))

            eviction_order = sorted(active_slugs, key=_eviction_priority)
            for victim in eviction_order[:overflow]:
                evicted_slugs.add(victim)
                newly_evicted.append({"slug": victim, "reason": "seat_limit_100_rotation"})

        # 5. Merge & prune Watchlist (keep up to 21 days, max 60 leads, no internal scores leaked to public root)
        prior_watch = [
            w
            for w in (previous_catalog.get("watchlist") or [])
            if isinstance(w, dict)
            and isinstance(w.get("slug"), str)
            and w["slug"] not in tags_by_slug
            and not is_non_human_entity(str(w.get("name") or ""), w["slug"])
            and not str(w.get("sourceUrl") or "").startswith("https://github.com/")
        ]
        watch_by_slug: dict[str, dict[str, Any]] = {w["slug"]: w for w in prior_watch}
        for w in watchlisted_leads:
            if w["slug"] not in tags_by_slug and not is_non_human_entity(str(w.get("name") or ""), w["slug"]):
                watch_by_slug[w["slug"]] = w

        cutoff = (now_dt - timedelta(days=WATCHLIST_TTL_DAYS)).strftime("%Y-%m-%d")
        clean_watchlist = []
        for w in watch_by_slug.values():
            if str(w.get("firstSeen", now_date)) < cutoff:
                continue
            s_url = clean_public_https_url(w.get("sourceUrl") or "")
            w_url = clean_public_https_url(w.get("workUrl") or "") or s_url
            if s_url and w_url:
                clean_watchlist.append(
                    {
                        "slug": w["slug"],
                        "name": w["name"],
                        "workUrl": w_url,
                        "sourceUrl": s_url,
                        "firstSeen": w.get("firstSeen", now_date),
                        "reason": w["reason"],
                    }
                )
        clean_watchlist = clean_watchlist[:60]

        catalog = {
            "version": 1,
            "checkedAt": now_iso,
            "featuredLimit": self.featured_limit,
            "dossiers": list(existing_dynamic_dossiers.values()),
            "tagsBySlug": dict(sorted(tags_by_slug.items())),
            "evictedSlugs": sorted(evicted_slugs),
            "watchlist": clean_watchlist,
        }
        decisions = {
            "checkedAt": now_iso,
            "promoted": promoted_slugs,
            "updated": updated_slugs,
            "evicted": newly_evicted,
            "activeCount": len([s for s in tags_by_slug if s not in evicted_slugs]),
            "watchlistCount": len(clean_watchlist),
        }
        return catalog, decisions


def run_weekly_people_pipeline(
    *,
    observations: list[dict[str, Any]],
    previous_catalog: dict[str, Any],
    now_dt: datetime | None = None,
    baseline_dossier_slugs: set[str] | None = None,
    probe_fn: Callable[[str], DeliverableProbeResult] = probe_deliverable_health,
    heartbeat_urls: dict[str, str] | None = None,
    use_llm: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Executes all 5 weekly People agents deterministically from raw signals to catalog snapshot."""
    now = now_dt or datetime.now(CN)
    now_iso = now.isoformat()
    now_date = now.strftime("%Y-%m-%d")
    base_dossiers = baseline_dossier_slugs or set()

    scout = PersonScoutAgent()
    verifier = PersonVerifierAgent(probe_fn=probe_fn)
    tagger = PersonTaggerAgent()
    writer = PersonDossierWriterAgent(use_llm=use_llm)
    curator = WeeklyLifecycleCurator()

    # Merge prior watchlist signals back into current week's observations if a 2nd source arrives
    prior_watch_by_slug = {
        w["slug"]: w for w in (previous_catalog.get("watchlist") or []) if isinstance(w, dict) and "slug" in w
    }

    leads = scout.extract_and_merge(observations, now_iso)
    existing_tags = previous_catalog.get("tagsBySlug") or {}
    existing_dossiers = {
        d["slug"]: d for d in (previous_catalog.get("dossiers") or []) if isinstance(d, dict) and "slug" in d
    }

    verified_newcomers: list[tuple[float, PersonCandidateLead, PersonTagBundle, dict[str, Any]]] = []
    delta_dossiers: dict[str, dict[str, Any]] = {}
    watchlisted_leads: list[dict[str, Any]] = []

    for lead in leads:
        # Attach prior watchlist URL if same slug was seen previously on a different host
        if lead.slug in prior_watch_by_slug:
            prior_url = prior_watch_by_slug[lead.slug].get("sourceUrl", "")
            if is_https_url(prior_url) and prior_url not in lead.source_urls:
                lead.source_urls.append(prior_url)

        if lead.slug in existing_dossiers:
            delta = writer.apply_ledger_delta(existing_dossiers[lead.slug], lead, now_date)
            if delta is not None:
                delta_dossiers[lead.slug] = delta
            continue

        if lead.slug in existing_tags and lead.slug not in (previous_catalog.get("evictedSlugs") or []):
            continue

        outcome = verifier.verify_candidate(lead)
        if outcome.disqualified:
            continue
        if not outcome.verified:
            if outcome.watchlisted and lead.source_urls:
                watchlisted_leads.append(
                    {
                        "slug": lead.slug,
                        "name": lead.name,
                        "workUrl": lead.work_url if is_https_url(lead.work_url) else lead.source_urls[0],
                        "sourceUrl": lead.source_urls[0],
                        "firstSeen": prior_watch_by_slug.get(lead.slug, {}).get("firstSeen", now_date),
                        "reason": outcome.reason,
                    }
                )
            continue

        tags = tagger.tag_candidate(lead, now_iso)
        score = compute_person_score(tags, distinct_source_count=len(outcome.distinct_hosts))
        dossier = writer.build_dossier(lead, tags, outcome.verbatim_quote, now_date)
        verified_newcomers.append((score, lead, tags, dossier))

    # Track C: Run heartbeat probes on active roster deliverables when configured
    heartbeat_failures: set[str] = set()
    hijacked_slugs: set[str] = set()
    for slug, url in (heartbeat_urls or {}).items():
        res = probe_fn(url)
        if res.hijacked_or_parked:
            hijacked_slugs.add(slug)
        elif not res.reachable:
            heartbeat_failures.add(slug)

    return curator.curate(
        previous_catalog=previous_catalog,
        verified_newcomers=verified_newcomers,
        delta_dossiers=delta_dossiers,
        heartbeat_failures=heartbeat_failures,
        hijacked_slugs=hijacked_slugs,
        watchlisted_leads=watchlisted_leads,
        baseline_dossier_slugs=base_dossiers,
        now_dt=now,
    )
