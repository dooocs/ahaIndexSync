"""Dedicated processing stage for 今日新东西 (brand-new concept / product / repository detection & search-footprint verification)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from enrichers._utils import clean_body_for_llm, split_body_and_comments
from pipeline.config_loader import DEEPSEEK_BASE_URL, DEFAULT_FAST_MODEL, PipelineConfig, PromptConfig
from stages.novelty_rules import (
    DEFAULT_NOVELTY_EXTRACT_PROMPT_TEMPLATE,
    DEFAULT_NOVELTY_VERIFY_PROMPT_TEMPLATE,
    check_novelty_eligibility,
    classify_search_footprint,
    evaluate_repo_freshness,
    extract_github_owner_repo,
    extract_novelty_candidate_heuristic,
    sanitize_extracted_candidate,
    sanitize_novelty_assessment,
)

SearchFn = Callable[[str, int], list[dict[str, Any]] | None]
RepoMetaFn = Callable[[str, str], dict[str, Any] | None]
LlmFn = Callable[[str, PromptConfig], Any]

_LAUNCH_PRIORITY_SOURCES = frozenset({
    "github search",
    "show hn",
    "product hunt",
    "producthunt",
    "devhunt",
    "microlaunch",
    "uneed",
    "trustmrr",
    "v2ex",
    "linux do",
    "linux.do",
    "github trending",
    "hackernews",
})


def _parse_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


_TAVILY_QUOTA_TRIPPED = False


def tavily_search(query: str, max_results: int = 8, *, api_key: str | None = None, timeout: float = 12.0) -> list[dict[str, Any]] | None:
    """Query Tavily Search API. Trips circuit breaker on HTTP 429/432 quota exhaustion and returns None on errors."""
    global _TAVILY_QUOTA_TRIPPED
    if _TAVILY_QUOTA_TRIPPED and api_key is None:
        return None
    key = (api_key if api_key is not None else os.getenv("TAVILY_API_KEY", "")).strip()
    if not key:
        return None
    payload = json.dumps({
        "query": query,
        "max_results": max_results,
        "search_depth": "basic",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=payload,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "ahaIndexSync-novelty-detector/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
            results = body.get("results")
            return results if isinstance(results, list) else None
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 402, 429, 432, 433) and api_key is None:
            if not _TAVILY_QUOTA_TRIPPED:
                _TAVILY_QUOTA_TRIPPED = True
                print(
                    f"  ⚠️ [novelty] Tavily 配额受限 (HTTP {exc.code})，自动熔断并切换至公开技术索引 (HN Algolia + GitHub Search) 反查"
                )
            return None
        print(f"  ⚠️ [novelty] Tavily 搜索失败 query={query!r}: HTTPError {exc.code}")
        return None
    except Exception as exc:
        print(f"  ⚠️ [novelty] Tavily 搜索失败 query={query!r}: {type(exc).__name__}: {exc}")
        return None


def public_tech_footprint_search(
    query: str,
    max_results: int = 8,
    *,
    github_token: str | None = None,
    timeout: float = 10.0,
) -> list[dict[str, Any]] | None:
    """
    Zero-key / quota-resilient historical footprint probe combining HackerNews Algolia (18+ yrs of tech discussions)
    and GitHub Repository Search (with exact created_at timestamps). Returns None ONLY if both endpoints fail.
    """
    clean_q = query.strip()
    if not clean_q:
        return []

    combined: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    ok_sources = 0

    # 1. HackerNews Algolia Search API (stories + Show HN + technical posts)
    hn_params = urllib.parse.urlencode({"query": clean_q, "hitsPerPage": max(4, max_results)})
    hn_req = urllib.request.Request(
        f"https://hn.algolia.com/api/v1/search?{hn_params}",
        headers={"Accept": "application/json", "User-Agent": "ahaIndexSync-novelty-detector/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(hn_req, timeout=timeout) as resp:
            if resp.status == 200:
                ok_sources += 1
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                for hit in body.get("hits") or []:
                    if not isinstance(hit, dict):
                        continue
                    oid = str(hit.get("objectID") or "").strip()
                    hit_url = str(hit.get("url") or (f"https://news.ycombinator.com/item?id={oid}" if oid else "")).strip()
                    if not hit_url or hit_url in seen_urls:
                        continue
                    seen_urls.add(hit_url)
                    combined.append({
                        "title": str(hit.get("title") or hit.get("story_title") or ""),
                        "url": hit_url,
                        "published_date": hit.get("created_at"),
                        "content": str(hit.get("story_text") or hit.get("comment_text") or hit.get("title") or ""),
                    })
    except Exception:
        pass

    # 2. GitHub Repository Search API (exact created_at timestamps for repos & tools)
    tok = (
        github_token
        if github_token is not None
        else (os.getenv("GH_MODELS_TOKEN") or os.getenv("GITHUB_TOKEN") or "")
    ).strip()
    gh_headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ahaIndexSync-novelty-detector/1.0",
    }
    if tok:
        gh_headers["Authorization"] = f"Bearer {tok}"
    gh_params = urllib.parse.urlencode({"q": clean_q, "per_page": min(10, max(4, max_results))})
    gh_req = urllib.request.Request(
        f"https://api.github.com/search/repositories?{gh_params}",
        headers=gh_headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(gh_req, timeout=timeout) as resp:
            if resp.status == 200:
                ok_sources += 1
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                for repo in body.get("items") or []:
                    if not isinstance(repo, dict):
                        continue
                    html_url = str(repo.get("html_url") or "").strip()
                    if not html_url or html_url in seen_urls:
                        continue
                    seen_urls.add(html_url)
                    full_name = str(repo.get("full_name") or "")
                    desc = str(repo.get("description") or "")
                    combined.append({
                        "title": full_name,
                        "url": html_url,
                        "published_date": repo.get("created_at"),
                        "content": f"{full_name} {desc}".strip(),
                    })
    except Exception:
        pass

    if ok_sources == 0:
        return None
    return combined


def hybrid_footprint_search(query: str, max_results: int = 8) -> list[dict[str, Any]] | None:
    """Primary Tavily web search with automatic fallback to public HN Algolia + GitHub Repo Search on quota/outage."""
    res = tavily_search(query, max_results=max_results)
    if res is not None:
        return res
    return public_tech_footprint_search(query, max_results=max_results)


def fetch_github_repo_meta(owner: str, repo: str, *, token: str | None = None, timeout: float = 10.0) -> dict[str, Any] | None:
    tok = (
        token
        if token is not None
        else (os.getenv("GH_MODELS_TOKEN") or os.getenv("GITHUB_TOKEN") or "")
    ).strip()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ahaIndexSync-novelty-detector/1.0",
    }
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(
        f"https://api.github.com/repos/{owner}/{repo}",
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else None
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        print(f"  ⚠️ [novelty] GitHub API HTTP {exc.code} for {owner}/{repo}")
        return None
    except Exception as exc:
        print(f"  ⚠️ [novelty] GitHub API 异常 {owner}/{repo}: {type(exc).__name__}")
        return None


def _default_llm_call(prompt: str, prompt_cfg: PromptConfig, api_key: str) -> Any:
    from infra.llm import call_llm

    return call_llm(prompt, prompt_cfg, system_prompt="You only output JSON.", api_key=api_key)


def _resolve_prompt_cfg(config: PipelineConfig, name: str, default_template: str, *, prefer_reasoning: bool = False) -> PromptConfig:
    configured = config.get_prompt(name)
    if configured:
        return configured

    model = DEFAULT_FAST_MODEL
    base_url = DEEPSEEK_BASE_URL
    try:
        from infra.llm import resolve_tier_endpoint

        tier = "reasoning" if prefer_reasoning and os.getenv("AHA_NOVELTY_USE_REASONING") == "1" else "fast"
        m, b, _ = resolve_tier_endpoint(tier)
        if m and b:
            model, base_url = m, b
    except Exception:
        ref = config.get_prompt("process_main")
        if ref:
            model = ref.model
            base_url = ref.model_base_url

    return PromptConfig(
        name=name,
        stage="novelty",
        template=default_template,
        model=model,
        model_base_url=base_url,
        temperature=0.15,
        max_retries=2,
        request_interval=0.2,
        version=1,
    )


def _candidate_pre_score(
    item: dict[str, Any],
    has_heuristic_term: bool,
    *,
    reference_date: str = "",
    max_repo_age_days: int = 14,
) -> float:
    from stages.novelty_rules import parse_iso_date

    aha = float(item.get("aha_index") or 0.0)
    source_lower = str(item.get("source_name") or "").strip().lower()
    ctype = str(item.get("content_type") or "").strip().lower()
    url = str(item.get("original_url") or "")
    raw_title = str(item.get("raw_title") or item.get("title") or "").strip()
    extra = _parse_dict(item.get("extra"))
    metrics = _parse_dict(item.get("raw_metrics"))

    score = aha * 100.0
    if has_heuristic_term:
        score += 14.0
    if source_lower in _LAUNCH_PRIORITY_SOURCES:
        score += 8.0
    if source_lower in ("github search", "show hn", "product hunt", "producthunt", "devhunt", "microlaunch", "uneed") or ctype in ("product", "product_hunt"):
        score += 16.0
    if raw_title.lower().startswith(("show hn:", "launch hn:", "introducing ", "announcing ")):
        score += 16.0

    gh = extract_github_owner_repo(url)
    if gh:
        cached_created = extra.get("repo_created_at") or extra.get("created_at") or metrics.get("created_at")
        ref_dt = parse_iso_date(reference_date) if reference_date else None
        created_dt = parse_iso_date(cached_created) if cached_created else None
        if ref_dt and created_dt and 0 <= (ref_dt - created_dt).days <= max_repo_age_days:
            score += 30.0
        elif cached_created is None and source_lower != "github search":
            score -= 4.0
        else:
            score += 5.0
    return score


def _load_bodies(sb: Any, item_ids: list[str], table_suffix: str) -> dict[str, str]:
    if not sb or not item_ids:
        return {}
    content_table = f"items_content{table_suffix}"
    out: dict[str, str] = {}
    for i in range(0, len(item_ids), 100):
        chunk = item_ids[i : i + 100]
        try:
            rows = (
                sb.table(content_table)
                .select("item_id, raw_body, enriched_body")
                .in_("item_id", chunk)
                .execute()
                .data
                or []
            )
            for r in rows:
                iid = str(r.get("item_id") or "")
                body = r.get("enriched_body") or r.get("raw_body") or ""
                if iid and body:
                    out[iid] = str(body)
        except Exception as exc:
            print(f"  ⚠️ [novelty] 读取 {content_table} 失败: {exc}")
            break
    return out


def _persist_novelty_enrichments(sb: Any, rows: list[dict[str, Any]], table_suffix: str) -> int:
    if not sb or not rows:
        return 0
    ie_table = f"item_enrichments{table_suffix}"
    try:
        sb.table(ie_table).upsert(
            rows, on_conflict="item_id,snapshot_date,enrichment_type"
        ).execute()
        return len(rows)
    except Exception as exc:
        print(f"  ⚠️ [novelty] 写入 {ie_table} 失败: {exc}")
        return 0


def _extract_missing_candidates_with_llm(
    items: list[dict[str, Any]],
    config: PipelineConfig,
    call_llm_fn: LlmFn,
) -> dict[str, dict[str, str]]:
    if not items:
        return {}
    batch = items[:10]
    lines = []
    for idx, it in enumerate(batch, start=1):
        raw_t = str(it.get("raw_title") or it.get("title") or "")[:90]
        proc_t = str(it.get("processed_title") or "")[:60]
        summary = str(it.get("summary") or "")[:140]
        lines.append(
            f"[{idx}] 来源:{it.get('source_name', '')} | 原标题:{raw_t} | 导读:{proc_t} | 摘要:{summary}"
        )
    prompt_cfg = _resolve_prompt_cfg(config, "novelty_extract", DEFAULT_NOVELTY_EXTRACT_PROMPT_TEMPLATE)
    prompt = prompt_cfg.render(candidates_block="\n".join(lines))
    try:
        ai_res = call_llm_fn(prompt, prompt_cfg)
    except Exception as exc:
        print(f"  ⚠️ [novelty] 批量新词抽取失败: {exc}")
        return {}

    extracted: dict[str, dict[str, str]] = {}
    entries = ai_res.get("items") if isinstance(ai_res, dict) else None
    if not isinstance(entries, list):
        return {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        idx = int(entry.get("index") or 0) - 1
        if 0 <= idx < len(batch):
            target = batch[idx]
            cand = sanitize_extracted_candidate(entry, target)
            iid = str(target.get("item_id") or target.get("processed_item_id") or "")
            if cand and iid:
                extracted[iid] = cand
    return extracted


def run_novelty_spotlight(
    sb: Any,
    config: PipelineConfig,
    candidates: list[dict[str, Any]],
    table_suffix: str = "",
    *,
    snapshot_date: str | None = None,
    search_fn: SearchFn | None = None,
    repo_meta_fn: RepoMetaFn | None = None,
    llm_fn: LlmFn | None = None,
) -> dict[str, Any]:
    """
    Dedicated pipeline stage for 今日新东西:
      1. Deterministic eligibility & well-known entity filtering
      2. Heuristic + L1 coined-term / product / repo extraction
      3. Search engine historical footprint probe (Tavily) + GitHub repo creation age probe
      4. LLM verification & plain-Chinese novelty synthesis on verified low-footprint candidates
      5. Elects the #1 今日新东西 winner and persists `enrichment_type='novelty'` to `item_enrichments`.
    """
    enabled = config.get_param("novelty_spotlight_enabled", True)
    if isinstance(enabled, str):
        enabled = enabled.lower() not in ("false", "0", "no", "")
    if not enabled or not candidates:
        return {"skipped": True, "verified": 0, "winner_item_id": None}

    if snapshot_date:
        today = snapshot_date
    else:
        from infra.time_utils import today_str

        today = today_str()

    max_candidates = int(config.get_param("novelty_max_candidates", 36))
    max_deep_verify = int(config.get_param("novelty_max_deep_verify", 6))
    max_repo_age_days = int(config.get_param("novelty_max_repo_age_days", 14))
    max_prior_hits = int(config.get_param("novelty_max_prior_external_hits", 2))
    min_worthiness = int(config.get_param("novelty_min_worthiness_score", 65))
    max_workers = max(1, int(config.get_param("novelty_max_workers", 4)))

    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()

    do_search: SearchFn = search_fn or (lambda q, n: hybrid_footprint_search(q, n))
    do_repo_meta: RepoMetaFn = repo_meta_fn or (lambda o, r: fetch_github_repo_meta(o, r))
    do_llm: LlmFn | None = llm_fn or (
        (lambda prompt, pcfg: _default_llm_call(prompt, pcfg, api_key)) if api_key else None
    )

    if do_llm is None:
        print("⏭️  [novelty] 未配置 LLM 密钥，跳过今日新东西核验")
        return {"skipped": True, "reason": "no_llm_key", "verified": 0, "winner_item_id": None}

    # Step 1: Deterministic eligibility + heuristic candidate extraction
    eligible_items: list[tuple[float, dict[str, Any], dict[str, str] | None]] = []
    for item in candidates:
        ok, _ = check_novelty_eligibility(item, reference_date=today, max_repo_age_days=max_repo_age_days)
        if not ok:
            continue
        heur = extract_novelty_candidate_heuristic(item)
        pre_score = _candidate_pre_score(
            item,
            heur is not None,
            reference_date=today,
            max_repo_age_days=max_repo_age_days,
        )
        eligible_items.append((pre_score, item, heur))

    if not eligible_items:
        print("ℹ️  [novelty] 今日无符合新物种初筛资格的候选条目")
        return {"evaluated": 0, "footprint_passed": 0, "verified": 0, "winner_item_id": None}

    eligible_items.sort(key=lambda x: -x[0])
    shortlist = eligible_items[:max_candidates]

    missing_heur = [
        it
        for _, it, heur in shortlist
        if heur is None and float(it.get("aha_index") or 0) >= 0.58
    ]
    llm_extracted = _extract_missing_candidates_with_llm(missing_heur, config, do_llm) if missing_heur else {}

    probe_targets: list[tuple[dict[str, Any], dict[str, str]]] = []
    seen_terms: set[str] = set()
    for _, it, heur in shortlist:
        iid = str(it.get("item_id") or it.get("processed_item_id") or "")
        cand = heur or llm_extracted.get(iid)
        if not cand or not iid:
            continue
        term_key = cand["term"].strip().lower()
        if term_key in seen_terms:
            continue
        seen_terms.add(term_key)
        probe_targets.append((it, cand))

    if not probe_targets:
        print("ℹ️  [novelty] 未提取到待核验专有新词/新产品/新仓库")
        return {"evaluated": 0, "footprint_passed": 0, "verified": 0, "winner_item_id": None}

    print(
        f"🔎 [novelty] 正在对 {len(probe_targets)} 个候选新词（候选池 {len(candidates)} → 初筛合格 {len(eligible_items)}）执行搜索引擎足迹与建仓时间探测..."
    )

    # Step 2: Concurrent search footprint & GitHub repo age probing
    def _probe_one(
        pair: tuple[dict[str, Any], dict[str, str]]
    ) -> tuple[str, tuple[dict[str, Any], dict[str, str], dict[str, Any], int | None, str | None] | None]:
        item, cand = pair
        url = str(item.get("original_url") or item.get("url") or "").strip()
        extra = _parse_dict(item.get("extra"))
        metrics = _parse_dict(item.get("raw_metrics"))

        repo_age_days: int | None = None
        repo_created_iso: str | None = None
        gh = extract_github_owner_repo(url)
        if gh:
            owner, repo = gh
            cached_created = extra.get("repo_created_at") or extra.get("created_at") or metrics.get("created_at")
            if cached_created:
                meta = {
                    "created_at": cached_created,
                    "fork": bool(extra.get("fork") or metrics.get("fork")),
                    "stargazers_count": metrics.get("stars") or metrics.get("stargazers_count") or 0,
                    "forks_count": metrics.get("forks") if "forks" in metrics else metrics.get("forks_count"),
                }
            else:
                meta = do_repo_meta(owner, repo)
            repo_ok, repo_reason, repo_age_days, repo_created_iso = evaluate_repo_freshness(
                meta,
                reference_date=today,
                max_repo_age_days=max_repo_age_days,
            )
            if not repo_ok:
                return (repo_reason.split(":", 1)[0], None)

        results = do_search(cand["search_query"], 8)
        pre_ws = _parse_dict(extra.get("web_search"))
        pre_list = pre_ws.get("results") if isinstance(pre_ws.get("results"), list) else None
        if results is None:
            if pre_list is not None:
                results = pre_list
            else:
                return ("search_unavailable", None)
        elif pre_list:
            existing_urls = {str(r.get("url") or "") for r in results if isinstance(r, dict)}
            for pr in pre_list:
                if isinstance(pr, dict) and str(pr.get("url") or "") not in existing_urls:
                    results = [*results, pr]
                    existing_urls.add(str(pr.get("url") or ""))

        footprint = classify_search_footprint(
            term=cand["term"],
            search_query=cand["search_query"],
            results=results,
            item_url=url,
            reference_date=today,
            repo_full_name=cand.get("repo_full_name", ""),
            product_homepage=str(extra.get("website") or ""),
            max_prior_external_hits=max_prior_hits,
        )
        if not footprint.get("passed"):
            return (str(footprint.get("scarcity_level") or "established_in_search"), None)
        return ("passed", (item, cand, footprint, repo_age_days, repo_created_iso))

    footprint_survivors: list[tuple[dict[str, Any], dict[str, str], dict[str, Any], int | None, str | None]] = []
    probe_breakdown: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_probe_one, pair) for pair in probe_targets]
        for fut in as_completed(futs):
            try:
                status_key, res = fut.result()
                probe_breakdown[status_key] = probe_breakdown.get(status_key, 0) + 1
                if res is not None:
                    footprint_survivors.append(res)
            except Exception as exc:
                probe_breakdown["probe_exception"] = probe_breakdown.get("probe_exception", 0) + 1
                print(f"  ⚠️ [novelty] 外部探测异常: {exc}")

    print(f"  📊 [novelty] 足迹探测分布: {json.dumps(probe_breakdown, ensure_ascii=False)}")

    if not footprint_survivors:
        print("ℹ️  [novelty] 所有候选在搜索引擎中均已有较多历史收录或建仓过久，今日不设新物种置顶")
        return {
            "evaluated": len(probe_targets),
            "footprint_passed": 0,
            "verified": 0,
            "probe_breakdown": probe_breakdown,
            "winner_item_id": None,
        }

    # Prioritize zero_footprint + newer repos + higher aha_index for LLM verification
    footprint_survivors.sort(
        key=lambda entry: (
            0 if entry[2].get("scarcity_level") == "zero_footprint" else 1,
            entry[2].get("prior_external_hits", 99),
            -(float(entry[0].get("aha_index") or 0.0)),
        )
    )
    verify_batch = footprint_survivors[:max_deep_verify]
    survivor_ids = [
        str(it.get("item_id") or it.get("processed_item_id") or "")
        for it, _, _, _, _ in verify_batch
    ]
    bodies_by_id = _load_bodies(sb, [i for i in survivor_ids if i], table_suffix)
    verify_prompt_cfg = _resolve_prompt_cfg(
        config,
        "novelty_verify",
        DEFAULT_NOVELTY_VERIFY_PROMPT_TEMPLATE,
        prefer_reasoning=True,
    )

    verified_entries: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for item, cand, footprint, repo_age_days, repo_created_iso in verify_batch:
        iid = str(item.get("item_id") or item.get("processed_item_id") or "")
        extra = _parse_dict(item.get("extra"))
        raw_body = bodies_by_id.get(iid) or str(extra.get("readme_excerpt") or item.get("summary") or "")
        primary_body, _ = split_body_and_comments(raw_body)
        body_excerpt = clean_body_for_llm(primary_body, max_chars=2800) or str(item.get("summary") or "")

        if repo_age_days is not None and repo_created_iso:
            repo_note = f"GitHub 仓库创建于 {repo_created_iso}（距今 {repo_age_days} 天，非 Fork 原创仓）"
        elif cand.get("repo_full_name"):
            repo_note = f"代码仓库 {cand['repo_full_name']}"
        else:
            repo_note = "非代码仓库条目"

        prior_samples = footprint.get("prior_samples") or []
        if prior_samples:
            samples_text = " | ".join(
                f"{s.get('title', '')} ({s.get('url', '')})" for s in prior_samples
            )
        else:
            samples_text = "无任何历史外部网页命中（全网历史 0 收录）"

        prompt = verify_prompt_cfg.render(
            raw_title=str(item.get("raw_title") or item.get("title") or ""),
            processed_title=str(item.get("processed_title") or ""),
            source_name=str(item.get("source_name") or ""),
            content_type=str(item.get("content_type") or ""),
            original_url=str(item.get("original_url") or item.get("url") or ""),
            candidate_term=cand["term"],
            candidate_kind=cand["novelty_kind"],
            search_query=footprint["search_query"],
            prior_external_hits=str(footprint["prior_external_hits"]),
            launch_echo_hits=str(footprint["launch_echo_hits"]),
            footprint_label=footprint["footprint_label"],
            repo_freshness_note=repo_note,
            search_samples_text=samples_text,
            body_excerpt=body_excerpt,
        )

        try:
            ai_out = do_llm(prompt, verify_prompt_cfg)
        except Exception as exc:
            print(f"  ⚠️ [novelty] LLM 核验失败 '{cand['term']}': {exc}")
            continue

        sanitized = sanitize_novelty_assessment(
            ai_out,
            footprint=footprint,
            fallback_term=cand["term"],
            fallback_kind=cand["novelty_kind"],
            aha_index=float(item.get("aha_index") or 0.7),
            repo_age_days=repo_age_days,
            repo_created_at=repo_created_iso,
            min_worthiness=min_worthiness,
        )
        if sanitized:
            verified_entries.append((item, sanitized))
            print(
                f"  ✨ [novelty] 验证通过: [{sanitized['kind_label']}] {sanitized['term']} "
                f"({sanitized['footprint_label']}, score={sanitized['novelty_score']})"
            )
        time.sleep(min(0.3, float(verify_prompt_cfg.request_interval or 0.0)))

    if not verified_entries:
        print("ℹ️  [novelty] 候选未通过新物种实质性核验，今日不设新物种置顶")
        return {
            "evaluated": len(probe_targets),
            "footprint_passed": len(footprint_survivors),
            "verified": 0,
            "winner_item_id": None,
        }

    verified_entries.sort(
        key=lambda pair: (
            -float(pair[1]["novelty_score"]),
            -int(pair[1]["worthiness_score"]),
            -float(pair[0].get("aha_index") or 0.0),
        )
    )

    winner_item, winner_novelty = verified_entries[0]
    winner_novelty["is_daily_new_thing"] = True
    winner_id = str(winner_item.get("item_id") or winner_item.get("processed_item_id") or "")

    enrichment_rows: list[dict[str, Any]] = []
    for item, nov in verified_entries:
        iid = str(item.get("item_id") or item.get("processed_item_id") or "")
        extra = _parse_dict(item.get("extra"))
        enrichment_obj = _parse_dict(extra.get("enrichment"))
        enrichment_obj["novelty"] = nov
        extra["enrichment"] = enrichment_obj
        if nov.get("is_daily_new_thing"):
            extra["daily_new_thing"] = True
        item["extra"] = extra

        if iid:
            enrichment_rows.append({
                "item_id": iid,
                "snapshot_date": today,
                "enrichment_type": "novelty",
                "enricher_name": "novelty_spotlight",
                "data": nov,
            })

    written = _persist_novelty_enrichments(sb, enrichment_rows, table_suffix)
    print(
        f"🌟 [novelty] 今日新东西选定: [{winner_novelty['kind_label']}] {winner_novelty['term']} "
        f"({winner_novelty['footprint_label']}) → 将置顶于周报第 1 条 (item_id={winner_id}, written={written})"
    )

    return {
        "evaluated": len(probe_targets),
        "footprint_passed": len(footprint_survivors),
        "verified": len(verified_entries),
        "enrichments_written": written,
        "winner_item_id": winner_id,
        "winner_term": winner_novelty["term"],
        "winner_kind": winner_novelty["novelty_kind"],
        "winner_novelty": winner_novelty,
    }
