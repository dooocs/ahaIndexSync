# enrichers/_utils.py
"""enricher 共享的小工具：GitHub URL 解析。"""

from __future__ import annotations

import re

_GITHUB_REPO_RE = re.compile(
    r"https?://(?:www\.)?github\.com/([A-Za-z0-9][\w.-]*)/([A-Za-z0-9][\w.-]*)",
    re.IGNORECASE,
)

# GitHub 保留路径，这些不是 user/repo
_GITHUB_RESERVED = {
    "orgs", "settings", "marketplace", "pricing", "features", "explore",
    "topics", "trending", "collections", "events", "notifications",
    "about", "sponsors", "enterprise", "customer-stories", "team", "security",
    "login", "join", "new", "issues", "pulls", "codespaces",
}


def _clean_repo(repo: str) -> str:
    """清理 repo 名末尾的 .git / 斜线。注意必须用 removesuffix 而不是 rstrip！
    rstrip(".git") 会把末尾任意属于 {'.','g','i','t'} 的字符全部吃掉，
    导致 claude-context → claude-contex 这种诡异 bug。"""
    repo = repo.rstrip("/")
    if repo.endswith(".git"):
        repo = repo[:-4]
    return repo


def parse_github_repo(url: str) -> tuple[str, str] | None:
    """从 URL 解析 (owner, repo)，非 GitHub 或无效返回 None。"""
    if not url:
        return None
    m = _GITHUB_REPO_RE.match(url.strip())
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    if owner.lower() in _GITHUB_RESERVED:
        return None
    repo = _clean_repo(repo)
    if not repo or repo.startswith("."):
        return None
    return owner, repo


def primary_github_repo_for_item(item: dict) -> tuple[str, str] | None:
    """若 item 本身就是 GitHub repo，返回其 (owner, repo)。"""
    if item.get("content_type") != "repo":
        url = item.get("original_url", "")
        parsed = parse_github_repo(url)
        if not parsed:
            return None
        return parsed

    extra = item.get("extra") or {}
    if isinstance(extra, dict):
        full = extra.get("repo_full_name") or extra.get("full_name")
        if full and "/" in full:
            owner, repo = full.split("/", 1)
            return owner, repo

    return parse_github_repo(item.get("original_url", ""))


_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_PICTURE_BLOCK_RE = re.compile(r"<picture\b[^>]*>[\s\S]*?</picture>", re.IGNORECASE)
_HTML_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_EMPTY_ANCHOR_RE = re.compile(r"<a\b[^>]*>\s*</a>", re.IGNORECASE)
_LAYOUT_TAG_RE = re.compile(r"</?(?:div|p|center|span|br|hr|sub|sup|kbd|details|summary|section|header|footer)\b[^>]*>", re.IGNORECASE)
_MD_LINKED_IMG_RE = re.compile(r"\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)")
_MD_BADGE_IMG_RE = re.compile(
    r"!\[[^\]]*\]\((?:https?:)?//[^)]*(?:shields\.io|badgen\.net|badge\.fury\.io|codecov\.io|coveralls\.io|"
    r"star-history\.com|pepy\.tech|travis-ci\.|circleci\.com|sonarcloud\.io|snyk\.io|badge\.svg|"
    r"actions/workflows/[^)]+/badge)[^)]*\)",
    re.IGNORECASE,
)
_TOP_COMMENTS_SPLIT_RE = re.compile(r"\n{1,3}(?:Top comments:\s*\n|【热门讨论】\s*\n?)")


def split_body_and_comments(raw_body: str | None) -> tuple[str, str]:
    """拆分 sync_prepare_daily_input 拼接在 raw_body 尾部的 Top comments 区块。"""
    text = (raw_body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return "", ""
    parts = _TOP_COMMENTS_SPLIT_RE.split(text, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return text, ""


def clean_body_for_llm(text: str | None, max_chars: int = 3500) -> str:
    """剥离 GitHub README / HTML 顶部的徽章墙与空布局标签，保留真正的技术正文与代码参数。"""
    if not text:
        return ""
    if max_chars > 0 and len(text) > max_chars * 8:
        text = text[: max_chars * 8]
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _HTML_COMMENT_RE.sub("", cleaned)
    cleaned = _PICTURE_BLOCK_RE.sub("", cleaned)
    cleaned = _MD_LINKED_IMG_RE.sub("", cleaned)
    cleaned = _MD_BADGE_IMG_RE.sub("", cleaned)
    cleaned = _HTML_IMG_TAG_RE.sub("", cleaned)
    cleaned = _EMPTY_ANCHOR_RE.sub("", cleaned)
    cleaned = _LAYOUT_TAG_RE.sub("\n", cleaned)

    lines: list[str] = []
    for raw_line in cleaned.split("\n"):
        stripped = raw_line.strip()
        # 丢弃仅剩分隔符或孤立徽章残片的空行
        if stripped and re.fullmatch(r"[\|\s·•\-_=]+", stripped) and not stripped.startswith("---"):
            continue
        lines.append(raw_line.rstrip())

    normalized = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if max_chars > 0 and len(normalized) > max_chars:
        return normalized[:max_chars].rstrip()
    return normalized

