# stages/rank.py

from __future__ import annotations

import os
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from supabase import Client
from pipeline.config_loader import PipelineConfig, RankGroupConfig, TagSlotConfig
from infra.db import table_names, item_enrichments_table
from infra.llm import _model_extra_body, _handle_invalid_temperature, _resolve_temperature, make_llm_client
from infra.time_utils import today_str
# From this edition on, offers have a separate publication channel.
DEALS_SEPARATE_FROM = "2026-12-14"

def _is_valid_display_row(row: dict) -> bool:
    """校验 row 是否满足 display_items 表的 DB 约束。
    
    目前已知约束：
    - aha_index ∈ [0, 1]（CHECK display_items_aha_check）
    """
    aha = row.get("aha_index")
    if aha is not None:
        try:
            aha_f = float(aha)
        except (TypeError, ValueError):
            print(f"  ⚠️ 跳过 row：aha_index 非数值 ({aha!r}) - {row.get('processed_title')!r}")
            return False
        if not (0.0 <= aha_f <= 1.0):
            print(f"  ⚠️ 跳过 row：aha_index 越界 ({aha_f}) - {row.get('processed_title')!r}")
            return False
    return True
    
def _build_display_row(item: dict, rank: int, today: str) -> dict:
    extra = dict(item.get("extra")) if isinstance(item.get("extra"), dict) else {}
    return {
        "processed_item_id": item["item_id"],
        "snapshot_date": today,
        "source_name": item["source_name"],
        "content_type": item["content_type"],
        "original_url": item["original_url"],
        "author": item.get("author"),
        "processed_title": item.get("processed_title"),
        "summary": item.get("summary"),
        "category": item.get("category"),
        "tags": item.get("tags", []),
        "keywords": item.get("keywords", []),
        "aha_index": item.get("aha_index", 0),
        "expert_insight": item.get("expert_insight"),
        "display_metrics": item.get("display_metrics"),
        "raw_metrics": item.get("raw_metrics"),
        "extra": extra,
        "rank": rank,
        "model": item.get("model"),
    }


def _attach_enrichment(row: dict, enrichment_map: dict[str, dict[str, dict]] | None) -> None:
    if not enrichment_map:
        return
    enrich = enrichment_map.get(row["processed_item_id"]) or {}
    enrichment = {}
    comments = enrich.get("comments")
    if comments:
        enrichment["sentiment"] = comments.get("sentiment")
        enrichment["comment_count"] = comments.get("comment_count")
        enrichment["core_debate"] = comments.get("core_debate")
        enrichment["top_insights"] = comments.get("top_insights")
        enrichment["top_comments_raw"] = comments.get("top_comments_raw")
        enrichment["alternatives"] = comments.get("alternatives")
    eco = enrich.get("ecosystem")
    if eco:
        enrichment["maturity"] = eco.get("maturity")
        enrichment["ecosystem_position"] = eco.get("ecosystem_position")
        enrichment["unique_value"] = eco.get("unique_value")
        enrichment["competitors"] = eco.get("competitors")
        if eco.get("saas_potential"):
            enrichment["saas_potential"] = eco.get("saas_potential")
        if eco.get("saas_angle"):
            enrichment["saas_angle"] = eco.get("saas_angle")
    web = enrich.get("web_context")
    if web:
        enrichment["related_articles"] = web.get("related_articles")
        enrichment["key_discussions"] = web.get("key_discussions")
    v2ex = enrich.get("v2ex_digest")
    if v2ex:
        enrichment["v2ex_digest"] = {
            "original_title": v2ex.get("original_title"),
            "author": v2ex.get("author"),
            "node": v2ex.get("node"),
            "reply_count": v2ex.get("reply_count"),
            "post_content": v2ex.get("post_content"),
            "subtles": v2ex.get("subtles") or [],
            "post_summary": v2ex.get("post_summary"),
            "post_highlights": v2ex.get("post_highlights") or [],
            "discussion_summary": v2ex.get("discussion_summary"),
            "reply_highlights": v2ex.get("reply_highlights") or [],
            "sentiment": v2ex.get("sentiment"),
            "core_debate": v2ex.get("core_debate"),
            "key_resources": v2ex.get("key_resources") or [],
            "top_comments_raw": v2ex.get("top_comments_raw") or [],
        }
    digest = enrich.get("content_digest")
    if digest:
        enrichment["content_digest"] = {
            "source_fidelity": digest.get("source_fidelity"),
            "overview": digest.get("overview"),
            "key_points": digest.get("key_points") or [],
            "community_summary": digest.get("community_summary") or "",
            "reply_highlights": digest.get("reply_highlights") or [],
        }
    novelty = enrich.get("novelty")
    if isinstance(novelty, dict) and novelty.get("is_verified_new_thing"):
        enrichment["novelty"] = {
            "is_verified_new_thing": True,
            "is_daily_new_thing": bool(novelty.get("is_daily_new_thing")),
            "novelty_kind": novelty.get("novelty_kind"),
            "kind_label": novelty.get("kind_label"),
            "term": novelty.get("term"),
            "one_liner": novelty.get("one_liner"),
            "why_new": novelty.get("why_new"),
            "worthiness_score": novelty.get("worthiness_score"),
            "novelty_score": novelty.get("novelty_score"),
            "search_query": novelty.get("search_query"),
            "scarcity_level": novelty.get("scarcity_level"),
            "footprint_label": novelty.get("footprint_label"),
            "prior_external_hits": novelty.get("prior_external_hits"),
            "launch_echo_hits": novelty.get("launch_echo_hits"),
            "total_raw_hits": novelty.get("total_raw_hits"),
            "repo_age_days": novelty.get("repo_age_days"),
            "repo_created_at": novelty.get("repo_created_at"),
        }
    if enrichment:
        if not isinstance(row.get("extra"), dict):
            row["extra"] = {}
        row["extra"]["enrichment"] = enrichment
        if isinstance(enrichment.get("novelty"), dict) and enrichment["novelty"].get("is_daily_new_thing"):
            row["extra"]["daily_new_thing"] = True


