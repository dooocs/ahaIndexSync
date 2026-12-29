"""Pure rules, prompt template, and anti-hallucination sanitizer for full-text content_digest."""

from __future__ import annotations

import json
import re
from typing import Any

from enrichers._utils import clean_body_for_llm, split_body_and_comments

MAX_PRIMARY_BODY_CHARS = 8500
MAX_COMMENTS_CHARS = 3500

_TRIVIAL_COMMENT_RE = re.compile(
    r"^(?:\d+|\+1|mark|收藏|前排|插眼|占楼|蹲(?:一个)?|支持(?:一下)?|顶(?:一下)?|"
    r"感谢(?:楼主|分享)?|谢谢(?:分享)?|牛逼?|厉害|不错|好文|哈哈+|笑死|分母.*)[!！。.～~\s]*$",
    re.IGNORECASE,
)

_META_PREFIX_RE = re.compile(
    r"^(?:根据(?:提供的)?原文(?:内容|信息)?[，,：:\s]*|"
    r"原文(?:主要)?(?:介绍了|讲述了|分享了|探讨了)[：:\s]*|"
    r"(?:本文|本帖|该项目|本项目|本仓库|该仓库|(?:这篇|本篇)(?:文章|帖子|博客))(?:主要)?(?:介绍了|讲述了|分享了|探讨了)[：:\s]*)",
)

_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+", re.MULTILINE)
_MD_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_LEADING_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s*")
_URL_ONLY_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


DEFAULT_CONTENT_DIGEST_PROMPT_TEMPLATE = """你是「向上研究所」的原文精要还原编辑。读者希望直接在站内弹框读懂这篇内容的完整干货，无需再跳去外部网页。
你的唯一职责是：严格基于下方提供的【原文正文/README】与【社区高赞评论】，忠实、具体、高密度地还原原始内容本身，绝不编造原文没有出现的数字、架构细节或功能。

标题：{title}
中文导读标题：{processed_title}
来源：{source_name}（类型：{content_type}）
正文抓取状态：{body_status}

【原文正文 / README】
{primary_body}

【社区高赞评论】
{comments_text}

请输出严格合法的 JSON 对象，包含以下字段：

source_fidelity:
  - "full" / "partial" / "headline_only" 三选一
  - 若正文抓取状态为 headline_only（无实质正文），必须填 "headline_only"

overview:
  - 1-2 个自然段的纯文本中文（总计 150-320 字，段落之间用 \\n 分隔），忠实还原原文具体讲了什么
  - 若是开源仓库 / 开发工具 / 新产品：讲清它解决的具体工程问题、核心实现机制或架构原理、支持的技术栈/运行形态（如本地离线/语言/协议/定价）以及原文披露的性能指标或边界限制
  - 若是技术长文 / 博客 / 行业资讯：顺着作者脉络还原问题背景、核心技术方案或事件来龙去脉、关键实验数据/对比结果以及作者的最终结论
  - 若是社区实战帖（LINUX DO / Reddit / Show HN 等）：还原楼主的具体使用场景、配置环境、实测数据或核心诉求
  - 若正文抓取状态为 headline_only：用 1 段话（60-110 字）如实交代该链接主题与已知背景，绝不凭标题脑补未抓取到的正文细节
  - 严禁写“本文介绍了…”“根据原文…”等套话开头；严禁使用 Markdown 符号（不要 ###、**、-）

key_points:
  - 字符串数组，3-5 条原文核心干货要点，每条 20-68 字
  - 必须提炼原文里的硬核事实：具体功能模块、关键参数/命令/API 设计、Benchmark 对比数字、硬件/环境门槛或具体踩坑结论
  - 若正文抓取状态为 headline_only（无实质正文），必须返回空数组 []，严禁编造要点
  - 每条直接写干货内容，不要加序号或破折号前缀，不要使用 ** 加粗

community_summary:
  - 若【社区高赞评论】中有实质讨论，用 1 段纯文本中文（60-150 字）概括评论区的核心共识、实测补充、质疑槽点或提到的替代工具
  - 若无有效评论，返回空字符串 ""

reply_highlights:
  - 若【社区高赞评论】中有高价值回复，提炼 2-4 条最具信息量的实测/反驳/经验，对象数组，每项含 author（作者名，不含 @）和 point（25-85 字中文提炼，保留具体数据或工具名）
  - 忽略纯表情、抖机灵或“mark/+1/支持”等灌水评论；若无有效评论则返回空数组 []

只输出 JSON，不要任何额外解释。"""


