"""Three-track weekly People signal harvester & deliverable heartbeat probes.

Track A: Product, open-source & verified-revenue signals from Octopus (`octp_raw_item_observations`)
Track B: Curated Chinese & global creator podcast Show Notes / indie retrospective RSS feeds
Track C: Active roster deliverable HTTPS & domain integrity heartbeat probe
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import ipaddress
import re
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET

from stages.people_agents.schema import clean_public_https_url, is_https_url

USER_AGENT = "AmazingIndex-PeopleVerifier/1.0 (+https://www.amazingindex.com/people)"

# Octopus scrapers carrying individual human founder / indie maker signals.
# Raw GitHub Trending/Search (`github*` / `code_host`) and generic corporate news RSS
# are intentionally excluded so corporate org repos never masquerade as human people.
PEOPLE_OCTOPUS_SOURCES: tuple[str, ...] = (
    "trustmrr",
    "show_hn",
    "community_v2ex",
    "community_linuxdo",
    "product_hunt",
    "microlaunch",
    "uneed",
    "devhunt",
)

# Curated first-party creator & indie retrospective RSS feeds (HTTPS-only)
CURATED_PEOPLE_RSS_FEEDS: tuple[tuple[str, str], ...] = (
    ("sspai_matrix", "https://sspai.com/feed"),
    ("webworker_podcast", "https://feed.xyzfm.space/rv449dl9kqka"),
    ("they_got_acquired", "https://theygotacquired.com/feed/"),
)

SCAM_OR_PARKED_RE = re.compile(
    r"domain\s+is\s+for\s+sale|buy\s+this\s+domain|sedoparking|afternic|dan\.com|"
    r"hugedomains|澳门新葡京|博彩|棋牌|真人荷官|色情|赌城|online\s+casino|sports\s+betting",
    re.I,
)


def _is_public_hostname(hostname: str) -> bool:
    clean = (hostname or "").strip().lower().rstrip(".")
    if not clean or clean in ("localhost", "localhost.localdomain") or clean.endswith((".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(clean)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(clean, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        except ValueError:
            return False
    return True


class _SafeHttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_https_url(newurl):
            raise ValueError("Blocked non-HTTPS redirect")
        host = urlsplit(newurl).hostname or ""
        if not _is_public_hostname(host):
            raise ValueError("Blocked private-network redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class DeliverableProbeResult:
    url: str
    reachable: bool
    status_code: int
    hijacked_or_parked: bool
    snippet: str = ""
    error: str = ""


def _extract_readable_html_snippet(body: str) -> str:
    """Extracts <title>, meta description, and visible body prose while stripping scripts/styles."""
    parts: list[str] = []
    title_m = re.search(r"<title[^>]*>([\s\S]*?)</title>", body[:40_000], re.I)
    if title_m:
        t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", title_m.group(1))).strip()
        if t:
            parts.append(t)
    for meta_m in re.finditer(
        r'<meta[^>]+(?:name|property)=["\'](?:description|og:description|twitter:description)["\'][^>]+content=["\']([^"\']+)["\']',
        body[:60_000],
        re.I,
    ):
        desc = re.sub(r"\s+", " ", meta_m.group(1)).strip()
        if desc and desc not in parts:
            parts.append(desc)

    stripped = re.sub(r"<(?:script|style|noscript|svg|head)[\s\S]*?</(?:script|style|noscript|svg|head)>", " ", body[:120_000], flags=re.I)
    stripped = re.sub(r"<[^>]+>", " ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if stripped:
        parts.append(stripped[:900])
    return " · ".join(parts)[:1200]


def probe_deliverable_health(url: str, *, timeout: float = 10.0) -> DeliverableProbeResult:
    """Safely probes a person's primary deliverable URL for liveness and domain hijacking/parking."""
    if not is_https_url(url):
        return DeliverableProbeResult(url=url, reachable=False, status_code=0, hijacked_or_parked=False, error="non_https")
    host = urlsplit(url).hostname or ""
    if not _is_public_hostname(host):
        return DeliverableProbeResult(url=url, reachable=False, status_code=0, hijacked_or_parked=False, error="untrusted_host")

    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"})
    try:
        with build_opener(_SafeHttpsRedirect()).open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200) or 200
            raw = resp.read(250_000)
            body = raw.decode("utf-8", errors="ignore")
            hijacked = bool(SCAM_OR_PARKED_RE.search(body[:40_000]))
            clean_snippet = _extract_readable_html_snippet(body)
            return DeliverableProbeResult(
                url=url,
                reachable=200 <= code < 400 and not hijacked,
                status_code=code,
                hijacked_or_parked=hijacked,
                snippet=clean_snippet,
            )
    except HTTPError as exc:
        return DeliverableProbeResult(
            url=url,
            reachable=False,
            status_code=exc.code,
            hijacked_or_parked=False,
            error=f"http_{exc.code}",
        )
    except (URLError, ValueError, OSError) as exc:
        return DeliverableProbeResult(
            url=url,
            reachable=False,
            status_code=0,
            hijacked_or_parked=False,
            error=type(exc).__name__,
        )