def _fetch_enrichment_map(sb: Client, item_ids: list[str], today: str, suffix: str = "") -> dict[str, dict[str, dict]]:
    """按 item_id 聚合当天 enrichment：{item_id: {enrichment_type: data}}"""
    if not item_ids:
        return {}
    ie_table = item_enrichments_table(suffix)
    out: dict[str, dict[str, dict]] = {}
    batch_size = 200
    for i in range(0, len(item_ids), batch_size):
        chunk = item_ids[i:i + batch_size]
        try:
            rows = (
                sb.table(ie_table)
                .select("item_id, enrichment_type, data")
                .eq("snapshot_date", today)
                .in_("item_id", chunk)
                .execute()
                .data
                or []
            )
        except Exception as e:
            print(f"  ⚠️ 读取 {ie_table} 失败: {e}")
            rows = []
        for r in rows:
            out.setdefault(r["item_id"], {})[r["enrichment_type"]] = r.get("data") or {}
    return out


def _format_enrichment_hint(
    enrich_by_type: dict[str, dict],
) -> list[str]:
    """把 enrichment 拼成几行 hint。没有就返回空列表。"""
    lines: list[str] = []

    novelty = enrich_by_type.get("novelty")
    if isinstance(novelty, dict) and novelty.get("is_verified_new_thing"):
        term = novelty.get("term") or ""
        kind_lbl = novelty.get("kind_label") or "新物种"
        fp_lbl = novelty.get("footprint_label") or "全网近零检索"
        one_liner = novelty.get("one_liner") or ""
        lines.append(f"新物种核验:[{kind_lbl}] {term}（{fp_lbl}）— {one_liner}")

    comments = enrich_by_type.get("comments")
    if comments:
        sentiment = comments.get("sentiment")
        if isinstance(sentiment, list):
            sentiment = sentiment[0] if sentiment else None
        if not isinstance(sentiment, str):
            sentiment = None
        debate = comments.get("core_debate")
        if isinstance(debate, list):
            debate = "；".join(str(x) for x in debate if x)
        if sentiment or debate:
            parts = []
            if sentiment:
                parts.append({"positive": "正面为主", "mixed": "意见分歧", "negative": "负面居多"}.get(sentiment, sentiment))
            if debate:
                parts.append(f"核心争论：{debate}")
            if parts:
                lines.append("社区反馈:" + "，".join(parts))
        alts = comments.get("alternatives") or []
        if isinstance(alts, list):
            alts_str = [str(a) for a in alts if a]
            if alts_str:
                lines.append(f"评论提到的替代方案:{', '.join(alts_str[:5])}")

    eco = enrich_by_type.get("ecosystem")
    if eco:
        competitors = eco.get("competitors") or []
        if isinstance(competitors, list):
            comp_str = ", ".join(
                f"{c.get('name')}({c.get('stars') or '?'}⭐)"
                for c in competitors[:4]
                if isinstance(c, dict) and c.get("name")
            )
        else:
            comp_str = ""
        position = eco.get("ecosystem_position") or ""
        if not isinstance(position, str):
            position = str(position)
        unique_val = eco.get("unique_value") or ""
        if not isinstance(unique_val, str):
            unique_val = str(unique_val)
        parts = []
        if comp_str:
            parts.append(f"竞品:{comp_str}")
        if position:
            parts.append(position)
        if unique_val:
            parts.append(f"独特价值：{unique_val}")
        if parts:
            lines.append("生态:" + "；".join(parts))
        maturity = eco.get("maturity")
        if isinstance(maturity, list):
            maturity = maturity[0] if maturity else None
        if isinstance(maturity, str) and maturity:
            lines.append(f"成熟度:{maturity}")
        saas_pot = eco.get("saas_potential")
        saas_angle = eco.get("saas_angle")
        if isinstance(saas_pot, str) and saas_pot:
            angle_str = f"（{saas_angle}）" if isinstance(saas_angle, str) and saas_angle else ""
            lines.append(f"SaaS化潜力:{saas_pot}{angle_str}")

    v2ex = enrich_by_type.get("v2ex_digest")
    if v2ex:
        v2ex_parts = []
        node = v2ex.get("node")
        reply_count = v2ex.get("reply_count")
        meta_bits = []
        if isinstance(node, str) and node.strip():
            meta_bits.append(f"节点={node.strip()}")
        if isinstance(reply_count, (int, float)) and reply_count > 0:
            meta_bits.append(f"回复={int(reply_count)}")
        if meta_bits:
            v2ex_parts.append(" / ".join(meta_bits))
        if isinstance(v2ex.get("post_summary"), str) and v2ex["post_summary"]:
            v2ex_parts.append(f"原帖要点：{v2ex['post_summary'][:180]}")
        if isinstance(v2ex.get("discussion_summary"), str) and v2ex["discussion_summary"]:
            v2ex_parts.append(f"社区共识：{v2ex['discussion_summary'][:140]}")
        if isinstance(v2ex.get("core_debate"), str) and v2ex["core_debate"]:
            v2ex_parts.append(f"讨论焦点：{v2ex['core_debate']}")
        highlights = v2ex.get("reply_highlights")
        if isinstance(highlights, list):
            points = [
                str(h.get("point", "")).strip()[:80]
                for h in highlights[:2]
                if isinstance(h, dict) and str(h.get("point", "")).strip()
            ]
            if points:
                v2ex_parts.append("高赞实测：" + " | ".join(points))
        if v2ex_parts:
            lines.append("V2EX 讨论:" + "；".join(v2ex_parts))

    return lines


