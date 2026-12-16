"""Evidence and edition-wide selection for the daily-rank-v3 templates."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
import json
import re

from pipeline.config_loader import PipelineConfig

POINTS = {"freshness": 25, "evidence": 25, "impact": 20, "actionability": 20, "audience_fit": 10}
PENALTIES = {"marketing_penalty": 15, "duplicate_penalty": 15, "political_penalty": 30}
TAGS = {"deal", "macro", "gossip", "incident", "lifestyle"}
MIN_SCORE = 50
MAX_TOP_THREE_GAP = 8


def uses_v3(config: PipelineConfig) -> bool:
    return getattr(config.get_prompt("rank_candidate"), "template", "").lstrip().startswith("daily-rank-v3")


def source_material(title, body, published, source, kind, url, metrics) -> dict:
    text = (body or "").strip()
    title_only = not text or " ".join(text.split()) == " ".join((title or "").split())
    return {
        "source": source, "type": kind, "url": url, "title": title,
        "source_time": str(published) if published else None,
        "title_only": title_only, "excerpt": "" if title_only else text[:1200],
        "metrics": metrics or {},
    }


def prepare_candidates(sb, tables, items: list[dict], today: str) -> list[dict]:
    """Use the edition date (including backfills), never a newer raw snapshot."""
    raw, _, display, content = tables
    start = (date.fromisoformat(today) - timedelta(days=3)).isoformat()
    history_table = "published_edition_items" if display == "display_items" else display
    history = (sb.table(history_table).select("snapshot_date,processed_title")
               .gte("snapshot_date", start).lt("snapshot_date", today)
               .order("snapshot_date", desc=True).order("rank").limit(120).execute().data or [])
    titles = [[r["snapshot_date"], r["processed_title"][:80]] for r in history if r.get("processed_title")]
    sources = {}
    for offset in range(0, len(items), 80):
        ids = [item["item_id"] for item in items[offset:offset + 80]]
        rows = (sb.table(raw).select(f"id,published_at,{content}(raw_body,enriched_body)")
                .eq("snapshot_date", today).in_("id", ids).execute().data or [])
        for row in rows:
            doc = row.get(content) or {}
            if isinstance(doc, list):
                doc = doc[0] if doc else {}
            sources[row["id"]] = (doc.get("enriched_body") or doc.get("raw_body"), row.get("published_at"))

    result = []
    for item in items:
        body, published = sources.get(item["item_id"], (None, None))
        source = source_material(item.get("raw_title"), body, published, item["source_name"],
                                 item["content_type"], item.get("original_url"), item.get("raw_metrics"))
        # Transient input only. No raw excerpts or previous stories on the public row.
        result.append(dict(item, _source=source, _recent=titles))
    return result


def candidate_json(index: int, item: dict, hints: list[str]) -> str:
    return json.dumps({
        "index": index, "source": item["_source"],
        "draft": {"title": item.get("processed_title"), "summary": item.get("summary"),
                  "insight": item.get("expert_insight")},
        "hints": [line[:180] for line in hints[:3]],
    }, ensure_ascii=False)


def scored_records(items: list[dict], scores: list[dict]) -> list[dict]:
    """Reject incomplete or malformed batches instead of substituting process scores."""
    if not isinstance(scores, list) or len(scores) != len(items):
        raise ValueError("incomplete rank scores")
    seen = set()
    records = []
    for score in scores:
        idx = score.get("index") if isinstance(score, dict) else None
        if type(idx) is not int or idx not in range(1, len(items) + 1) or idx in seen:
            raise ValueError("invalid or duplicate rank index")
        seen.add(idx)
        for key, maximum in {**POINTS, **PENALTIES}.items():
            value = score.get(key)
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError(f"invalid score for {key}")
        if score["political_penalty"] not in (0, 30):
            raise ValueError("invalid political penalty")
        if score.get("decision") not in ("keep", "unsupported", "repeat", "stale", "off_topic"):
            raise ValueError("missing editorial decision")
        for key in ("event_key", "comment"):
            if not isinstance(score.get(key), str) or not score[key].strip():
                raise ValueError(f"invalid {key}")
        tags = score.get("tags")
        if not isinstance(tags, list) or any(not isinstance(tag, str) or tag not in TAGS for tag in tags):
            raise ValueError("invalid editorial tags")
        total = sum(score[k] for k in POINTS) - sum(score[k] for k in PENALTIES)
        detail = {k: score[k] for k in (*POINTS, *PENALTIES, "decision", "event_key", "comment")}
        detail["rubric"] = "daily-rank-v3"
        records.append({"item": items[idx - 1], "ai_score": total, "ai_detail": detail,
                        "tags": list(dict.fromkeys(tags)), "comment": score["comment"], "selected": False})
    return records


def _event(text: str) -> str:
    return re.sub(r"[\s_-]+", "-", text.casefold().strip())


def select_edition(records: list[dict], config: PipelineConfig) -> list[dict]:
    """Select across all groups. Limits are ceilings, never reasons to fill a weak slot."""
    limits = {g.group_name: g.limit for g in config.rank_groups}
    slots = {s.tag_name: s for s in config.tag_slots}
    groups, tags = Counter(), Counter()
    selected, seen, events = [], set(), set()
    minimum = int(config.get_param("rank_min_score", MIN_SCORE))
    if not 0 <= minimum <= 100:
        raise ValueError("invalid rank_min_score")

    def is_paper(record):
        # Paper pages are archived separately by lifecycle.roster. A duplicate
        # paper must not win the lead or suppress the visible version.
        item = record["item"]
        return ((item.get("content_type") or "").strip().lower() in {"paper", "papers", "hf_papers"}
                 or bool(re.search(r"\bpapers?\b", item["source_name"], re.I)))

    for r in sorted(records, key=lambda row: (is_paper(row), -(row["ai_score"] or 0), row["item"]["item_id"])):
        item, detail, group = r["item"], r["ai_detail"], r["group"]
        score = r["ai_score"]
        key = _event(detail.get("event_key", ""))
        r["selected"] = False
        if "deal" in r["tags"]:
            reason = "deal"
        elif score is None or detail.get("flagged"):
            reason = "unscored"
        elif item["_source"]["title_only"]:
            reason = "title_only"
        elif detail["decision"] != "keep":
            reason = detail["decision"]
        elif detail["evidence"] < 12 or detail["freshness"] < 8 or score < minimum:
            reason = "below_threshold"
        elif item["item_id"] in seen or key in events:
            reason = "duplicate_event"
        elif groups[group] >= limits[group]:
            reason = "group_limit"
        elif any(tag in slots and (tags[tag] >= slots[tag].max_slots or score < slots[tag].min_score)
                 for tag in r["tags"]):
            reason = "tag_limit"
        else:
            r["selected"] = True
            selected.append(r)
            groups[group] += 1
            tags.update(r["tags"])
            seen.add(item["item_id"])
            events.add(key)
            reason = "selected"
        detail["selection"] = reason

    if selected and is_paper(selected[0]):
        raise RuntimeError("日报仅剩隐藏的论文条目，保留原有展示")
    # Diversify the first screen only for near-ties, keeping the strongest lead.
    if len(selected) > 3 and len({r["group"] for r in selected[:3]}) == 1:
        for i, record in enumerate(selected[3:], 3):
            if is_paper(record) or record["ai_score"] < selected[2]["ai_score"] - MAX_TOP_THREE_GAP:
                break
            if record["group"] != selected[0]["group"]:
                selected.insert(2, selected.pop(i))
                break
    return selected