def load_octopus_people_signals(sb: Any, reference_day: date, *, lookback_days: int = 7, limit: int = 400) -> list[dict[str, Any]]:
    """Reads recent builder/creator observations from Consolidated Supabase `octp_raw_item_observations`."""
    if sb is None:
        return []
    since = str(reference_day - timedelta(days=lookback_days))
    until = str(reference_day)
    rows: list[dict[str, Any]] = []
    try:
        query = (
            sb.table("octp_raw_item_observations")
            .select("id,source_type,sub_source_type,title,url,content,context_content,metrics,extra,author_id,author_url,snapshot_date")
            .gte("snapshot_date", since)
            .lte("snapshot_date", until)
            .order("snapshot_date", desc=True)
            .limit(limit)
        )
        data = query.execute().data or []
        for r in data:
            sub = str(r.get("sub_source_type") or "").strip().lower()
            src = str(r.get("source_type") or "").strip().lower()
            if src == "code_host" or sub.startswith("github"):
                continue
            if any(sub == token or sub.startswith(f"{token}_") for token in PEOPLE_OCTOPUS_SOURCES):
                rows.append(r)
    except Exception as exc:
        print(f"::warning::读取 Octopus 近期人物线索失败 ({type(exc).__name__})")
    return rows


def parse_rss_items(xml_text: str, channel_tag: str, *, max_items: int = 25) -> list[dict[str, Any]]:
    """Parses RSS 2.0 / Atom XML safely without external entity expansion."""
    if not xml_text or "<!ENTITY" in xml_text.upper():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    items: list[dict[str, Any]] = []
    # RSS 2.0 <item>
    for item in root.findall(".//item")[:max_items]:
        title = (item.findtext("title") or "").strip()
        link = clean_public_https_url(item.findtext("link") or "")
        desc = (item.findtext("description") or "").strip()
        author = (item.findtext("author") or "").strip()
        if title and is_https_url(link):
            clean_desc = re.sub(r"<[^>]+>", " ", desc)
            clean_desc = re.sub(r"\s+", " ", clean_desc).strip()[:3000]
            items.append(
                {
                    "sub_source_type": channel_tag,
                    "title": title,
                    "url": link,
                    "content": clean_desc,
                    "author_id": author,
                    "author_url": "",
                    "metrics": {},
                    "extra": {"source_tag": channel_tag},
                }
            )
    # Atom <entry>
    atom_ns = "{http://www.w3.org/2005/Atom}"
    for entry in root.findall(f".//{atom_ns}entry")[:max_items]:
        title = (entry.findtext(f"{atom_ns}title") or "").strip()
        link_el = entry.find(f"{atom_ns}link")
        link = clean_public_https_url((link_el.attrib.get("href") if link_el is not None else "") or "")
        summary = (entry.findtext(f"{atom_ns}summary") or entry.findtext(f"{atom_ns}content") or "").strip()
        author_el = entry.find(f"{atom_ns}author/{atom_ns}name")
        author = (author_el.text if author_el is not None and author_el.text else "").strip()
        if title and is_https_url(link):
            clean_desc = re.sub(r"<[^>]+>", " ", summary)
            clean_desc = re.sub(r"\s+", " ", clean_desc).strip()[:3000]
            items.append(
                {
                    "sub_source_type": channel_tag,
                    "title": title,
                    "url": link,
                    "content": clean_desc,
                    "author_id": author,
                    "author_url": "",
                    "metrics": {},
                    "extra": {"source_tag": channel_tag},
                }
            )
    return items


def fetch_curated_creator_rss(
    feeds: tuple[tuple[str, str], ...] = CURATED_PEOPLE_RSS_FEEDS,
    *,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for tag, feed_url in feeds:
        if not is_https_url(feed_url):
            continue
        host = urlsplit(feed_url).hostname or ""
        if not _is_public_hostname(host):
            continue
        req = Request(feed_url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml,application/atom+xml,application/xml,text/xml;q=0.9"})
        try:
            with build_opener(_SafeHttpsRedirect()).open(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) == 200:
                    xml_text = resp.read(1_500_000).decode("utf-8", errors="ignore")
                    collected.extend(parse_rss_items(xml_text, tag))
        except Exception:
            continue
    return collected