def _dedup_by_url(data: list[dict]) -> tuple[list[dict], list[dict]]:
    """保留兼容：如果有人直接调用 run_rank 而未走 coarse_filter。"""
    seen: dict[str, dict] = {}
    dupes = []
    for item in data:
        url = item.get("original_url", "")
        if not url:
            continue
        if url in seen:
            existing = seen[url]
            if (item.get("aha_index", 0) or 0) > (existing.get("aha_index", 0) or 0):
                dupes.append(existing)
                seen[url] = item
            else:
                dupes.append(item)
        else:
            seen[url] = item
    return list(seen.values()), dupes


def _fmt_metrics(raw) -> str:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return raw
    return json.dumps(raw, ensure_ascii=False) if raw else "{}"


def _parse_dict(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _parse_str_list(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return []


_OFF_TOPIC_COMMUNITY_NODES = frozenset({
    "情感",
    "情感问题",
    "生活",
    "健康",
    "亲子",
    "二手交易",
    "水深火热",
    "相亲",
    "婚姻",
})

_NON_SAAS_REPO_KEYWORDS = (
    "awesome-",
    "awesome ",
    "roadmap",
    "cheatsheet",
    "cheat-sheet",
    "dotfiles",
    "wallpaper",
    "interview",
    "tutorial",
    "course",
    "video-museum",
    "失传视频",
    "面试",
    "八股",
    "电子书",
    "教学级",
    "微型gpt",
    "microgpt",
    "无操作系统",
    "裸机",
    "bare-metal",
    "baremetal",
    "no-std",
    "osdev",
    "设计系统",
    "design-system",
    "stylex",
    "icon-pack",
)

_SAAS_HOSTING_SIGNALS = (
    "self-hosted",
    "selfhosted",
    "自托管",
    "私有化部署",
    "saas",
    "multi-tenant",
    "multitenant",
    "多租户",
    "托管",
    "cloud-native",
    "control-plane",
    "admin-panel",
    "dashboard",
    "webhook",
    "工作台",
    "管理后台",
)

_SAAS_INFRA_API_SIGNALS = (
    "ai-gateway",
    "llm-gateway",
    "mcp-gateway",
    "mcp-server",
    "model-context-protocol",
    "openai-gateway",
    "openai-proxy",
    "api-gateway",
    "网关",
    "sandbox",
    "sandboxing",
    "沙箱",
    "headless-browser",
    "headless browser",
    "browser-automation",
    "无头浏览器",
    "网页抓取",
    "大规模抓取",
    "web-scraping",
)

_SAAS_WORKFLOW_B2B_SIGNALS = (
    "workflow",
    "工作流",
    "automation",
    "自动化",
    "ocr",
    "pdf-parser",
    "pdf-extractor",
    "pdf-converter",
    "document-analysis",
    "layout-analysis",
    "文档解析",
    "observability",
    "ai-observability",
    "llm-observability",
    "可观测",
    "llm-tracing",
    "tracing",
    "agent-evaluation",
    "llm-evaluation",
    "rag-evaluation",
    "ai-evals",
    "guardrails",
    "护栏",
    "llmops",
    "agentops",
    "ai-governance",
    "权限审批",
    "human-in-the-loop",
    "知识库",
    "智能客服",
    "crm",
    "billing",
    "invoicing",
)


def _community_tier(item: dict) -> str | None:
    source = (item.get("source_name") or "").strip().lower()
    ctype = (item.get("content_type") or "").strip().lower()
    url = (item.get("original_url") or "").strip().lower()
    extra = _parse_dict(item.get("extra"))
    source_tag = str(extra.get("source_tag") or "").strip().lower()

    if (
        source in ("v2ex", "linux do", "linuxdo", "linux.do")
        or ctype in ("v2ex_hot", "linuxdo_hot")
        or "v2ex.com/t/" in url
        or "linux.do/t/" in url
        or source_tag == "dev_community"
    ):
        return "domestic_community"

    if (
        source.startswith("reddit")
        or source in ("show hn", "lobsters", "lobsters top")
        or ctype == "reddit"
        or source_tag in ("ai_community", "show_hn")
    ):
        return "peer_community"

    return None


def _compute_community_boost(
    item: dict,
    base_score: float,
    detail: dict,
    enrich: dict[str, dict],
    config: PipelineConfig,
) -> float:
    tier = _community_tier(item)
    if not tier:
        return 0.0

    if (
        detail.get("political_penalty", 0) > 0
        or detail.get("marketing_penalty", 0) >= 8
        or detail.get("duplicate_penalty", 0) >= 8
    ):
        return 0.0

    extra = _parse_dict(item.get("extra"))
    metrics = _parse_dict(item.get("raw_metrics"))
    v2ex = enrich.get("v2ex_digest") or {}
    comments = enrich.get("comments") or {}
    node = str(v2ex.get("node") or extra.get("node") or "").strip()

    has_dims = any(k in detail for k in ("actionability", "tech_depth", "audience_fit"))
    aud = float(detail.get("audience_fit") or 0)
    act = float(detail.get("actionability") or 0)
    td = float(detail.get("tech_depth") or 0)

    if node in _OFF_TOPIC_COMMUNITY_NODES and not (has_dims and aud >= 7 and base_score >= 48):
        return 0.0

    if tier == "domestic_community":
        min_score = float(config.get_param("rank_community_min_score", 28))
        if has_dims:
            if base_score < min_score or aud < 4 or (act + td) < 12:
                return 0.0
        elif base_score < max(45.0, min_score):
            return 0.0

        boost = float(config.get_param("rank_v2ex_base_boost", 10))
        if has_dims and (act >= 16 or aud >= 7 or td >= 12):
            boost += 3.0

        replies = int(v2ex.get("reply_count") or metrics.get("replies") or metrics.get("comments") or 0)
        analyzed = int(v2ex.get("analyzed_reply_count") or 0)
        highlights = v2ex.get("reply_highlights")
        highlight_count = len(highlights) if isinstance(highlights, list) else 0
        if replies >= 35 or analyzed >= 8 or highlight_count >= 3:
            boost += 2.0

        max_boost = float(config.get_param("rank_v2ex_max_boost", 15))
        return min(max_boost, boost)

    # peer_community (Reddit / Show HN / Lobsters)
    peer_min = float(config.get_param("rank_peer_community_min_score", 40))
    if has_dims:
        if base_score < peer_min or aud < 5 or (act + td) < 16:
            return 0.0
    elif base_score < max(50.0, peer_min):
        return 0.0

    boost = float(config.get_param("rank_peer_community_boost", 5))
    comment_count = int(comments.get("comment_count") or metrics.get("comments") or metrics.get("replies") or 0)
    if comment_count >= 25 or bool(comments.get("core_debate")):
        boost += 2.0
    return min(7.0, boost)


def _compute_saas_repo_boost(
    item: dict,
    base_score: float,
    detail: dict,
    enrich: dict[str, dict],
    config: PipelineConfig,
) -> tuple[float, list[str]]:
    ctype = (item.get("content_type") or "").strip().lower()
    source = (item.get("source_name") or "").strip().lower()
    url = (item.get("original_url") or "").strip().lower()
    if ctype != "repo" and not ("github.com/" in url and source in ("github trending", "github search")):
        return 0.0, []

    min_score = float(config.get_param("rank_saas_repo_min_score", 55))
    if base_score < min_score:
        return 0.0, []

    if (
        detail.get("political_penalty", 0) > 0
        or detail.get("duplicate_penalty", 0) >= 4
        or detail.get("marketing_penalty", 0) >= 6
    ):
        return 0.0, []

    metrics = _parse_dict(item.get("raw_metrics"))
    extra = _parse_dict(item.get("extra"))
    eco = enrich.get("ecosystem") or {}

    stars = int(metrics.get("stars") or 0)
    forks = metrics.get("forks")
    if forks is not None and int(forks) == 0 and stars >= 80:
        return 0.0, []

    license_raw = str(extra.get("license") or "").strip().lower()
    if license_raw and any(bad in license_raw for bad in ("non-commercial", "noncommercial", "cc-by-nc", "commons-clause")):
        return 0.0, []

    topics = [t.lower() for t in (_parse_str_list(extra.get("topics")) or _parse_str_list(eco.get("topics")))]
    repo_name = str(extra.get("repo_full_name") or eco.get("repo_full_name") or url).lower()
    text_blob = " ".join([
        repo_name,
        str(item.get("processed_title") or ""),
        str(item.get("raw_title") or ""),
        str(item.get("summary") or ""),
        str(extra.get("description") or ""),
        str(eco.get("ecosystem_position") or ""),
        str(eco.get("unique_value") or ""),
        str(eco.get("saas_angle") or ""),
        " ".join(topics),
    ]).lower()

    if any(kw in text_blob for kw in _NON_SAAS_REPO_KEYWORDS):
        return 0.0, []

    llm_saas = detail.get("saas_potential") or eco.get("saas_potential")
    if llm_saas == "low":
        return 0.0, []

    raw_signal = 0.0
    reasons: list[str] = []

    if llm_saas == "high":
        raw_signal += 6.0
        reasons.append("llm_saas_high")
    elif llm_saas == "medium":
        raw_signal += 3.0
        reasons.append("llm_saas_medium")

    if any(sig in text_blob for sig in _SAAS_HOSTING_SIGNALS):
        raw_signal += 3.0
        reasons.append("self_hosted_platform")

    if any(sig in text_blob for sig in _SAAS_INFRA_API_SIGNALS):
        raw_signal += 4.0
        reasons.append("api_gateway_sandbox_infra")

    if any(sig in text_blob for sig in _SAAS_WORKFLOW_B2B_SIGNALS):
        raw_signal += 4.0
        reasons.append("b2b_workflow_observability")

    if raw_signal <= 0:
        return 0.0, []

    maturity = eco.get("maturity")
    if isinstance(maturity, list):
        maturity = maturity[0] if maturity else None
    if maturity in ("production", "beta"):
        raw_signal += 2.0
        reasons.append(f"maturity_{maturity}")

    if raw_signal < 4.0:
        return 0.0, []

    max_boost = float(config.get_param("rank_saas_repo_max_boost", 12))
    return min(max_boost, raw_signal), reasons


def _calibrate_record_score(
    record: dict,
    enrichment_map: dict[str, dict[str, dict]] | None,
    config: PipelineConfig,
) -> None:
    """对单条打分结果做确定性校准加权（V2EX 等开发者社区 + 可被 SaaS 化的高分仓库）。"""
    score = record.get("ai_score")
    if score is None:
        return
    detail = record.get("ai_detail")
    if not isinstance(detail, dict):
        detail = {}
        record["ai_detail"] = detail
    if "base_score" in detail:
        return

    item = record.get("item") or {}
    item_id = item.get("item_id")
    enrich = (enrichment_map or {}).get(item_id) or {}
    base_score = float(score)

    community_boost = _compute_community_boost(item, base_score, detail, enrich, config)
    saas_boost, saas_reasons = _compute_saas_repo_boost(item, base_score, detail, enrich, config)

    max_combined = float(config.get_param("rank_max_calibration_boost", 15))
    total_boost = min(max_combined, community_boost + saas_boost)
    if total_boost <= 0:
        return

    detail["base_score"] = round(base_score, 1)
    if community_boost > 0:
        detail["community_boost"] = round(community_boost, 1)
    if saas_boost > 0:
        detail["saas_repo_boost"] = round(saas_boost, 1)
        detail["saas_signals"] = saas_reasons

    record["ai_score"] = min(98.0, round(base_score + total_boost, 1))


def _candidate_block(
    i: int,
    c: dict,
    enrichment_map: dict[str, dict[str, dict]],
) -> str:
    item_id = c.get("item_id")
    extra = _parse_dict(c.get("extra"))
    topics = _parse_str_list(extra.get("topics"))
    lines = [
        f"[{i+1}] 来源:{c['source_name']}",
        f"类型:{c.get('content_type','')}",
        f"标题:{c.get('processed_title') or c.get('raw_title')}",
        f"摘要:{c.get('summary','')}",
        f"参考指标:{_fmt_metrics(c.get('raw_metrics'))}",
    ]
    if topics:
        lines.append(f"Topics:{', '.join(topics[:12])}")
    enrich = enrichment_map.get(item_id) or {}
    for hint in _format_enrichment_hint(enrich):
        lines.append(hint)
    return "\n".join(lines)


def _records_from_llm(candidates: list[dict], score_map: dict[int, dict]) -> list[dict]:
    records = []
    for i, item in enumerate(candidates):
        s = score_map.get(i)
        if s:
            total = (s.get("actionability", 0) + s.get("tech_depth", 0) + s.get("impact", 0) + s.get("scarcity", 0) + s.get("audience_fit", 0)
                     - s.get("marketing_penalty", 0) - s.get("duplicate_penalty", 0) - s.get("political_penalty", 0))
            detail = {k: s.get(k, 0) for k in ["actionability", "tech_depth", "impact", "scarcity", "audience_fit", "marketing_penalty", "duplicate_penalty", "political_penalty"]}
            saas_pot = s.get("saas_potential")
            if saas_pot in ("high", "medium", "low"):
                detail["saas_potential"] = saas_pot
            detail["comment"] = s.get("comment", "")
            records.append({"item": item, "ai_score": total, "ai_detail": detail, "tags": s.get("tags", []), "comment": s.get("comment", ""), "selected": False})
        else:
            records.append({"item": item, "ai_score": (item.get("aha_index") or 0) * 100, "ai_detail": {"comment": "AI 未返回该条打分"}, "tags": [], "comment": "", "selected": False})
    return records


def _records_degraded(candidates: list[dict], reason: str, flagged: str | None = None) -> list[dict]:
    """某一批 LLM 彻底失败，按 aha_index * 100 降级打分。
    flagged: 'content_filter' 等标记，保留在 ai_detail 里便于后续筛选/人工审核。
    """
    records = []
    for item in candidates:
        detail = {"comment": f"降级: {reason[:100]}"}
        if flagged:
            detail["flagged"] = flagged
        records.append({
            "item": item,
            "ai_score": (item.get("aha_index") or 0) * 100,
            "ai_detail": detail,
            "tags": [],
            "comment": "",
            "selected": False,
        })
    return records


def _score_batch_with_llm(
    candidates: list[dict],
    group: str,
    config: PipelineConfig,
    api_key: str,
    enrichment_map: dict[str, dict[str, dict]],
    batch_label: str,
) -> list[dict]:
    """对一小批候选调 LLM 打分，返回 records。LLM 失败时返回 aha_index 降级 records。"""
    prompt_cfg = config.get_prompt("rank_candidate")
    idea_cfg = config.get_prompt("rank_idea")
    scoring_cfg = config.get_prompt("rank_scoring")
    system_cfg = config.get_prompt("rank_system")

    candidate_text = "\n\n".join(
        _candidate_block(i, c, enrichment_map)
        for i, c in enumerate(candidates)
    )

    prompt = prompt_cfg.render(
        group=group,
        count=str(len(candidates)),
        idea_guide=idea_cfg.template if idea_cfg else "",
        scoring_guide=scoring_cfg.template if scoring_cfg else "",
        candidate_text=candidate_text,
    )

    client = make_llm_client(prompt_cfg.model_base_url, api_key)
    temperature = _resolve_temperature(prompt_cfg.model, prompt_cfg.temperature)
    extra_body = _model_extra_body(prompt_cfg.model)
    messages = [
        {"role": "system", "content": system_cfg.template if system_cfg else "You are a JSON-only scorer."},
        {"role": "user", "content": prompt},
    ]

    max_attempts = max(1, prompt_cfg.max_retries if hasattr(prompt_cfg, 'max_retries') else 2)
    attempt = 0
    while attempt < max_attempts:
        try:
            response = client.chat.completions.create(
                messages=messages,
                model=prompt_cfg.model,
                temperature=temperature,
                response_format={"type": "json_object"},
                extra_body=extra_body,
            )
            content = response.choices[0].message.content or ""
            if not content.strip():
                raise ValueError("LLM 返回空内容（疑似内容过滤）")

            result = json.loads(content)
            scores = result.get("scores", [])
            score_map: dict[int, dict] = {}
            for s in scores:
                idx = s.get("index", 0) - 1
                if 0 <= idx < len(candidates):
                    score_map[idx] = s

            time.sleep(prompt_cfg.request_interval)
            return _records_from_llm(candidates, score_map)

        except Exception as e:
            err_str = str(e)
            fallback_temp = _handle_invalid_temperature(prompt_cfg.model, temperature, err_str)
            if fallback_temp is not None:
                temperature = fallback_temp
                continue  # 温度回退不消耗 attempt

            is_content_filter = "content_filter" in err_str or "high risk" in err_str or "空内容" in err_str
            is_rate_limit = "429" in err_str or "overloaded" in err_str
            if is_rate_limit and attempt < max_attempts - 1:
                wait = 2 ** (attempt + 2)
                print(f"  ⏳ 限流，{wait}s 后重试 ({attempt + 1}/{max_attempts})")
                time.sleep(wait)
                attempt += 1
                continue

            if is_content_filter:
                print(f"  ⚠️ [{group}/{batch_label}] LLM 内容过滤或空返，降级为 aha_index 排序并标记 flagged=content_filter: {err_str[:100]}")
                return _records_degraded(candidates, err_str, flagged="content_filter")
            print(f"  ⚠️ [{group}/{batch_label}] AI 打分失败: {err_str[:150]}，降级为 aha_index 排序")
            return _records_degraded(candidates, err_str, flagged="llm_error")

    return _records_degraded(candidates, "重试耗尽", flagged="llm_retry_exhausted")


def _ai_score(
    candidates: list[dict],
    group: str,
    limit: int,
    config: PipelineConfig,
    api_key: str,
    enrichment_map: dict[str, dict[str, dict]],
    *,
    must_include: bool = False,
) -> tuple[list[dict], list[dict]]:
    prompt_cfg = config.get_prompt("rank_candidate")
    if not api_key or not candidates or not prompt_cfg:
        sorted_items = sorted(candidates, key=lambda x: x.get("aha_index", 0), reverse=True)
        records = [{"item": item, "ai_score": None, "tags": [], "comment": "AI 不可用", "selected": i < limit, "ai_detail": {}} for i, item in enumerate(sorted_items)]
        return sorted_items[:limit], records

    # 分批打分：当候选数 > batch_size 时切块
    # 目的：单批 prompt 更短，哪批遇到内容过滤只影响那批；整体健壮性大幅提升
    batch_size = int(config.get_param("rank_batch_size", 12))
    batches: list[list[dict]] = []
    if len(candidates) <= batch_size:
        batches = [candidates]
    else:
        # 按原顺序切片，每批 ≤ batch_size；最后一批如果 < batch_size/2，合并到前一批避免碎批
        step = batch_size
        for i in range(0, len(candidates), step):
            batches.append(candidates[i:i + step])
        if len(batches) >= 2 and len(batches[-1]) < max(3, step // 2):
            tail = batches.pop()
            batches[-1].extend(tail)
        print(f"  ↳ {len(candidates)} 条切成 {len(batches)} 批: {[len(b) for b in batches]}")

    all_records: list[dict] = []
    for bi, batch in enumerate(batches):
        label = f"batch{bi+1}/{len(batches)}"
        batch_records = _score_batch_with_llm(
            batch, group, config, api_key, enrichment_map, label,
        )
        all_records.extend(batch_records)

    for rec in all_records:
        _calibrate_record_score(rec, enrichment_map, config)

    all_records.sort(key=lambda r: r.get("ai_score") or 0, reverse=True)
    # The supplement has its own supply. Fill every ordinary group from the
    # next highest ranked stories, keeping the full record list for audit.
    regular = all_records
    if today_str() >= DEALS_SEPARATE_FROM:
        regular = [r for r in all_records if "deal" not in (r.get("tags") or [])]

    min_ai_score = float(config.get_param("rank_min_ai_score", 38))
    eligible = regular
    if not must_include and min_ai_score > 0:
        eligible = [
            r for r in regular
            if r.get("ai_score") is None or (r.get("ai_score") or 0) >= min_ai_score
        ]
    for record in eligible[:limit]:
        record["selected"] = True

    selected = [r["item"] for r in all_records if r["selected"]]
    for r in all_records:
        flag = "✅" if r["selected"] else "  "
        title = (r["item"].get("processed_title") or r["item"].get("raw_title", ""))[:40]
        tags_str = f" [{','.join(r['tags'])}]" if r.get("tags") else ""
        detail = r.get("ai_detail") if isinstance(r.get("ai_detail"), dict) else {}
        boost_bits = []
        if detail.get("community_boost"):
            boost_bits.append(f"+社区{detail['community_boost']:g}")
        if detail.get("saas_repo_boost"):
            boost_bits.append(f"+SaaS{detail['saas_repo_boost']:g}")
        boost_str = f" ({','.join(boost_bits)})" if boost_bits else ""
        score = r.get("ai_score")
        score_str = f"{score:5.1f}" if score is not None else "  n/a"
        print(f"    {flag} {score_str} | {title}{tags_str}{boost_str}")

    return selected, all_records


def _apply_tag_slots(
    display_rows: list[dict],
    all_records: list[dict],
    tag_slots: list[TagSlotConfig],
    today: str,
    enrichment_map: dict[str, dict[str, dict]] | None = None,
    protected_ids: set[str] | None = None,
) -> list[dict]:
    selected_ids = {r["processed_item_id"] for r in display_rows}
    protected = set(protected_ids or ())
    promoted_ids: set[str] = set()
    tags_by_id: dict[str, list[str]] = {
        rec["item"]["item_id"]: list(rec.get("tags", []))
        for rec in all_records
        if rec.get("item", {}).get("item_id")
    }
    selected_tags: dict[str, int] = {}
    for item_id in selected_ids:
        for tag in tags_by_id.get(item_id, []):
            selected_tags[tag] = selected_tags.get(tag, 0) + 1

    def _find_replace_index() -> int | None:
        # Prefer replacing the lowest-ranked non-promoted, non-protected (non-must_include) row.
        for idx in range(len(display_rows) - 1, -1, -1):
            pid = display_rows[idx]["processed_item_id"]
            if pid not in promoted_ids and pid not in protected:
                return idx
        # Fall back to any non-promoted row if all rows are protected.
        for idx in range(len(display_rows) - 1, -1, -1):
            pid = display_rows[idx]["processed_item_id"]
            if pid not in promoted_ids:
                return idx
        return None

    for ts in tag_slots:
        current = selected_tags.get(ts.tag_name, 0)
        if current >= ts.max_slots:
            continue
        tag_candidates = [
            a for a in all_records
            if ts.tag_name in a.get("tags", [])
            and a.get("item", {}).get("item_id") not in selected_ids
            and (a.get("ai_score") or 0) >= ts.min_score
        ]
        tag_candidates.sort(key=lambda a: a.get("ai_score", 0), reverse=True)
        need = ts.max_slots - current
        for tc in tag_candidates[:need]:
            replace_idx = _find_replace_index()
            if replace_idx is None:
                break
            replaced = display_rows[replace_idx]
            replaced_id = replaced["processed_item_id"]
            item = tc["item"]
            new_row = _build_display_row(item, replaced["rank"], today)
            ai_score = tc.get("ai_score")
            if ai_score is not None:
                new_row["aha_index"] = round(max(0.0, min(1.0, ai_score / 100)), 2)
            _attach_enrichment(new_row, enrichment_map)

            display_rows[replace_idx] = new_row
            selected_ids.discard(replaced_id)
            for tag in tags_by_id.get(replaced_id, []):
                selected_tags[tag] = max(0, selected_tags.get(tag, 0) - 1)
            selected_ids.add(item["item_id"])
            promoted_ids.add(item["item_id"])
            for tag in tc.get("tags", []):
                selected_tags[tag] = selected_tags.get(tag, 0) + 1
            print(f"  🏷️ [{ts.tag_name}] 保底替换: {item.get('processed_title', '')[:40]}")
    return display_rows


def run_rank(
    sb: Client,
    config: PipelineConfig,
    table_suffix: str = "",
    candidates: list[dict] | None = None,
) -> dict:
    """
    candidates: 上游 coarse_filter 传入的候选列表。
      - 若为 None，退化为从 processed_items 读取并做基本去重，保证向后兼容。
    """
    _, processed_table, display_table, _ = table_names(table_suffix)
    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    today = today_str()

    if candidates is None:
        data = sb.table(processed_table).select("*").eq("snapshot_date", today).execute().data or []
        print(f"📋 今日 processed_items 共 {len(data)} 条（未经粗排）")
        data, dupes = _dedup_by_url(data)
        if dupes:
            print(f"🔀 去重: 去除 {len(dupes)} 条，保留 {len(data)} 条")
    else:
        data = candidates
        print(f"📋 Rank 输入候选 {len(data)} 条")

    if not data:
        print("✅ 无数据，退出")
        return {"display_count": 0}

    item_ids = [d["item_id"] for d in data]
    enrichment_map = _fetch_enrichment_map(sb, item_ids, today, table_suffix)
    if enrichment_map:
        print(f"🧩 enrichment 命中 {len(enrichment_map)} 条")

    source_map: dict[str, list[dict]] = {}
    for item in data:
        source_map.setdefault(item["source_name"], []).append(item)

    all_records = []
    audit_updates = []
    protected_ids: set[str] = set()
    staged_rows: list[tuple[float, int, int, dict]] = []
    score_lookup: dict[str, float] = {}
    group_order_lookup: dict[str, int] = {}

    for group_cfg in config.rank_groups:
        group_candidates = []
        for source in group_cfg.source_names:
            group_candidates.extend(source_map.get(source, []))
        if not group_candidates:
            continue

        print(f"  [{group_cfg.group_name}] {len(group_candidates)} 条候选 → AI 打分:")
        selected, records = _ai_score(
            group_candidates, group_cfg.group_name, group_cfg.limit,
            config, api_key, enrichment_map, must_include=group_cfg.must_include,
        )
        # Also block replacement via legacy deal slots or a second tag.
        all_records.extend(r for r in records if today < DEALS_SEPARATE_FROM or "deal" not in (r.get("tags") or []))

        for r in records:
            pid = r["item"]["item_id"]
            group_order_lookup[pid] = group_cfg.sort_order
            if r.get("ai_score") is not None:
                score_lookup[pid] = float(r["ai_score"])
            action = "selected" if r["selected"] else "filtered_by_ai"
            audit_updates.append((pid, {"rank_group": group_cfg.group_name, "rank_action": action, "rank_score": r.get("ai_score"), "rank_detail": r.get("ai_detail")}))

        score_by_id = {r["item"]["item_id"]: r.get("ai_score") for r in records}
        for within_idx, item in enumerate(selected):
            row = _build_display_row(item, 0, today)
            ai_score = score_by_id.get(item["item_id"])
            if ai_score is not None:
                row["aha_index"] = round(max(0.0, min(1.0, ai_score / 100)), 2)
                sort_score = float(ai_score)
            else:
                sort_score = float(row.get("aha_index") or 0) * 100.0

            _attach_enrichment(row, enrichment_map)

            if group_cfg.must_include:
                protected_ids.add(item["item_id"])
            staged_rows.append((sort_score, group_cfg.sort_order, within_idx, row))

    # Pin verified 今日新东西 winner: guarantee inclusion & protect from tag-slot replacement
    from stages.novelty_rules import is_daily_new_thing_row, pin_daily_new_thing_first

    novelty_winner = next(
        (
            it
            for it in data
            if (
                ((enrichment_map.get(it["item_id"]) or {}).get("novelty") or {}).get("is_daily_new_thing") is True
                or is_daily_new_thing_row(it)
            )
        ),
        None,
    )
    if novelty_winner is not None:
        winner_pid = novelty_winner["item_id"]
        protected_ids.add(winner_pid)
        staged_pids = {entry[3]["processed_item_id"] for entry in staged_rows}
        if winner_pid not in staged_pids:
            nov_meta = (enrichment_map.get(winner_pid) or {}).get("novelty") or {}
            winner_score = score_lookup.get(winner_pid)
            if winner_score is None:
                winner_score = float(
                    nov_meta.get("novelty_score")
                    or (float(novelty_winner.get("aha_index") or 0.82) * 100.0)
                )
                score_lookup[winner_pid] = winner_score
            winner_row = _build_display_row(novelty_winner, 1, today)
            winner_row["aha_index"] = round(max(0.0, min(1.0, float(winner_score) / 100.0)), 2)
            _attach_enrichment(winner_row, enrichment_map)
            if not isinstance(winner_row.get("extra"), dict):
                winner_row["extra"] = {}
            winner_row["extra"]["daily_new_thing"] = True
            staged_rows.insert(0, (float(winner_score), -1, 0, winner_row))
            if any(pid == winner_pid for pid, _ in audit_updates):
                audit_updates = [
                    (pid, {**upd, "rank_action": "selected"} if pid == winner_pid else upd)
                    for pid, upd in audit_updates
                ]
            else:
                audit_updates.append((
                    winner_pid,
                    {
                        "rank_group": "今日新东西",
                        "rank_action": "selected",
                        "rank_score": float(winner_score),
                        "rank_detail": {"comment": "今日新东西首条置顶"},
                    },
                ))

    # Fallback safety: if every non-mandatory candidate fell below rank_min_ai_score,
    # retain the highest-scoring regular record so an edition never publishes empty.
    if not staged_rows and all_records:
        top_rec = max(all_records, key=lambda r: r.get("ai_score") or 0)
        top_item = top_rec["item"]
        fallback_row = _build_display_row(top_item, 1, today)
        if top_rec.get("ai_score") is not None:
            fallback_row["aha_index"] = round(max(0.0, min(1.0, float(top_rec["ai_score"]) / 100)), 2)
        _attach_enrichment(fallback_row, enrichment_map)
        staged_rows.append((float(top_rec.get("ai_score") or 0), 0, 0, fallback_row))
        audit_updates = [
            (pid, {**upd, "rank_action": "selected"} if pid == top_item["item_id"] else upd)
            for pid, upd in audit_updates
        ]

    # Sort globally by calibrated score across groups so high-value V2EX threads
    # and SaaS-izable repos surface in top ranks instead of trailing by group sort_order.
    staged_rows.sort(key=lambda entry: (-entry[0], entry[1], entry[2]))
    display_rows = []
    for idx, (_, _, _, row) in enumerate(staged_rows, start=1):
        row["rank"] = idx
        display_rows.append(row)

    if all_records and config.tag_slots:
        display_rows = _apply_tag_slots(
            display_rows,
            all_records,
            config.tag_slots,
            today,
            enrichment_map=enrichment_map,
            protected_ids=protected_ids,
        )
        display_rows.sort(
            key=lambda r: (
                -score_lookup.get(r["processed_item_id"], float(r.get("aha_index") or 0) * 100.0),
                group_order_lookup.get(r["processed_item_id"], 999),
                r.get("rank", 999),
            )
        )
        for idx, row in enumerate(display_rows, start=1):
            row["rank"] = idx

    if display_rows:
        before = len(display_rows)
        display_rows = [r for r in display_rows if _is_valid_display_row(r)]
        skipped = before - len(display_rows)
        if skipped:
            print(f"  🛡️ 防御性过滤：跳过 {skipped}/{before} 条违反约束的 row")
        display_rows = pin_daily_new_thing_first(display_rows)
        if display_rows and is_daily_new_thing_row(display_rows[0]):
            print(f"  🌟 今日新东西置顶 Rank 1: {display_rows[0].get('processed_title')}")

    if display_rows:
        # Delete previous edition rows only after scoring & validation succeeded.
        sb.table(display_table).delete().eq("snapshot_date", today).execute()
        print(f"🗑️ 已清除今日旧 display 数据\n")
        sb.table(display_table).insert(display_rows).execute()

    for item_id, update_data in audit_updates:
        try:
            sb.table(processed_table).update(update_data).eq("item_id", item_id).eq("snapshot_date", today).execute()
        except Exception as e:
            print(f"  ⚠️ 回写审计失败 {item_id}: {e}")

    print(f"\n📊 Rank 完成: display {len(display_rows)} 条")
    return {"display_count": len(display_rows)}
