"""Deterministic rules, license compliance grading, playbook routing math, and contract guards
for Proposition 01: GitHub Repo SaaS Commercialization Opportunities.

Kept free of network and database side effects so every rule is 100% unit-testable
and covered by Golden Evals (`pipeline/eval_harness.py`).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
import re
from urllib.parse import urlsplit

TOPIC_ID_SAAS = "saas_opportunity"
TOPIC_TITLE_SAAS = "命题一 · GitHub 开源项目 SaaS 化机会"
TOPIC_SUBTITLE_SAAS = "从每日热门开源仓库中筛选具备托管省心税、国内本土化套利、AI 降维重构与 Agent 基建潜力的商业标的"

PLAYBOOK_LABELS: dict[str, str] = {
    "CHINA_ARBITRAGE": "出海反哺 · 国内版 SaaS",
    "AI_REBUILD": "AI 化重构 · 降维自动驾驶",
    "AGENT_INFRA": "Agent 基建 · 云端 MCP/API",
    "CLASSIC_CLOUD": "经典平替 · 一键托管云",
}

VALID_PLAYBOOKS = frozenset(PLAYBOOK_LABELS.keys())
VALID_LICENSE_TIERS = frozenset({"GREEN", "YELLOW_STRICT", "RED_RESTRICTED"})
VALID_GRADES = frozenset({"S", "A", "B", "C"})

_GREEN_LICENSES = frozenset({
    "MIT",
    "MIT-0",
    "APACHE-2.0",
    "BSD-2-CLAUSE",
    "BSD-3-CLAUSE",
    "0BSD",
    "ISC",
    "UNLICENSE",
    "CC0-1.0",
    "ZLIB",
    "POSTGRESQL",
    "BLUEOAK-1.0.0",
})

_YELLOW_LICENSES = frozenset({
    "AGPL-3.0",
    "AGPL-3.0-ONLY",
    "AGPL-3.0-OR-LATER",
    "GPL-2.0",
    "GPL-2.0-ONLY",
    "GPL-2.0-OR-LATER",
    "GPL-3.0",
    "GPL-3.0-ONLY",
    "GPL-3.0-OR-LATER",
    "LGPL-2.1",
    "LGPL-2.1-ONLY",
    "LGPL-2.1-OR-LATER",
    "LGPL-3.0",
    "LGPL-3.0-ONLY",
    "LGPL-3.0-OR-LATER",
    "MPL-2.0",
    "EPL-2.0",
    "EUPL-1.2",
})

_RED_LICENSE_PREFIXES = (
    "SSPL",
    "BSL",
    "BUSL",
    "ELASTIC",
    "ELV2",
    "POLYFORM",
    "COMMONS",
)

_README_COMMERCIAL_RESTRICTION_RE = re.compile(
    r"(commons\s+clause|sustainable\s+use\s+license|fair[- ]code|business\s+source\s+license|"
    r"server\s+side\s+public\s+license|elastic\s+license|non[- ]commercial\s+use\s+only)",
    re.IGNORECASE,
)

_NON_REPO_SUBPATHS = frozenset({
    "issues",
    "pulls",
    "pull",
    "releases",
    "discussions",
    "actions",
    "wiki",
    "security",
    "pulse",
    "graphs",
    "blob",
    "tree",
    "commit",
    "commits",
    "compare",
    "tags",
    "pkgs",
    "sponsors",
    "orgs",
    "users",
    "topics",
    "trending",
    "search",
    "marketplace",
    "settings",
    "notifications",
    "login",
    "signup",
    "about",
    "pricing",
    "features",
})

_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

_CURATED_OR_TUTORIAL_NAME_RE = re.compile(
    r"(^awesome[-_]|[-_]awesome$|^awesome$|dotfiles|leetcode|interview[-_]?prep|"
    r"coding[-_]?interview|cheatsheet|cheat[-_]?sheet|roadmap|papers[-_]?with[-_]?code|"
    r"paper[-_]?list|100[-_]?days[-_]?of|free[-_]?programming[-_]?books|"
    r"public[-_]?apis|system[-_]?design[-_]?primer)",
    re.IGNORECASE,
)

_CURATED_OR_TUTORIAL_TOPIC_SET = frozenset({
    "awesome",
    "awesome-list",
    "lists",
    "tutorial",
    "tutorials",
    "course",
    "courses",
    "leetcode",
    "interview",
    "interview-questions",
    "interview-preparation",
    "roadmap",
    "cheatsheet",
    "dotfiles",
    "books",
    "ebooks",
    "paper-list",
})

_CURATED_DESC_RE = re.compile(
    r"(a\s+curated\s+list\s+of|精选.+列表|面试题合集|学习路线图|教程合集|论文合集|电子书合集)",
    re.IGNORECASE,
)

_CODE_EXTENSIONS = frozenset({
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java",
    ".kt", ".swift", ".rb", ".php", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".vue", ".svelte", ".astro", ".scala", ".ex", ".exs", ".clj", ".lua", ".zig",
    ".dart", ".sql", ".proto", ".graphql",
})


def parse_github_repo(url_or_full_name: str) -> tuple[str, str] | None:
    """Extract canonical (owner, repo) from a direct GitHub repository URL or 'owner/repo' string.

    Rejects issue/PR/blob/release subpages and reserved GitHub top-level paths.
    """
    raw = (url_or_full_name or "").strip()
    if not raw:
        return None

    if "://" not in raw and "/" in raw and not raw.startswith("/"):
        parts = [p for p in raw.split("/") if p]
        if len(parts) == 2:
            owner, repo = parts[0], re.sub(r"\.git$", "", parts[1], flags=re.IGNORECASE)
            if (
                owner.lower() not in _NON_REPO_SUBPATHS
                and _REPO_SEGMENT_RE.match(owner)
                and _REPO_SEGMENT_RE.match(repo)
            ):
                return owner, repo
        return None

    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None

    host = (parsed.hostname or "").lower()
    if host not in ("github.com", "www.github.com"):
        return None

    segments = [seg for seg in (parsed.path or "").split("/") if seg]
    if len(segments) != 2:
        return None

    owner, repo = segments[0], re.sub(r"\.git$", "", segments[1], flags=re.IGNORECASE)
    if (
        not owner
        or not repo
        or owner.lower() in _NON_REPO_SUBPATHS
        or repo.lower() in _NON_REPO_SUBPATHS
        or not _REPO_SEGMENT_RE.match(owner)
        or not _REPO_SEGMENT_RE.match(repo)
    ):
        return None
    return owner, repo


def count_code_files(paths: list[str]) -> int:
    """Count source code files from a repository path list."""
    count = 0
    for rel in paths or []:
        lower = (rel or "").lower().strip()
        if not lower:
            continue
        dot = lower.rfind(".")
        if dot != -1 and lower[dot:] in _CODE_EXTENSIONS:
            count += 1
    return count


def classify_license_tier(spdx_id: str | None, readme_text: str = "") -> str:
    """Classify open-source license into GREEN, YELLOW_STRICT, or RED_RESTRICTED for SaaS hosting."""
    if readme_text and _README_COMMERCIAL_RESTRICTION_RE.search(readme_text[:12000]):
        return "RED_RESTRICTED"

    normalized = (spdx_id or "").strip().upper()
    if not normalized or normalized in ("NOASSERTION", "NONE", "OTHER", "CUSTOM"):
        return "RED_RESTRICTED"

    if any(normalized.startswith(prefix) for prefix in _RED_LICENSE_PREFIXES):
        return "RED_RESTRICTED"

    if normalized in _GREEN_LICENSES:
        return "GREEN"

    if normalized in _YELLOW_LICENSES or "GPL" in normalized or "MPL" in normalized:
        return "YELLOW_STRICT"

    return "RED_RESTRICTED"


def _parse_iso_date(value: str | date | datetime | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            return date.fromisoformat(text)
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def should_skip_dedup(
    existing_eval: dict | None,
    *,
    current_stars: int,
    current_homepage: str,
    reference_date: str | date,
    window_days: int = 60,
) -> tuple[bool, str]:
    """Stage 0: Determine whether a repo was already evaluated recently without major anomaly signals."""
    if not existing_eval:
        return False, "new_repo"

    ref_day = _parse_iso_date(reference_date) or datetime.now(timezone.utc).date()
    eval_day = _parse_iso_date(existing_eval.get("snapshot_date") or existing_eval.get("evaluated_at"))
    if eval_day is None:
        return False, "missing_eval_date"

    age_days = (ref_day - eval_day).days
    if age_days >= window_days:
        return False, "ttl_expired"

    prev_stars = int(existing_eval.get("stars_at_eval") or 0)
    curr_stars = max(0, int(current_stars or 0))
    if prev_stars > 0 and curr_stars >= prev_stars * 2 and (curr_stars - prev_stars) >= 2000:
        return False, "star_surge_recheck"
    if prev_stars == 0 and curr_stars >= 3000:
        return False, "star_surge_recheck"

    prev_home = (existing_eval.get("homepage_at_eval") or "").strip().rstrip("/").lower()
    curr_home = (current_homepage or "").strip().rstrip("/").lower()
    if not prev_home and curr_home and not curr_home.startswith("https://github.com"):
        return False, "new_homepage_recheck"

    return True, "recent_evaluated_skip"


def evaluate_stage1_hard_rules(
    snapshot: dict,
    *,
    reference_date: str | date,
    max_inactive_days: int = 180,
) -> tuple[bool, str, str]:
    """Stage 1: Zero-token deterministic hard filter + license compliance tagging.

    Returns (passed, reject_reason, license_tier).
    """
    readme_text = str(snapshot.get("readme_excerpt") or "")
    license_tier = classify_license_tier(snapshot.get("license_spdx"), readme_text)

    if snapshot.get("is_archived"):
        return False, "archived_repo", license_tier
    if snapshot.get("is_fork"):
        return False, "forked_repo", license_tier

    full_name = str(snapshot.get("repo_full_name") or "").strip()
    if not parse_github_repo(full_name):
        return False, "invalid_repo_name", license_tier

    repo_short_name = full_name.split("/", 1)[-1]
    description = str(snapshot.get("description") or "")
    topics = [str(t).strip().lower() for t in (snapshot.get("topics") or []) if str(t).strip()]

    if _CURATED_OR_TUTORIAL_NAME_RE.search(repo_short_name):
        return False, "non_product_curated_or_tutorial", license_tier
    if any(t in _CURATED_OR_TUTORIAL_TOPIC_SET for t in topics):
        return False, "non_product_curated_or_tutorial", license_tier
    if _CURATED_DESC_RE.search(description):
        return False, "non_product_curated_or_tutorial", license_tier

    ref_day = _parse_iso_date(reference_date)
    pushed_day = _parse_iso_date(snapshot.get("pushed_at"))
    if ref_day and pushed_day and (ref_day - pushed_day).days > max_inactive_days:
        return False, "stale_inactive_repo", license_tier

    size_kb = int(snapshot.get("repo_size_kb") or 0)
    tree_checked = bool(snapshot.get("tree_checked"))
    code_files = int(snapshot.get("code_file_count") or 0)

    if tree_checked and code_files < 4:
        return False, "empty_shell_or_doc_only", license_tier
    if size_kb > 0 and size_kb < 25:
        return False, "empty_shell_or_doc_only", license_tier

    return True, "ok", license_tier


def _clamp_1_to_5(val: object, default: int = 1) -> int:
    try:
        n = int(round(float(val)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(1, min(5, n))


def _extract_dim_score(container: dict, key: str, default: int = 1) -> int:
    entry = container.get(key)
    if isinstance(entry, dict):
        return _clamp_1_to_5(entry.get("score"), default)
    return _clamp_1_to_5(entry, default)


def compute_playbook_scores(raw_eval: dict, *, license_tier: str) -> dict:
    """Stage 4 deterministic scoring engine: computes 4 playbook scores, applies base-gate
    and license vetoes, and assigns S/A/B/C grade without letting the LLM do arithmetic.
    """
    if license_tier not in VALID_LICENSE_TIERS:
        license_tier = "RED_RESTRICTED"

    base_gates = raw_eval.get("base_gates") or {}
    dims = raw_eval.get("dimension_scores") or {}
    facts = raw_eval.get("external_facts_verified") or {}

    eng_maturity = _extract_dim_score(base_gates, "engineering_maturity", default=2)
    cn_compliance = _extract_dim_score(base_gates, "china_compliance_and_delivery", default=2)

    d1_cn_arb = _extract_dim_score(dims, "china_arbitrage", default=1) * 20.0
    d2a_copilot = _extract_dim_score(dims, "ai_operation_human_copilot", default=1) * 20.0
    d2b_agent = _extract_dim_score(dims, "ai_operation_agent_infra", default=1) * 20.0
    d3_ops = _extract_dim_score(dims, "ops_friction", default=1) * 20.0
    d4_wtp = _extract_dim_score(dims, "buyer_wtp", default=1) * 20.0
    d5_moat = _extract_dim_score(dims, "cloud_moat", default=1) * 20.0
    d6_econ = _extract_dim_score(dims, "unit_economics", default=1) * 20.0
    e_mat_100 = eng_maturity * 20.0

    has_official_saas = bool(facts.get("has_official_saas"))
    cn_giant_killed = bool(facts.get("china_giant_free_monopoly"))

    # Playbook A: Overseas PMF verified -> Mainland China SaaS localization
    score_a = 0.40 * d1_cn_arb + 0.20 * d4_wtp + 0.20 * d5_moat + 0.20 * d6_econ
    if not has_official_saas and d1_cn_arb < 80.0:
        score_a *= 0.78
    if cn_giant_killed:
        score_a = min(score_a, 45.0)

    # Playbook B: Human-facing AI Copilot / Autopilot SaaS wrapper
    score_b = 0.45 * d2a_copilot + 0.25 * d4_wtp + 0.15 * d3_ops + 0.15 * d6_econ
    if cn_giant_killed and d2a_copilot < 80.0:
        score_b *= 0.85

    # Playbook C: Agent-facing Cloud MCP / API / Sandbox Infrastructure
    score_c = 0.45 * d2b_agent + 0.25 * d3_ops + 0.15 * d6_econ + 0.15 * e_mat_100

    # Playbook D: Classic open-source alternative cloud hosting
    score_d = 0.30 * d3_ops + 0.25 * d4_wtp + 0.25 * d5_moat + 0.20 * d6_econ
    if license_tier == "YELLOW_STRICT":
        score_d = max(0.0, score_d - 8.0)
    elif license_tier == "RED_RESTRICTED":
        score_d = min(score_d, 55.0)
    if has_official_saas and d1_cn_arb < 60.0:
        # Official cloud already dominates without a regional gap
        score_d *= 0.80

    playbook_scores = {
        "CHINA_ARBITRAGE": round(score_a, 2),
        "AI_REBUILD": round(score_b, 2),
        "AGENT_INFRA": round(score_c, 2),
        "CLASSIC_CLOUD": round(score_d, 2),
    }

    ranked = sorted(playbook_scores.items(), key=lambda kv: kv[1], reverse=True)
    primary_playbook, top_raw_score = ranked[0]
    secondary_playbooks = [pb for pb, sc in ranked[1:] if sc >= 72.0]

    final_score = top_raw_score
    compound_bonus = 0.0
    if top_raw_score >= 72.0 and len(ranked) > 1 and ranked[1][1] >= 75.0:
        compound_bonus = 5.0
        final_score = min(100.0, round(final_score + compound_bonus, 2))

    veto_reasons: list[str] = []
    if eng_maturity < 2:
        veto_reasons.append("low_engineering_maturity")
        final_score = min(final_score, 45.0)
    if cn_compliance <= 2:
        veto_reasons.append("compliance_or_heavy_delivery_gate")
    if license_tier == "RED_RESTRICTED":
        veto_reasons.append("restricted_license_cleanroom_only")

    if "low_engineering_maturity" in veto_reasons or final_score < 60.0:
        grade = "C"
    elif veto_reasons:
        # Restricted license or heavy ToB delivery / compliance caution caps at B watchlist
        grade = "B"
    elif final_score >= 82.0 and eng_maturity >= 4 and cn_compliance >= 4:
        grade = "S"
    elif final_score >= 72.0 and eng_maturity >= 3 and cn_compliance >= 3:
        grade = "A"
    else:
        grade = "B"

    return {
        "primary_playbook": primary_playbook,
        "primary_playbook_label": PLAYBOOK_LABELS[primary_playbook],
        "secondary_playbooks": secondary_playbooks,
        "playbook_scores": playbook_scores,
        "compound_bonus": compound_bonus,
        "final_score": round(final_score, 2),
        "grade": grade,
        "veto_reasons": veto_reasons,
        "license_tier": license_tier,
        "base_scores": {
            "engineering_maturity": eng_maturity,
            "china_compliance_and_delivery": cn_compliance,
        },
    }


def detect_rolling_clusters(
    recent_evaluations: list[dict],
    *,
    min_cluster_size: int = 3,
    min_score: float = 60.0,
) -> list[dict]:
    """Identify vertical tracks that accumulated >= min_cluster_size B/A/S repos within a rolling 7-day window."""
    tag_buckets: dict[str, dict[str, dict]] = defaultdict(dict)

    for row in recent_evaluations or []:
        score = float(row.get("final_score") or 0.0)
        grade = str(row.get("grade") or "C")
        if score < min_score or grade not in ("S", "A", "B"):
            continue
        repo_name = str(row.get("repo_full_name") or "").strip()
        if not repo_name:
            continue
        tags = row.get("domain_tags") or []
        for raw_tag in tags[:3]:
            tag = str(raw_tag or "").strip()
            if not tag or len(tag) > 24:
                continue
            tag_buckets[tag][repo_name.lower()] = {
                "repo_full_name": repo_name,
                "html_url": f"https://github.com/{repo_name}",
                "final_score": round(score, 1),
                "grade": grade,
                "primary_playbook": row.get("primary_playbook") or "CLASSIC_CLOUD",
                "pitch": str((row.get("evaluation_payload") or {}).get("one_line_commercial_pitch") or ""),
            }

    clusters: list[dict] = []
    for tag, repo_map in tag_buckets.items():
        if len(repo_map) < min_cluster_size:
            continue
        repos = sorted(repo_map.values(), key=lambda r: r["final_score"], reverse=True)
        avg_score = round(sum(r["final_score"] for r in repos) / len(repos), 1)
        top_playbook = repos[0]["primary_playbook"]
        clusters.append({
            "track_name": tag,
            "repo_count": len(repos),
            "avg_score": avg_score,
            "dominant_playbook": top_playbook,
            "dominant_playbook_label": PLAYBOOK_LABELS.get(top_playbook, top_playbook),
            "signal_summary": (
                f"近 7 日在「{tag}」方向连续涌现 {len(repos)} 个商业潜力达标开源项目"
                f"（均分 {avg_score}），底层开源供给已跨过可用阈值，适合围绕「{PLAYBOOK_LABELS.get(top_playbook, '云端封装')}」整合切入。"
            ),
            "sample_repos": repos[:4],
        })

    clusters.sort(key=lambda c: (c["repo_count"], c["avg_score"]), reverse=True)
    return clusters[:4]


def validate_daily_topic_report_contract(report: object) -> tuple[bool, str]:
    """Cross-repository consumer contract check matching ahaIndex2's TopicReport TypeScript interface."""
    if not isinstance(report, dict):
        return False, "report_not_object"

    report_date = report.get("report_date")
    if not isinstance(report_date, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", report_date):
        return False, f"invalid_report_date:{report_date!r}"

    for key in ("topic_id", "topic_title"):
        val = report.get(key)
        if not isinstance(val, str) or not val.strip():
            return False, f"missing_required_str:{key}"

    stats = report.get("stats_summary")
    if not isinstance(stats, dict):
        return False, "stats_summary_not_object"
    for stat_key in ("total_scanned", "dedup_skipped", "rule_filtered", "triage_filtered", "deep_evaluated"):
        if not isinstance(stats.get(stat_key), int) or stats[stat_key] < 0:
            return False, f"invalid_stat:{stat_key}"

    blueprints = report.get("featured_blueprints")
    if not isinstance(blueprints, list) or len(blueprints) > 5:
        return False, "invalid_featured_blueprints_list"

    for idx, bp in enumerate(blueprints):
        if not isinstance(bp, dict):
            return False, f"blueprint_not_object:{idx}"
        if bp.get("grade") not in ("S", "A"):
            return False, f"blueprint_invalid_grade:{bp.get('grade')!r}"
        if bp.get("primary_playbook") not in VALID_PLAYBOOKS:
            return False, f"blueprint_invalid_playbook:{bp.get('primary_playbook')!r}"
        if bp.get("license_tier") not in VALID_LICENSE_TIERS:
            return False, f"blueprint_invalid_license_tier:{bp.get('license_tier')!r}"
        for str_key in ("repo_full_name", "html_url", "one_line_commercial_pitch", "why_they_pay", "pricing_strategy"):
            val = bp.get(str_key)
            if not isinstance(val, str) or not val.strip():
                return False, f"blueprint_missing_field:{idx}.{str_key}"
        features = bp.get("must_build_cloud_features")
        if not isinstance(features, list) or not features or not all(isinstance(f, str) and f.strip() for f in features):
            return False, f"blueprint_invalid_features:{idx}"

    watchlist = report.get("watchlist_items")
    if not isinstance(watchlist, list):
        return False, "watchlist_not_list"
    for idx, item in enumerate(watchlist):
        if not isinstance(item, dict):
            return False, f"watchlist_item_not_object:{idx}"
        for str_key in ("repo_full_name", "html_url", "primary_playbook", "highlight"):
            if not isinstance(item.get(str_key), str) or not item[str_key].strip():
                return False, f"watchlist_missing_field:{idx}.{str_key}"

    clusters = report.get("cluster_signals")
    if not isinstance(clusters, list):
        return False, "cluster_signals_not_list"

    return True, "ok"
