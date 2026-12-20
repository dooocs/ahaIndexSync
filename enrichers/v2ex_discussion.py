"""Summarize a V2EX topic's original post (with subtles) and discussion replies."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from enrichers.base import BaseEnricher, EnrichmentResult
from enrichers.registry import register
from infra.db import table_names
from infra.llm import call_llm

_TRIVIAL_REPLY_RE = re.compile(
    r"^(?:"
    r"\d+|"
    r"分母(?:\s*[+＋]\s*1|一下|打卡)?|"
    r"参与(?:一下)?|"
    r"支持(?:一下|一个)?|"
    r"顶(?:一下)?|"
    r"mark|收藏|占楼|前排|插眼|蹲一个?|观望|"
    r"哈哈+|笑死|不错(?:不错)?|厉害|牛逼?|感谢分享|谢谢分享|来晚了|"
    r"@\s*[\w-]+\s*(?:对|是的|感谢|谢谢|收到|好的|ok|1)\b"
    r")[！!。.~～😂🐶🤓👍\s]*$",
    re.IGNORECASE,
)

_ORIGINAL_POST_RE = re.compile(r"【原帖】([\s\S]*?)(?=\n\s*(?:【附言|【热门讨论】|Top comments:)|$)")
_SUBTLE_RE = re.compile(r"【附言(?:\s*\d+)?】([\s\S]*?)(?=\n\s*(?:【附言|【热门讨论】|Top comments:)|$)")


def _parse_json_field(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _is_v2ex_item(item: dict) -> bool:
    if (item.get("content_type") or "").strip().lower() == "v2ex_hot":
        return True
    if (item.get("source_name") or "").strip().lower() == "v2ex":
        return True
    url = (item.get("original_url") or "").lower()
    return "v2ex.com/t/" in url


def _clean_text(text: Any, limit: int | None = None) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if limit is not None and len(cleaned) > limit:
        return cleaned[:limit].rstrip()
    return cleaned


def _extract_from_raw_body(raw_body: str) -> tuple[str, list[str]]:
    if not raw_body:
        return "", []
    post_match = _ORIGINAL_POST_RE.search(raw_body)
    post_content = _clean_text(post_match.group(1), 6000) if post_match else ""
    subtles = [
        cleaned
        for match in _SUBTLE_RE.finditer(raw_body)
        if (cleaned := _clean_text(match.group(1), 2000))
    ]
    return post_content, subtles


def _is_trivial_reply(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if _TRIVIAL_REPLY_RE.match(stripped):
        return True
    # Very short @mention acknowledgments without substance
    without_mentions = re.sub(r"@\s*[\w-]+(?:\s*#\d+)?", "", stripped).strip()
    if len(without_mentions) <= 4 and not re.search(r"https?://|\d{2,}", without_mentions):
        return True
    return False


def _select_meaningful_replies(comments: list[dict], max_items: int = 15) -> list[dict]:
    valid = [c for c in comments if isinstance(c, dict) and _clean_text(c.get("text"))]
    substantive = [c for c in valid if not _is_trivial_reply(_clean_text(c.get("text")))]
    pool = substantive if substantive else valid

    def _sort_key(entry: tuple[int, dict]) -> tuple[int, int, int]:
        idx, comment = entry
        thanked = int(comment.get("thanked") or 0)
        text_len = len(_clean_text(comment.get("text")))
        # Prioritize thanked replies first, then richer replies while keeping original order for similar length
        richness_bucket = 2 if text_len >= 80 else (1 if text_len >= 25 else 0)
        return (-thanked, -richness_bucket, idx)

    ranked = [c for _, c in sorted(enumerate(pool), key=_sort_key)]
    return ranked[:max_items]


def _sanitize_resources(raw_resources: Any) -> list[dict[str, str]]:
    if not isinstance(raw_resources, list):
        return []
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw_resources:
        if not isinstance(entry, dict):
            continue
        name = _clean_text(entry.get("name"), 80)
        if not name:
            continue
        url = _clean_text(entry.get("url"), 400)
        if url:
            lower = url.lower()
            if not lower.startswith(("http://", "https://")) or "v2ex.com" in lower:
                url = ""
        note = _clean_text(entry.get("note"), 120)
        dedup_key = name.lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        cleaned.append({"name": name, "url": url, "note": note})
        if len(cleaned) >= 6:
            break
    return cleaned


def _sanitize_reply_highlights(raw_highlights: Any) -> list[dict[str, str]]:
    if not isinstance(raw_highlights, list):
        return []
    out: list[dict[str, str]] = []
    for entry in raw_highlights:
        if not isinstance(entry, dict):
            continue
        point = _clean_text(entry.get("point"), 220)
        if not point:
            continue
        author = _clean_text(entry.get("author"), 60).lstrip("@")
        out.append({"author": author, "point": point})
        if len(out) >= 6:
            break
    return out


def _sanitize_string_list(raw: Any, *, max_items: int = 5, max_chars: int = 140) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for entry in raw:
        text = _clean_text(entry, max_chars)
        if text:
            out.append(text)
        if len(out) >= max_items:
            break
    return out


def _format_top_comments_raw(replies: list[dict], limit: int = 6) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []
    for reply in replies[:limit]:
        text = _clean_text(reply.get("text"), 600)
        if not text:
            continue
        formatted.append(
            {
                "author": _clean_text(reply.get("author"), 60) or "匿名",
                "thanked": int(reply.get("thanked") or 0),
                "text": text,
            }
        )
    return formatted


@register("v2ex_discussion")
class V2EXDiscussionEnricher(BaseEnricher):
    enrichment_type = "v2ex_digest"

    def __init__(self, sb, config, api_key: str = "", table_suffix: str = ""):
        super().__init__(sb, config, api_key, table_suffix)
        self._body_cache: dict[str, tuple[str, list[str]]] = {}

    def applies_to(self, item: dict) -> bool:
        return _is_v2ex_item(item)

    def preload(self, items: list[dict], snapshot_date: str) -> None:
        self._body_cache = {}
        missing_ids: list[str] = []
        for item in items:
            if not self.applies_to(item):
                continue
            extra = _parse_json_field(item.get("extra"))
            if not _clean_text(extra.get("post_content")) and item.get("item_id"):
                missing_ids.append(str(item["item_id"]))

        if not missing_ids:
            return

        _, _, _, content_table = table_names(self.table_suffix)
        try:
            rows = (
                self.sb.table(content_table)
                .select("item_id, raw_body")
                .in_("item_id", missing_ids)
                .execute()
                .data
                or []
            )
        except Exception as exc:
            print(f"  ⚠️ [v2ex_discussion] preload {content_table} 失败: {exc}")
            return

        for row in rows:
            item_id = row.get("item_id")
            if item_id:
                self._body_cache[str(item_id)] = _extract_from_raw_body(row.get("raw_body") or "")

    def run(self, item: dict) -> EnrichmentResult | None:
        extra = _parse_json_field(item.get("extra"))
        metrics = _parse_json_field(item.get("raw_metrics"))

        item_id = str(item.get("item_id") or "")
        cached_post, cached_subtles = self._body_cache.get(item_id, ("", []))

        post_content = _clean_text(extra.get("post_content"), 6000) or cached_post
        raw_subtles = extra.get("subtles")
        subtles = (
            [s for entry in raw_subtles if (s := _clean_text(entry, 2000))]
            if isinstance(raw_subtles, list)
            else []
        ) or cached_subtles

        raw_comments = extra.get("top_comments")
        comments = raw_comments if isinstance(raw_comments, list) else []
        meaningful_replies = _select_meaningful_replies(comments, max_items=15)

        original_title = _clean_text(extra.get("original_title") or item.get("raw_title") or item.get("processed_title"), 300)
        author = _clean_text(item.get("author"), 80)
        node = _clean_text(extra.get("node"), 80)
        reply_count = int(metrics.get("replies") or len(comments))

        if not post_content and not subtles and not meaningful_replies:
            return None

        top_comments_raw = _format_top_comments_raw(meaningful_replies, limit=6)
        base_data: dict[str, Any] = {
            "original_title": original_title,
            "author": author,
            "node": node,
            "reply_count": reply_count,
            "post_content": post_content[:4000],
            "subtles": subtles[:5],
            "top_comments_raw": top_comments_raw,
        }

        prompt_cfg = self.config.get_prompt("enrich_v2ex_discussion")
        if not prompt_cfg or not self.api_key:
            fallback_summary = post_content[:360] if post_content else f"原帖标题为「{original_title}」，正文较简短，核心信息集中在评论区讨论中。"
            return EnrichmentResult(
                enrichment_type=self.enrichment_type,
                enricher_name=self.name,
                data={
                    **base_data,
                    "post_summary": fallback_summary,
                    "post_highlights": [],
                    "discussion_summary": "",
                    "reply_highlights": [],
                    "sentiment": None,
                    "core_debate": "",
                    "key_resources": [],
                    "llm_skipped": True,
                },
            )

        post_block_parts = []
        if post_content:
            post_block_parts.append(post_content[:4000])
        else:
            post_block_parts.append("（楼主未填写正文，仅通过标题发起讨论）")
        for idx, subtle in enumerate(subtles[:5], start=1):
            post_block_parts.append(f"【附言 {idx}】{subtle[:1000]}")
        post_block = "\n\n".join(post_block_parts)

        reply_lines: list[str] = []
        for r in meaningful_replies:
            thanked = int(r.get("thanked") or 0)
            prefix = f"[❤️{thanked}] " if thanked > 0 else ""
            reply_author = _clean_text(r.get("author"), 60) or "匿名"
            reply_text = _clean_text(r.get("text"), 500)
            reply_lines.append(f"{prefix}@{reply_author}: {reply_text}")
        replies_block = "\n\n".join(reply_lines) or "（暂无有效回复）"

        prompt = prompt_cfg.render(
            original_title=original_title,
            processed_title=_clean_text(item.get("processed_title") or original_title, 200),
            node=node or "未知节点",
            author=author or "匿名",
            reply_count=str(reply_count),
            post_content=post_block,
            replies_text=replies_block,
        )

        ai = call_llm(prompt, prompt_cfg, system_prompt="You only output JSON.", api_key=self.api_key)
        if not ai:
            return EnrichmentResult(
                enrichment_type=self.enrichment_type,
                enricher_name=self.name,
                data={
                    **base_data,
                    "post_summary": post_content[:360] if post_content else "",
                    "post_highlights": [],
                    "discussion_summary": "",
                    "reply_highlights": [],
                    "sentiment": None,
                    "core_debate": "",
                    "key_resources": [],
                    "llm_failed": True,
                },
            )

        sentiment = ai.get("sentiment")
        if sentiment not in ("positive", "mixed", "negative"):
            sentiment = None

        data = {
            **base_data,
            "post_summary": _clean_text(ai.get("post_summary"), 800),
            "post_highlights": _sanitize_string_list(ai.get("post_highlights"), max_items=5, max_chars=160),
            "discussion_summary": _clean_text(ai.get("discussion_summary"), 600),
            "reply_highlights": _sanitize_reply_highlights(ai.get("reply_highlights")),
            "sentiment": sentiment,
            "core_debate": _clean_text(ai.get("core_debate"), 120),
            "key_resources": _sanitize_resources(ai.get("key_resources")),
            "analyzed_reply_count": len(meaningful_replies),
        }

        time.sleep(prompt_cfg.request_interval)

        return EnrichmentResult(
            enrichment_type=self.enrichment_type,
            enricher_name=self.name,
            data=data,
        )
