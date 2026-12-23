"""Deterministic pre-LLM content hygiene gates derived from production failure cases."""

from __future__ import annotations

from datetime import date, datetime
import re
from urllib.parse import unquote, urlsplit, urlunsplit

_URL_DATE_YMD_RE = re.compile(r"/(20\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])(?:/|$|-)")
_URL_YEAR_RE = re.compile(r"/(20(?:1\d|2[0-9]))/")
_WHITESPACE_RUN_RE = re.compile(r"(?:\s|%20)+", re.IGNORECASE)
_PAYWALL_DOMAINS = {"www.theverge.com", "theverge.com"}
_YOUTUBE_DOMAINS = {"www.youtube.com", "youtube.com", "youtu.be", "m.youtube.com"}


def sanitize_candidate_url(raw_url: str) -> str | None:
    """Repair embedded newline/whitespace artifacts between host and path, or reject invalid HTTP(S) URLs."""
    if not isinstance(raw_url, str):
        return None
    candidate = raw_url.strip()
    if not candidate:
        return None

    # Fix scraper artifacts like "https://deepmind.google\n   /blog/foo" or "https://deepmind.google%20%20/blog/foo"
    candidate = re.sub(r"^(https?://[^\s/%]+)(?:\s|%20)+(/.*)$", r"\1\2", candidate, flags=re.IGNORECASE)
    candidate = re.sub(r"[\r\n\t]+", "", candidate).strip()

    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None

    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    if any(ch.isspace() for ch in parts.netloc) or "%20" in parts.netloc.lower():
        return None

    clean_path = _WHITESPACE_RUN_RE.sub("-", parts.path.strip()) if "\n" in raw_url else parts.path
    if not clean_path.startswith("/") and clean_path:
        clean_path = "/" + clean_path
    return urlunsplit((parts.scheme.lower(), parts.netloc, clean_path, parts.query, ""))


def _parse_iso_date(value: str | None) -> date | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    for candidate in (text[:10], text):
        try:
            return date.fromisoformat(candidate[:10])
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            pass
    return None


def _extract_url_date(url: str) -> tuple[date | None, int | None]:
    decoded = unquote(url)
    m = _URL_DATE_YMD_RE.search(decoded)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), None
        except ValueError:
            pass
    ym = _URL_YEAR_RE.search(decoded)
    if ym:
        return None, int(ym.group(1))
    return None, None


def _extract_github_stars(item: dict) -> int | None:
    for container in (item, item.get("extra") or {}, item.get("context_content") or {}):
        if not isinstance(container, dict):
            continue
        for key in ("github_stars", "stars", "stargazers_count"):
            val = container.get(key)
            if isinstance(val, (int, float)):
                return int(val)
    return None


def evaluate_content_hygiene(
    item: dict,
    *,
    reference_date: str,
    max_age_days: int = 7,
    min_hn_github_stars: int = 50,
) -> tuple[bool, str]:
    """
    Returns (passed, reason).
    Deterministic pre-filter before expensive LLM enrichment/ranking.
    """
    ref = _parse_iso_date(reference_date)
    if ref is None:
        raise ValueError(f"Invalid reference_date: {reference_date!r}")

    clean_url = sanitize_candidate_url(item.get("original_url", ""))
    if not clean_url:
        return False, "invalid_url"

    parts = urlsplit(clean_url)
    host = (parts.hostname or "").lower()

    # 1. Stale date check (explicit published_at or date encoded in URL)
    pub_date = _parse_iso_date(item.get("published_at") or (item.get("extra") or {}).get("published_at"))
    url_date, url_year = _extract_url_date(clean_url)
    effective_date = pub_date or url_date
    if effective_date is not None and (ref - effective_date).days > max_age_days:
        return False, f"stale_date:{effective_date.isoformat()}"
    if effective_date is None and url_year is not None and url_year < ref.year:
        return False, f"stale_year:{url_year}"

    # 2. Low-star GitHub repositories surfaced from HackerNews
    source_name = (item.get("source_name") or "").strip().lower()
    path_segments = [seg for seg in parts.path.split("/") if seg]
    if source_name in ("hackernews", "hn", "show_hn") and host in ("github.com", "www.github.com") and len(path_segments) >= 2:
        stars = _extract_github_stars(item)
        if stars is not None and stars < min_hn_github_stars:
            return False, f"low_star_hn_repo:{stars}"

    # 3. Bare YouTube video without substantive text/transcript
    body = (item.get("content") or item.get("summary") or "").strip()
    if host in _YOUTUBE_DOMAINS and len(body) < 120:
        return False, "bare_video_without_context"

    # 4. Hard-paywalled stub articles
    is_paywalled = bool((item.get("extra") or {}).get("paywalled") or item.get("paywalled"))
    if is_paywalled or (host in _PAYWALL_DOMAINS and len(body) < 200):
        return False, f"paywalled_stub:{host}"

    return True, "ok"
