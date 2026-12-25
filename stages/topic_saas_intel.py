"""GitHub repository metadata completion and Stage 3 external commercial intelligence probes
(Official Cloud/Pricing probe + Mainland China market & giant competitor probe).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import ipaddress
import os
import re
from urllib.parse import urljoin, urlsplit

import requests

from stages.topic_saas_rules import count_code_files, parse_github_repo

_DEFAULT_UA = "Mozilla/5.0 (compatible; AmazingIndexTopicBot/1.0; +https://www.amazingindex.com)"
_SKIPPED_OFFICIAL_HOSTS = frozenset({
    "github.com",
    "www.github.com",
    "gist.github.com",
    "raw.githubusercontent.com",
    "pypi.org",
    "npmjs.com",
    "www.npmjs.com",
    "crates.io",
    "pkg.go.dev",
    "hub.docker.com",
    "arxiv.org",
})

_PRICING_ANCHOR_RE = re.compile(
    r"(pricing|price|\$\s*\d+|usd|/\s*mo(?:nth)?|/\s*user|billing|enterprise|cloud|"
    r"self[- ]host|free\s+tier|credits?|stripe|slack|oauth|sso|订阅|定价|企业版|私有化|飞书|企微|支付宝|微信支付)",
    re.IGNORECASE,
)

_PRICING_LINK_RE = re.compile(r"/(pricing|plans|cloud|enterprise|billing)(?:/|$|\?)", re.IGNORECASE)


class _VisibleHtmlExtractor(HTMLParser):
    """Dependency-free HTML text & pricing-link extractor."""

    _IGNORED_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "iframe"})

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self._ignore_depth = 0
        self.chunks: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in self._IGNORED_TAGS:
            self._ignore_depth += 1
            return
        if lower == "a":
            for k, v in attrs:
                if k.lower() == "href" and v:
                    resolved = urljoin(self._base_url, v.strip())
                    if is_safe_public_https_url(resolved):
                        self.links.append(resolved)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._IGNORED_TAGS and self._ignore_depth > 0:
            self._ignore_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._ignore_depth == 0:
            cleaned = " ".join(data.split())
            if cleaned:
                self.chunks.append(cleaned)


def is_safe_public_https_url(url: str) -> bool:
    """Guard outbound probes against non-HTTPS, credentials, localhost, and private IP literals."""
    raw = (url or "").strip()
    if not raw or len(raw) > 512:
        return False
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower().strip(".")
    if host in ("localhost", "0.0.0.0") or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        if "." not in host:
            return False
    return True


def extract_visible_html_text(html_body: str, base_url: str) -> tuple[str, list[str]]:
    parser = _VisibleHtmlExtractor(base_url)
    try:
        parser.feed(html_body or "")
    except Exception:
        pass
    text = re.sub(r"\s{2,}", " ", " ".join(parser.chunks)).strip()
    dedup_links = list(dict.fromkeys(parser.links))
    return text, dedup_links


def extract_pricing_snippets(text: str, *, max_chars: int = 1800) -> str:
    """Keep dense commercial/pricing paragraphs instead of site header boilerplate."""
    if not text:
        return ""
    matches = [m.start() for m in _PRICING_ANCHOR_RE.finditer(text)]
    if not matches:
        return text[:max_chars]
    windows: list[tuple[int, int]] = []
    for pos in matches:
        start = max(0, pos - 90)
        end = min(len(text), pos + 360)
        if windows and start <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))
        if len(windows) >= 4:
            break
    joined = " … ".join(text[a:b] for a, b in windows)
    return joined[:max_chars]


def _github_headers(token: str, *, raw: bool = False) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
        "User-Agent": _DEFAULT_UA,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def resolve_github_token() -> str:
    return (
        os.environ.get("GITHUB_TOKEN", "").strip()
        or os.environ.get("GH_PAT", "").strip()
        or os.environ.get("GH_MODELS_TOKEN", "").strip()
    )


def enrich_github_snapshot(
    obs: dict,
    *,
    snapshot_date: str,
    fetch_github_api: bool = True,
    github_token: str | None = None,
    session: requests.Session | None = None,
) -> dict | None:
    """Merge an Octopus observation into a standardized repo_snapshots dict, optionally
    completing license, homepage, size, archive status, and file tree via GitHub REST API.
    """
    parsed = parse_github_repo(str(obs.get("url") or "")) or parse_github_repo(str(obs.get("title") or ""))
    if not parsed:
        return None
    owner, repo = parsed
    full_name = f"{owner}/{repo}"
    repo_key = full_name.lower()

    extra = obs.get("extra") if isinstance(obs.get("extra"), dict) else {}
    metrics = obs.get("metrics") if isinstance(obs.get("metrics"), dict) else {}

    description = str(extra.get("description") or obs.get("content") or "").strip()
    if description.startswith("主要语言："):
        parts = description.split("\n\n", 1)
        description = parts[1][:400].strip() if len(parts) > 1 else ""
    description = description[:600]

    readme_excerpt = str(obs.get("readme") or extra.get("readme_excerpt") or "").strip()
    if not readme_excerpt and obs.get("content"):
        readme_excerpt = str(obs.get("content"))[:8000]

    topics = [str(t).strip() for t in (extra.get("topics") or []) if str(t).strip()]
    related_repos = obs.get("related_repositories") if isinstance(obs.get("related_repositories"), list) else []
    sub_source = str(obs.get("sub_source_type") or "github").strip()

    snapshot: dict = {
        "repo_key": repo_key,
        "repo_full_name": full_name,
        "html_url": f"https://github.com/{full_name}",
        "homepage_url": str(extra.get("homepage") or extra.get("homepage_url") or "").strip(),
        "description": description,
        "topics": topics,
        "license_spdx": str(extra.get("license_spdx") or extra.get("license") or "").strip(),
        "primary_language": str(extra.get("language") or "").strip(),
        "repo_size_kb": int(extra.get("size_kb") or extra.get("size") or 0),
        "stars_count": int(metrics.get("stars") or extra.get("stars") or 0),
        "stars_delta_24h": int(metrics.get("stars_today") or metrics.get("stars_delta_24h") or 0),
        "forks_count": int(metrics.get("forks") or 0),
        "open_issues_count": int(metrics.get("open_issues") or 0),
        "is_archived": bool(extra.get("archived", False)),
        "is_fork": bool(extra.get("fork", False)),
        "pushed_at": extra.get("pushed_at") or obs.get("source_published_date"),
        "file_tree_summary": extra.get("file_tree_summary") if isinstance(extra.get("file_tree_summary"), list) else [],
        "code_file_count": int(extra.get("code_file_count") or 0),
        "tree_checked": bool(extra.get("tree_checked", False)),
        "readme_excerpt": readme_excerpt[:8000],
        "related_repositories": related_repos[:8],
        "source_channels": [sub_source] if sub_source else [],
        "octopus_web_search": obs.get("web_search") if isinstance(obs.get("web_search"), dict) else {},
        "last_snapshot_date": snapshot_date,
    }

    if not fetch_github_api:
        return snapshot

    token = resolve_github_token() if github_token is None else github_token
    http = session or requests.Session()

    try:
        meta_resp = http.get(
            f"https://api.github.com/repos/{full_name}",
            headers=_github_headers(token),
            timeout=10,
        )
        if meta_resp.status_code == 200:
            meta = meta_resp.json()
            snapshot["repo_full_name"] = meta.get("full_name") or full_name
            snapshot["repo_key"] = snapshot["repo_full_name"].lower()
            snapshot["html_url"] = meta.get("html_url") or snapshot["html_url"]
            snapshot["homepage_url"] = str(meta.get("homepage") or snapshot["homepage_url"] or "").strip()
            snapshot["description"] = str(meta.get("description") or snapshot["description"] or "").strip()[:600]
            if meta.get("topics"):
                snapshot["topics"] = [str(t) for t in meta["topics"][:15]]
            lic = meta.get("license") or {}
            if isinstance(lic, dict) and lic.get("spdx_id"):
                snapshot["license_spdx"] = str(lic["spdx_id"])
            snapshot["primary_language"] = str(meta.get("language") or snapshot["primary_language"] or "")
            snapshot["repo_size_kb"] = max(0, int(meta.get("size") or snapshot["repo_size_kb"] or 0))
            snapshot["stars_count"] = max(snapshot["stars_count"], int(meta.get("stargazers_count") or 0))
            snapshot["forks_count"] = max(snapshot["forks_count"], int(meta.get("forks_count") or 0))
            snapshot["open_issues_count"] = int(meta.get("open_issues_count") or snapshot["open_issues_count"] or 0)
            snapshot["is_archived"] = bool(meta.get("archived", False))
            snapshot["is_fork"] = bool(meta.get("fork", False))
            if meta.get("pushed_at"):
                snapshot["pushed_at"] = meta["pushed_at"]

            default_branch = meta.get("default_branch") or "HEAD"
            tree_resp = http.get(
                f"https://api.github.com/repos/{full_name}/git/trees/{default_branch}",
                params={"recursive": "1"},
                headers=_github_headers(token),
                timeout=10,
            )
            if tree_resp.status_code == 200:
                tree_items = tree_resp.json().get("tree") or []
                blob_paths = [
                    str(node.get("path") or "")
                    for node in tree_items
                    if node.get("type") == "blob" and node.get("path")
                ]
                snapshot["tree_checked"] = True
                snapshot["code_file_count"] = count_code_files(blob_paths)
                shallow_paths = [p for p in blob_paths if p.count("/") <= 2][:60]
                snapshot["file_tree_summary"] = shallow_paths

            if not snapshot["readme_excerpt"]:
                rm_resp = http.get(
                    f"https://api.github.com/repos/{full_name}/readme",
                    headers=_github_headers(token, raw=True),
                    timeout=10,
                )
                if rm_resp.status_code == 200 and rm_resp.text:
                    snapshot["readme_excerpt"] = rm_resp.text[:8000]
    except Exception as exc:
        print(f"  ⚠️ GitHub API 元数据补齐降级 [{full_name}]: {type(exc).__name__}")

    return snapshot


def _probe_official_site(url: str, session: requests.Session) -> dict:
    candidate = (url or "").strip()
    if not is_safe_public_https_url(candidate):
        return {"probed_url": "", "reachable": False, "pricing_url": "", "excerpt": ""}

    host = (urlsplit(candidate).hostname or "").lower()
    if host in _SKIPPED_OFFICIAL_HOSTS or host.endswith(".github.io"):
        return {"probed_url": candidate, "reachable": False, "pricing_url": "", "excerpt": ""}

    headers = {"User-Agent": _DEFAULT_UA, "Accept": "text/html,application/xhtml+xml"}
    try:
        resp = session.get(candidate, headers=headers, timeout=8, allow_redirects=True)
        if not is_safe_public_https_url(resp.url) or resp.status_code >= 400:
            return {"probed_url": candidate, "reachable": False, "pricing_url": "", "excerpt": ""}
        home_text, links = extract_visible_html_text(resp.text[:250000], resp.url)
    except Exception:
        return {"probed_url": candidate, "reachable": False, "pricing_url": "", "excerpt": ""}

    base_host = (urlsplit(resp.url).hostname or "").lower()
    pricing_candidates = [
        lk for lk in links
        if (urlsplit(lk).hostname or "").lower() == base_host and _PRICING_LINK_RE.search(lk)
    ]
    if not pricing_candidates:
        guessed = urljoin(resp.url.rstrip("/") + "/", "pricing")
        if is_safe_public_https_url(guessed):
            pricing_candidates.append(guessed)

    pricing_url = ""
    pricing_text = ""
    for p_url in pricing_candidates[:1]:
        try:
            p_resp = session.get(p_url, headers=headers, timeout=7, allow_redirects=True)
            if p_resp.status_code == 200 and is_safe_public_https_url(p_resp.url):
                p_body, _ = extract_visible_html_text(p_resp.text[:250000], p_resp.url)
                if len(p_body) > 120:
                    pricing_url = p_resp.url
                    pricing_text = extract_pricing_snippets(p_body, max_chars=1600)
        except Exception:
            pass

    combined = "\n".join(
        part for part in [
            f"[官网首页 {resp.url}] {extract_pricing_snippets(home_text, max_chars=1000)}" if home_text else "",
            f"[官方定价/云服务页 {pricing_url}] {pricing_text}" if pricing_text else "",
        ]
        if part
    )
    return {
        "probed_url": resp.url,
        "reachable": True,
        "pricing_url": pricing_url,
        "excerpt": combined[:2600],
    }


def _search_tavily(query: str, api_key: str, session: requests.Session) -> list[dict]:
    if not api_key or not query.strip():
        return []
    try:
        resp = session.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"query": query.strip(), "max_results": 4, "search_depth": "basic"},
            timeout=10,
        )
        if resp.status_code != 200:
            return []
        results = resp.json().get("results") or []
        return [
            {
                "title": str(r.get("title") or "")[:140],
                "url": str(r.get("url") or ""),
                "snippet": str(r.get("content") or "")[:320],
            }
            for r in results[:4]
            if isinstance(r, dict) and r.get("url")
        ]
    except Exception:
        return []


def probe_external_commercial_intel(
    snapshot: dict,
    triage_hints: dict,
    *,
    tavily_api_key: str | None = None,
    enable_network: bool = True,
) -> dict:
    """Stage 3: Concurrent external commercial evidence collection (Official Cloud + China Market)."""
    official_url = str(triage_hints.get("official_website") or snapshot.get("homepage_url") or "").strip()
    cn_queries = [
        str(q).strip()
        for q in (triage_hints.get("cn_search_queries") or [])
        if str(q).strip()
    ][:2]
    if not cn_queries:
        repo_short = str(snapshot.get("repo_full_name") or "").split("/")[-1]
        cn_queries = [f"{repo_short} 国内平替 SaaS 飞书 企微"]

    if not enable_network:
        return {
            "official_probe": {"probed_url": official_url, "reachable": False, "pricing_url": "", "excerpt": ""},
            "china_search_provider": "disabled",
            "china_search_results": [],
        }

    resolved_tavily = os.environ.get("TAVILY_API_KEY", "").strip() if tavily_api_key is None else tavily_api_key
    session = requests.Session()

    with ThreadPoolExecutor(max_workers=3) as pool:
        official_future = pool.submit(_probe_official_site, official_url, session)
        search_futures = [
            pool.submit(_search_tavily, q, resolved_tavily, session)
            for q in cn_queries
            if resolved_tavily
        ]
        official_probe = official_future.result()
        cn_results: list[dict] = []
        seen_urls: set[str] = set()
        for fut in search_futures:
            for item in fut.result():
                if item["url"] not in seen_urls:
                    seen_urls.add(item["url"])
                    cn_results.append(item)

    provider = "tavily" if resolved_tavily else "unavailable"
    if not cn_results and isinstance(snapshot.get("octopus_web_search"), dict):
        octp_res = snapshot["octopus_web_search"].get("results") or []
        if octp_res:
            provider = "octopus_context"
            cn_results = [
                {
                    "title": str(r.get("title") or "")[:140],
                    "url": str(r.get("url") or ""),
                    "snippet": str(r.get("content") or "")[:320],
                }
                for r in octp_res[:4]
                if isinstance(r, dict)
            ]

    return {
        "official_probe": official_probe,
        "china_search_provider": provider,
        "china_search_results": cn_results[:6],
    }