def is_v2ex_item_dict(item: dict[str, Any]) -> bool:
    source = str(item.get("source_name") or "").strip().lower()
    ctype = str(item.get("content_type") or "").strip().lower()
    url = str(item.get("original_url") or "").strip().lower()
    if source == "v2ex" or ctype == "v2ex_hot" or "v2ex.com/" in url:
        return True
    extra = _parse_dict(item.get("extra"))
    octp = _parse_dict(extra.get("octopus"))
    return str(octp.get("sub_source_type") or "").strip().lower() == "v2ex"


def _parse_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _strip_inline_html(text: str) -> str:
    text = re.sub(r"<p\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub("", text)
    return (
        text.replace("&#x27;", "'")
        .replace("&quot;", '"')
        .replace("&gt;", ">")
        .replace("&lt;", "<")
        .replace("&amp;", "&")
        .strip()
    )


def _clean_plain_prose(value: Any, max_chars: int, *, allow_newlines: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    text = _MD_HEADING_RE.sub("", text)
    text = _MD_BOLD_RE.sub(r"\1", text)
    text = text.replace("**", "").replace("__", "")
    text = _META_PREFIX_RE.sub("", text).strip()
    if allow_newlines:
        paras = [
            re.sub(r"[ \t]+", " ", _LEADING_BULLET_RE.sub("", ln).strip())
            for ln in text.split("\n")
        ]
        paras = [p for p in paras if p]
        text = "\n".join(paras[:3])
    else:
        text = _LEADING_BULLET_RE.sub("", text)
        text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip("，,、；; ") + "…"
    return text


def is_trivial_comment(text: str) -> bool:
    trimmed = (text or "").strip()
    if not trimmed:
        return True
    if _TRIVIAL_COMMENT_RE.match(trimmed):
        return True
    without_mentions = re.sub(r"@\s*[\w.-]+", "", trimmed).strip()
    if len(without_mentions) <= 5 and not re.search(r"https?://|\d{2,}", without_mentions):
        return True
    return False


def is_substantive_primary_body(primary_body: str, title: str = "") -> bool:
    """判断除去标题与裸 URL 后，是否抓到了足够支撑原文还原的真实正文。"""
    body = (primary_body or "").strip()
    if not body:
        return False
    clean_title = (title or "").strip()
    if clean_title and body == clean_title:
        return False
    residual = body
    if clean_title and residual.startswith(clean_title):
        residual = residual[len(clean_title) :].strip()
    residual = _URL_ONLY_RE.sub("", residual)
    residual = re.sub(r"[\s\-_=|:>#*`~\[\]()]+" , "", residual)
    return len(residual) >= 60


def extract_digest_inputs(item: dict[str, Any], raw_or_enriched_body: str | None) -> dict[str, Any]:
    """从 item.extra 与 items_content 提取清洗后的原文正文与高价值评论块。"""
    extra = _parse_dict(item.get("extra"))
    raw_title = str(item.get("raw_title") or item.get("title") or item.get("processed_title") or "").strip()
    processed_title = str(item.get("processed_title") or raw_title).strip()

    primary_raw, trailing_comments = split_body_and_comments(raw_or_enriched_body)
    post_content = str(extra.get("post_content") or "").strip()
    if post_content and len(post_content) > len(primary_raw):
        primary_source = post_content
    else:
        primary_source = primary_raw or str(extra.get("readme_excerpt") or "") or str(extra.get("description") or "")

    primary_cleaned = clean_body_for_llm(primary_source, max_chars=MAX_PRIMARY_BODY_CHARS)
    has_body = is_substantive_primary_body(primary_cleaned, raw_title)

    # 优先使用结构化 top_comments（HN / LINUX DO / Reddit / Product Hunt 均使用该字段）
    comment_lines: list[str] = []
    raw_comments = extra.get("top_comments")
    if isinstance(raw_comments, list):
        for entry in raw_comments:
            if not isinstance(entry, dict):
                continue
            c_text = _strip_inline_html(str(entry.get("text") or entry.get("body") or ""))
            if not c_text or is_trivial_comment(c_text):
                continue
            author = str(entry.get("author") or "匿名").strip().lstrip("@") or "匿名"
            score = entry.get("points") or entry.get("thanked") or entry.get("likes") or entry.get("votes") or 0
            badge = f"[👍{int(score)}] " if isinstance(score, (int, float)) and int(score) > 0 else ""
            comment_lines.append(f"{badge}@{author}: {c_text[:450]}")
            if len(comment_lines) >= 12:
                break

    if comment_lines:
        comments_text = "\n\n".join(comment_lines)[:MAX_COMMENTS_CHARS]
    elif trailing_comments:
        filtered_trailing = [
            ln.strip()
            for ln in trailing_comments.splitlines()
            if ln.strip() and not is_trivial_comment(re.sub(r"^-\s*[^:]{1,30}:\s*", "", ln.strip()))
        ]
        comments_text = "\n".join(filtered_trailing)[:MAX_COMMENTS_CHARS]
    else:
        comments_text = ""

    has_comments = len(comments_text.strip()) >= 20
    return {
        "title": raw_title,
        "processed_title": processed_title,
        "source_name": str(item.get("source_name") or "Unknown"),
        "content_type": str(item.get("content_type") or "article"),
        "primary_body": primary_cleaned if has_body else (primary_cleaned or raw_title or "（无正文）"),
        "comments_text": comments_text if has_comments else "（无有效评论）",
        "has_substantive_body": has_body,
        "has_comments": has_comments,
        "body_status": "full_or_excerpt" if has_body else "headline_only",
    }


def sanitize_content_digest(
    raw_ai: dict[str, Any] | None,
    *,
    primary_body: str,
    title: str = "",
    has_comments: bool = False,
) -> dict[str, Any] | None:
    """确定性清洗与防幻觉门禁：无实质正文时严禁输出伪造的 key_points。"""
    if not isinstance(raw_ai, dict):
        return None

    has_body = is_substantive_primary_body(primary_body, title)
    raw_fidelity = str(raw_ai.get("source_fidelity") or "").strip().lower()
    if not has_body:
        fidelity = "headline_only"
    elif raw_fidelity in ("full", "partial"):
        fidelity = raw_fidelity
    else:
        fidelity = "full" if len((primary_body or "").strip()) >= 600 else "partial"

    overview = _clean_plain_prose(
        raw_ai.get("overview"),
        max_chars=420 if has_body else 180,
        allow_newlines=True,
    )

    key_points: list[str] = []
    if has_body and isinstance(raw_ai.get("key_points"), list):
        seen_points: set[str] = set()
        for entry in raw_ai["key_points"]:
            pt = _clean_plain_prose(entry, max_chars=110, allow_newlines=False)
            if len(pt) < 10:
                continue
            dedup_key = pt[:24].lower()
            if dedup_key in seen_points:
                continue
            seen_points.add(dedup_key)
            key_points.append(pt)
            if len(key_points) >= 5:
                break

    community_summary = ""
    reply_highlights: list[dict[str, str]] = []
    if has_comments:
        community_summary = _clean_plain_prose(
            raw_ai.get("community_summary"),
            max_chars=240,
            allow_newlines=False,
        )
        if isinstance(raw_ai.get("reply_highlights"), list):
            for entry in raw_ai["reply_highlights"]:
                if not isinstance(entry, dict):
                    continue
                point = _clean_plain_prose(entry.get("point"), max_chars=120, allow_newlines=False)
                if len(point) < 12 or is_trivial_comment(point):
                    continue
                author = _clean_plain_prose(entry.get("author"), max_chars=40, allow_newlines=False).lstrip("@")
                reply_highlights.append({"author": author or "社区网友", "point": point})
                if len(reply_highlights) >= 4:
                    break

    if not overview and not key_points and not community_summary and not reply_highlights:
        return None

    return {
        "source_fidelity": fidelity,
        "overview": overview,
        "key_points": key_points,
        "community_summary": community_summary,
        "reply_highlights": reply_highlights,
    }
