# stages/coarse_filter.py
"""
粗排过滤：Process 之后、Enrich 之前。
只做"排除"，不做打分。保留的候选进入 Enrich。

排除条件（满足任一即排除）：
  - aha_index < coarse_filter_min_aha（默认 0.25）
  - Octopus 采集时标记为不可访问的链接
  - URL 重复（保留 aha_index 更高的一条）


"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from supabase import Client

from pipeline.config_loader import PipelineConfig
from infra.db import pages, table_names
from infra.time_utils import today_str
from stages.quality_gates import evaluate_content_hygiene, sanitize_candidate_url


def _dedup_by_url(data: list[dict]) -> tuple[list[dict], list[dict]]:
    seen: dict[str, dict] = {}
    dupes = []
    for item in data:
        cleaned = sanitize_candidate_url(item.get("original_url", ""))
        if not cleaned:
            continue
        item["original_url"] = cleaned
        if cleaned in seen:
            existing = seen[cleaned]
            if (item.get("aha_index", 0) or 0) > (existing.get("aha_index", 0) or 0):
                dupes.append(existing)
                seen[cleaned] = item
            else:
                dupes.append(item)
        else:
            seen[cleaned] = item
    return list(seen.values()), dupes


def run_coarse_filter(sb: Client, config: PipelineConfig, table_suffix: str = "", *, input_ids: set[str] | None = None) -> dict:
    _, processed_table, _, _ = table_names(table_suffix)
    today = today_str()

    min_aha = float(config.get_param("coarse_filter_min_aha", 0.25))
    max_age_days = int(config.get_param("coarse_filter_max_age_days", 7))
    min_hn_stars = int(config.get_param("coarse_filter_min_hn_github_stars", 50))

    query = sb.table(processed_table).select("*").eq("snapshot_date", today).order("item_id")
    data = [row for row in pages(query) if input_ids is None or row["item_id"] in input_ids]
    initial = len(data)
    print(f"📋 今日 processed_items 共 {initial} 条")

    if not data:
        return {"initial": 0, "dedup_removed": 0, "hygiene_removed": 0, "dead_links": 0, "low_aha": 0, "survived": 0, "items": []}

    data, dupes = _dedup_by_url(data)
    if dupes:
        print(f"🔀 去重: 去除 {len(dupes)} 条，保留 {len(data)} 条")

    hygiene_kept = []
    hygiene_removed = 0
    for item in data:
        ok, _ = evaluate_content_hygiene(
            item,
            reference_date=today,
            max_age_days=max_age_days,
            min_hn_github_stars=min_hn_stars,
        )
        if ok:
            hygiene_kept.append(item)
        else:
            hygiene_removed += 1
    data = hygiene_kept
    if hygiene_removed:
        print(f"🧹 质量门禁过滤: 去除 {hygiene_removed} 条过期/低星/残缺链接，保留 {len(data)} 条")

    before_aha = len(data)
    data = [d for d in data if (d.get("aha_index") or 0) >= min_aha]
    low_aha = before_aha - len(data)
    if low_aha:
        print(f"⚖️ aha_index<{min_aha}: 去除 {low_aha} 条，保留 {len(data)} 条")

    dead_links = [item for item in data if (item.get("extra") or {}).get("link_accessible") is False]
    data = [item for item in data if (item.get("extra") or {}).get("link_accessible") is not False]

    data.sort(key=lambda x: x.get("aha_index") or 0, reverse=True)

    print(f"📊 粗排完成: {initial} → {len(data)} 条进入 Enrich")
    return {
        "initial": initial,
        "dedup_removed": len(dupes),
        "hygiene_removed": hygiene_removed,
        "low_aha": low_aha,
        "dead_links": len(dead_links),
        "survived": len(data),
        "items": data,
    }
