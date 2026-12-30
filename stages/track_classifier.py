"""
Indie-dev track classifier for daily scraped Octopus observations.

Determines for each daily scraped item:
  1. Whether it represents an indie/tech product, tool, open-source project, or buildable idea.
  2. Whether it falls inside the canonical 42-track taxonomy (track_taxonomy.json).
  3. Which primary/secondary track(s) it belongs to — with verbatim evidence quote enforcement
     and strict schema validation (zero-hallucination guarantee).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
from typing import Any, Callable

from infra.llm import (
    LLM_REQUEST_TIMEOUT_S,
    _build_completion_kwargs,
    _handle_invalid_temperature,
    _model_extra_body,
    _resolve_temperature,
    make_llm_client,
    parse_json_payload,
    resolve_tier_endpoint,
)
from stages.quality_gates import sanitize_candidate_url

DEFAULT_TAXONOMY_PATH = Path(__file__).resolve().parent / "track_taxonomy.json"
VALID_CROWDING_TIERS = frozenset(
    {
        "extreme_red_ocean",
        "high_red_ocean",
        "traffic_driven",
        "niche_viable",
        "b2b_viable",
    }
)
VALID_MARKET_SCOPES = frozenset({"cn", "global", "both", "unknown"})
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
WHITESPACE_RE = re.compile(r"\s+")

PRODUCT_LAUNCH_SOURCES = frozenset(
    {
        "product_hunt",
        "producthunt",
        "show_hn",
        "microlaunch",
        "uneed",
        "devhunt",
        "trustmrr",
        "github",
        "github_trending",
        "github_releases",
    }
)
PRODUCT_ITEM_TYPES = frozenset(
    {
        "product",
        "startup",
        "repo",
        "repository",
        "project",
        "app",
        "tool",
        "launch",
    }
)

_PRODUCT_INTENT_RE = re.compile(
    r"(?:show\s+hn\s*:|launch\s+hn\s*:|\bi\s+built\b|\bwe\s+built\b|\bopen[- ]source\b|"
    r"\bself[- ]hosted\b|\balternative\s+to\b|\bchrome\s+extension\b|\bmacos\s+app\b|"
    r"\bios\s+app\b|\bsaas\b|\bcli\s+tool\b|\bmcp\s+server\b|\bapi\b|"
    r"我做了一个|自己做了|独立开发|开源了|开源|自托管|插件|客户端|小程序|上线了|做了个|神器|工具|应用|App)",
    re.IGNORECASE,
)

_NON_PRODUCT_NEWS_RE = re.compile(
    r"(?:\bfunding\s+round\b|\bvaluation\b|\blayoffs?\b|\bquarterly\s+earnings\b|"
    r"\bstock\s+price\b|\bantitrust\b|\blawsuit\b|\bipo\s+filing\b|\bsenate\s+hearing\b|"
    r"融资|估值|裁员|财报|股价|反垄断|起诉|上市传闻|人事变动|高管离职)",
    re.IGNORECASE,
)

_CN_SIGNAL_RE = re.compile(r"[\u4e00-\u9fff]")


def _collapse_ws(text: str) -> str:
    return WHITESPACE_RE.sub(" ", (text or "").strip())


def load_taxonomy(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else DEFAULT_TAXONOMY_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    ok, reason = validate_taxonomy(data)
    if not ok:
        raise ValueError(f"Invalid track taxonomy ({target}): {reason}")
    return data


def validate_taxonomy(taxonomy: dict[str, Any]) -> tuple[bool, str]:
    if not isinstance(taxonomy, dict):
        return False, "taxonomy_not_object"
    domains = taxonomy.get("domains")
    tracks = taxonomy.get("tracks")
    if not isinstance(domains, list) or not domains:
        return False, "missing_domains"
    if not isinstance(tracks, list) or not (30 <= len(tracks) <= 60):
        return False, f"unexpected_track_count:{len(tracks) if isinstance(tracks, list) else 'invalid'}"

    domain_ids: set[str] = set()
    for dom in domains:
        if not isinstance(dom, dict):
            return False, "domain_not_object"
        did = str(dom.get("id") or "").strip()
        if not did or did in domain_ids:
            return False, f"invalid_or_duplicate_domain:{did}"
        domain_ids.add(did)

    track_ids: set[str] = set()
    for track in tracks:
        if not isinstance(track, dict):
            return False, "track_not_object"
        tid = str(track.get("id") or "").strip()
        if not tid or not SLUG_RE.fullmatch(tid):
            return False, f"invalid_track_id:{tid}"
        if tid in track_ids:
            return False, f"duplicate_track_id:{tid}"
        track_ids.add(tid)

        if track.get("domain") not in domain_ids:
            return False, f"unknown_domain:{tid}:{track.get('domain')}"
        if track.get("crowding_tier") not in VALID_CROWDING_TIERS:
            return False, f"invalid_crowding_tier:{tid}:{track.get('crowding_tier')}"
        for required in ("name_zh", "name_en", "definition", "exclusions"):
            if not str(track.get(required) or "").strip():
                return False, f"missing_field:{tid}:{required}"
        kw_zh = track.get("keywords_zh") or []
        kw_en = track.get("keywords_en") or []
        if not isinstance(kw_zh, list) or not isinstance(kw_en, list) or (len(kw_zh) + len(kw_en) == 0):
            return False, f"missing_keywords:{tid}"

    return True, f"ok:{len(track_ids)}"


def extract_item_text(item: dict[str, Any], *, max_chars: int = 3000) -> str:
    """Assemble searchable text from an Octopus observation or RawItem dict."""
    parts: list[str] = []
    title = str(item.get("title") or "").strip()
    if title:
        parts.append(title)

    content = str(item.get("content") or item.get("body_text") or "").strip()
    if content:
        parts.append(content)

    ctx = item.get("context_content")
    if isinstance(ctx, str):
        try:
            ctx = json.loads(ctx)
        except Exception:
            ctx = {}
    if isinstance(ctx, dict):
        for key in ("tagline", "description", "summary", "original_content", "readme"):
            val = ctx.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip()[:1200])

    extra = item.get("extra")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except Exception:
            extra = {}
    if isinstance(extra, dict):
        for key in ("tagline", "summary", "source_tag", "topics"):
            val = extra.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip()[:400])
            elif isinstance(val, list):
                joined = ", ".join(str(x).strip() for x in val if str(x).strip())
                if joined:
                    parts.append(joined[:400])

    url = str(item.get("url") or item.get("original_url") or "").strip()
    if url:
        parts.append(url)

    return "\n".join(parts)[:max_chars]


def is_product_launch_source(item: dict[str, Any]) -> bool:
    sub = str(item.get("sub_source_type") or item.get("source_name") or "").strip().lower()
    src = str(item.get("source_type") or "").strip().lower()
    itype = str(item.get("item_type") or item.get("content_type") or "").strip().lower()
    url = str(item.get("url") or item.get("original_url") or "").strip().lower()
    extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
    source_tag = str(extra.get("source_tag") or "").strip().lower()

    if itype in PRODUCT_ITEM_TYPES or src in ("startup", "product", "github"):
        return True
    if any(token in sub for token in PRODUCT_LAUNCH_SOURCES):
        return True
    if "v2ex" in sub and ("create" in sub or "分享创造" in source_tag or "create" in source_tag):
        return True
    if "reddit" in sub and any(k in sub or k in source_tag for k in ("sideproject", "indiehackers", "saas")):
        return True
    if url.startswith("https://github.com/") and "/issues/" not in url and "/pull/" not in url:
        return True
    return False


def _match_english_keyword(keyword: str, text_lower: str) -> str | None:
    kw = keyword.strip().lower()
    if not kw:
        return None
    pattern = r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"
    m = re.search(pattern, text_lower)
    return m.group(0) if m else None


def _match_chinese_keyword(keyword: str, text_lower: str) -> str | None:
    kw = keyword.strip().lower()
    if not kw:
        return None
    if kw in text_lower:
        return kw
    return None


def recall_candidate_tracks(
    item: dict[str, Any],
    taxonomy: dict[str, Any],
    *,
    max_candidates: int = 5,
) -> list[dict[str, Any]]:
    """Deterministic keyword recall across all canonical tracks."""
    title = str(item.get("title") or "").strip()
    full_text = extract_item_text(item)
    title_lower = title.lower()
    full_lower = full_text.lower()

    scored: list[dict[str, Any]] = []
    for track in taxonomy["tracks"]:
        score = 0.0
        matched: list[str] = []

        for kw in track.get("keywords_zh", []):
            hit_title = _match_chinese_keyword(kw, title_lower)
            hit_body = _match_chinese_keyword(kw, full_lower) if not hit_title else None
            if hit_title:
                score += 3.0 + min(len(kw), 8) * 0.15
                matched.append(kw)
            elif hit_body:
                score += 1.2 + min(len(kw), 8) * 0.1
                matched.append(kw)

        for kw in track.get("keywords_en", []):
            hit_title = _match_english_keyword(kw, title_lower)
            hit_body = _match_english_keyword(kw, full_lower) if not hit_title else None
            if hit_title:
                score += 3.0 + (0.6 if " " in kw else 0.0)
                matched.append(kw)
            elif hit_body:
                score += 1.2 + (0.4 if " " in kw else 0.0)
                matched.append(kw)

        if score > 0:
            scored.append(
                {
                    "track_id": track["id"],
                    "name_zh": track["name_zh"],
                    "score": round(score, 2),
                    "matched_keywords": matched[:6],
                }
            )

    scored.sort(key=lambda row: (-row["score"], row["track_id"]))
    return scored[:max_candidates]


def _quote_exists_in_item(quote: str, item: dict[str, Any]) -> bool:
    q = _collapse_ws(quote).lower()
    if len(q) < 2:
        return False
    haystack = _collapse_ws(extract_item_text(item, max_chars=8000)).lower()
    return q in haystack


def infer_market_scope(item: dict[str, Any]) -> str:
    sub = str(item.get("sub_source_type") or item.get("source_name") or "").lower()
    text = extract_item_text(item, max_chars=1500)
    has_cn = bool(_CN_SIGNAL_RE.search(text))
    if any(k in sub for k in ("v2ex", "linuxdo", "jike", "xiaohongshu", "zhihu", "sspai")):
        return "cn"
    if any(k in sub for k in ("product_hunt", "show_hn", "hackernews", "microlaunch", "uneed", "devhunt", "trustmrr", "reddit")):
        return "both" if has_cn else "global"
    if has_cn:
        return "both" if re.search(r"\b(github|global|stripe|english|saas)\b", text, re.I) else "cn"
    return "global"


def validate_classification(
    raw: dict[str, Any],
    item: dict[str, Any],
    taxonomy: dict[str, Any],
    *,
    min_confidence: float = 0.55,
) -> tuple[bool, str, dict[str, Any]]:
    """Validate and normalize a track classification payload with zero-hallucination checks."""
    if not isinstance(raw, dict):
        return False, "payload_not_object", {}

    valid_ids = {t["id"] for t in taxonomy["tracks"]}

    is_product = raw.get("is_product_or_idea")
    in_taxonomy = raw.get("in_taxonomy")
    if not isinstance(is_product, bool) or not isinstance(in_taxonomy, bool):
        return False, "missing_boolean_flags", {}

    if not is_product and in_taxonomy:
        return False, "non_product_marked_in_taxonomy", {}

    try:
        confidence = float(raw.get("confidence", 0.0))
    except (TypeError, ValueError):
        return False, "invalid_confidence", {}
    if not (0.0 <= confidence <= 1.0):
        return False, "confidence_out_of_range", {}

    primary = raw.get("primary_track")
    if primary is not None:
        primary = str(primary).strip() or None

    raw_secondary = raw.get("secondary_tracks")
    if raw_secondary is None:
        raw_secondary = []
    if not isinstance(raw_secondary, list):
        return False, "secondary_tracks_not_list", {}
    secondary = [str(s).strip() for s in raw_secondary if str(s).strip()]

    evidence_quote = _collapse_ws(str(raw.get("evidence_quote") or ""))
    reason = _collapse_ws(str(raw.get("reason") or ""))[:300]
    product_name = _collapse_ws(str(raw.get("product_name") or ""))[:120] or None
    unmatched_topic = _collapse_ws(str(raw.get("unmatched_topic") or ""))[:80] or None
    market_scope = str(raw.get("market_scope") or "").strip().lower()
    if market_scope not in VALID_MARKET_SCOPES:
        market_scope = infer_market_scope(item)

    if in_taxonomy:
        if not primary or primary not in valid_ids:
            return False, f"unknown_primary_track:{primary}", {}
        dedup_secondary: list[str] = []
        for sid in secondary:
            if sid not in valid_ids:
                return False, f"unknown_secondary_track:{sid}", {}
            if sid != primary and sid not in dedup_secondary:
                dedup_secondary.append(sid)
        secondary = dedup_secondary[:2]
        if confidence < min_confidence:
            return False, f"confidence_below_threshold:{confidence:.2f}", {}
        if not _quote_exists_in_item(evidence_quote, item):
            return False, "unverified_evidence_quote", {}
        unmatched_topic = None
    else:
        if primary is not None:
            return False, f"unexpected_primary_track:{primary}", {}
        if secondary:
            return False, "unexpected_secondary_tracks", {}
        if not is_product:
            unmatched_topic = None

    normalized = {
        "is_product_or_idea": is_product,
        "in_taxonomy": in_taxonomy,
        "primary_track": primary,
        "secondary_tracks": secondary,
        "unmatched_topic": unmatched_topic,
        "product_name": product_name if is_product else None,
        "confidence": round(confidence, 3),
        "market_scope": market_scope,
        "evidence_quote": evidence_quote[:200],
        "reason": reason,
    }
    return True, "ok", normalized


def _extract_verbatim_quote(keyword: str, item: dict[str, Any]) -> str:
    """Return an exact verbatim substring from the item matching keyword."""
    title = str(item.get("title") or "").strip()
    full_text = extract_item_text(item, max_chars=4000)
    for source in (title, full_text):
        idx = source.lower().find(keyword.lower())
        if idx != -1:
            start = max(0, idx - 12)
            end = min(len(source), idx + len(keyword) + 24)
            snippet = _collapse_ws(source[start:end])
            if snippet and _quote_exists_in_item(snippet, item):
                return snippet
    return _collapse_ws(title[:80])


def heuristic_classify_item(
    item: dict[str, Any],
    taxonomy: dict[str, Any],
    *,
    min_confidence: float = 0.55,
) -> dict[str, Any]:
    """Deterministic fallback classifier (no LLM calls)."""
    title = str(item.get("title") or "").strip()
    full_text = extract_item_text(item)
    launch_src = is_product_launch_source(item)
    has_product_intent = bool(_PRODUCT_INTENT_RE.search(full_text))
    has_news_noise = bool(_NON_PRODUCT_NEWS_RE.search(title)) and not launch_src and not has_product_intent

    candidates = recall_candidate_tracks(item, taxonomy, max_candidates=3)
    is_product = (launch_src or has_product_intent) and not has_news_noise

    if not is_product:
        raw = {
            "is_product_or_idea": False,
            "in_taxonomy": False,
            "primary_track": None,
            "secondary_tracks": [],
            "unmatched_topic": None,
            "product_name": None,
            "confidence": 0.85 if has_news_noise else 0.7,
            "market_scope": infer_market_scope(item),
            "evidence_quote": _collapse_ws(title[:80]),
            "reason": "内容偏向行业资讯/讨论而非具体独立产品发布或工具项目。",
        }
        _, _, norm = validate_classification(raw, item, taxonomy, min_confidence=min_confidence)
        return {**norm, "method": "heuristic", "model": "rule-v1", "candidate_tracks": [c["track_id"] for c in candidates]}

    if candidates and candidates[0]["score"] >= 3.0:
        top = candidates[0]
        secondaries = [c["track_id"] for c in candidates[1:3] if c["score"] >= 3.0]
        conf = min(0.92, 0.58 + top["score"] * 0.06)
        quote = _extract_verbatim_quote(top["matched_keywords"][0], item)
        raw = {
            "is_product_or_idea": True,
            "in_taxonomy": conf >= min_confidence,
            "primary_track": top["track_id"] if conf >= min_confidence else None,
            "secondary_tracks": secondaries if conf >= min_confidence else [],
            "unmatched_topic": None,
            "product_name": re.split(r"\s+[—–-]\s+|[：:]", title, maxsplit=1)[0].strip()[:80] or None,
            "confidence": conf,
            "market_scope": infer_market_scope(item),
            "evidence_quote": quote,
            "reason": f"关键词命中「{top['name_zh']}」({', '.join(top['matched_keywords'][:3])})。",
        }
        ok, err, norm = validate_classification(raw, item, taxonomy, min_confidence=min_confidence)
        if ok:
            return {**norm, "method": "heuristic", "model": "rule-v1", "candidate_tracks": [c["track_id"] for c in candidates]}
        # Fall through to unmatched product if validation rejects
        fallback_reason = f"规则候选未通过校验 ({err})"
    else:
        fallback_reason = "判定为产品/项目，但未高置信命中 42 个预设赛道。"

    raw_unmatched = {
        "is_product_or_idea": True,
        "in_taxonomy": False,
        "primary_track": None,
        "secondary_tracks": [],
        "unmatched_topic": "未归类细分工具/硬件/垂类项目",
        "product_name": re.split(r"\s+[—–-]\s+|[：:]", title, maxsplit=1)[0].strip()[:80] or None,
        "confidence": 0.65,
        "market_scope": infer_market_scope(item),
        "evidence_quote": _collapse_ws(title[:80]),
        "reason": fallback_reason,
    }
    _, _, norm = validate_classification(raw_unmatched, item, taxonomy, min_confidence=min_confidence)
    return {**norm, "method": "heuristic", "model": "rule-v1", "candidate_tracks": [c["track_id"] for c in candidates]}


def build_taxonomy_prompt_catalog(taxonomy: dict[str, Any]) -> str:
    lines = []
    for t in taxonomy["tracks"]:
        lines.append(f"- {t['id']} | {t['name_zh']} ({t['name_en']}): {t['definition']}")
    return "\n".join(lines)


def _default_llm_classify(system_prompt: str, user_prompt: str) -> tuple[dict[str, Any], str]:
    model, base_url, api_key = resolve_tier_endpoint("fast")
    if not api_key:
        raise RuntimeError("Missing fast-tier LLM API key")
    client = make_llm_client(base_url, api_key, timeout=LLM_REQUEST_TIMEOUT_S)
    temperature = _resolve_temperature(model, 0.1)
    extra_body = _model_extra_body(model)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    for _ in range(2):
        try:
            kwargs = _build_completion_kwargs(
                messages=messages,
                model=model,
                temperature=temperature,
                extra_body=extra_body,
                use_json_response_format=True,
                max_tokens=500,
            )
            resp = client.chat.completions.create(**kwargs)
            content = (resp.choices[0].message.content or "").strip()
            parsed = parse_json_payload(content)
            if not isinstance(parsed, dict):
                raise ValueError("LLM output is not a JSON object")
            return parsed, model
        except Exception as exc:
            fallback_temp = _handle_invalid_temperature(model, temperature, str(exc))
            if fallback_temp is not None:
                temperature = fallback_temp
                continue
            raise
    raise RuntimeError("LLM classification failed after retry")


def classify_item(
    item: dict[str, Any],
    taxonomy: dict[str, Any],
    *,
    use_llm: bool = True,
    llm_fn: Callable[[str, str], tuple[dict[str, Any], str]] | None = None,
    min_confidence: float = 0.55,
    catalog_text: str | None = None,
) -> dict[str, Any]:
    """Classify one daily observation into the 42-track taxonomy (or out-of-taxonomy)."""
    candidates = recall_candidate_tracks(item, taxonomy, max_candidates=5)
    if not use_llm:
        return heuristic_classify_item(item, taxonomy, min_confidence=min_confidence)

    catalog = catalog_text or build_taxonomy_prompt_catalog(taxonomy)
    system_prompt = (
        "你是独立开发者产品赛道分类审计员。请判断一条每日抓取的条目是否属于具体软件产品/工具/开源项目/可开发点子，"
        "并严格判断它是否在给定的 42 个预设赛道分类内。只输出严格 JSON，不得虚构赛道 ID 或编造原文引用。"
    )
    hint_lines = (
        ", ".join(f"{c['track_id']}({c['score']})" for c in candidates)
        if candidates
        else "无关键词命中（仍需通读全表独立判断）"
    )
    sanitized_url = sanitize_candidate_url(str(item.get("url") or item.get("original_url") or "")) or ""
    body = extract_item_text(item, max_chars=1600)

    user_prompt = (
        f"## 预设 42 个独立开发者赛道目录\n{catalog}\n\n"
        f"## 待判断抓取条目\n"
        f"- 来源频道: {item.get('sub_source_type') or item.get('source_name') or 'unknown'}\n"
        f"- 条目类型: {item.get('item_type') or item.get('content_type') or 'unknown'}\n"
        f"- URL: {sanitized_url}\n"
        f"- 规则初筛候选提示（仅供参考，可推翻）: {hint_lines}\n"
        f"- 标题与正文摘录:\n{body}\n\n"
        "## 严格输出 JSON Schema\n"
        "{\n"
        '  "is_product_or_idea": true/false,  // 纯行业新闻/融资八卦/裁员/宏观评论填 false\n'
        '  "in_taxonomy": true/false,         // 仅当 is_product_or_idea=true 且确属上述 42 个赛道之一时为 true\n'
        '  "primary_track": "<track_id>" 或 null,\n'
        '  "secondary_tracks": [],            // 最多 2 个有效 track_id，in_taxonomy=false 时必须为空数组\n'
        '  "unmatched_topic": "<简短中文新赛道名>" 或 null, // 仅当 is_product_or_idea=true 且 in_taxonomy=false 时填写\n'
        '  "product_name": "<产品名>" 或 null,\n'
        '  "confidence": 0.0-1.0,\n'
        '  "market_scope": "cn" | "global" | "both" | "unknown",\n'
        '  "evidence_quote": "<必须从上方标题或正文中原样截取的连续短语，不得改写>",\n'
        '  "reason": "<一句话中文判断理由>"\n'
        "}"
    )

    caller = llm_fn or _default_llm_classify
    try:
        raw_result, model_name = caller(system_prompt, user_prompt)
        ok, err, normalized = validate_classification(raw_result, item, taxonomy, min_confidence=min_confidence)
        if ok:
            return {
                **normalized,
                "method": "llm",
                "model": model_name,
                "candidate_tracks": [c["track_id"] for c in candidates],
            }
        # Validation caught an invalid track ID, low confidence, or hallucinated quote -> fall back safely
        fallback = heuristic_classify_item(item, taxonomy, min_confidence=min_confidence)
        fallback["method"] = "heuristic_fallback"
        fallback["fallback_reason"] = err
        return fallback
    except Exception as exc:
        fallback = heuristic_classify_item(item, taxonomy, min_confidence=min_confidence)
        fallback["method"] = "heuristic_fallback"
        fallback["fallback_reason"] = f"llm_error:{type(exc).__name__}"
        return fallback


def classify_observations(
    items: list[dict[str, Any]],
    taxonomy: dict[str, Any],
    *,
    use_llm: bool = True,
    max_workers: int = 4,
    llm_fn: Callable[[str, str], tuple[dict[str, Any], str]] | None = None,
    min_confidence: float = 0.55,
) -> list[dict[str, Any]]:
    """Classify a batch of daily observations while preserving deterministic output ordering."""
    if not items:
        return []
    catalog_text = build_taxonomy_prompt_catalog(taxonomy)

    def _run_one(idx: int, obs: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        res = classify_item(
            obs,
            taxonomy,
            use_llm=use_llm,
            llm_fn=llm_fn,
            min_confidence=min_confidence,
            catalog_text=catalog_text,
        )
        return idx, {
            "observation_id": str(obs.get("id") or ""),
            "snapshot_date": str(obs.get("snapshot_date") or ""),
            "sub_source_type": str(obs.get("sub_source_type") or obs.get("source_name") or ""),
            "source_type": str(obs.get("source_type") or ""),
            "item_type": str(obs.get("item_type") or obs.get("content_type") or ""),
            "title": str(obs.get("title") or "").strip(),
            "url": sanitize_candidate_url(str(obs.get("url") or obs.get("original_url") or "")) or str(obs.get("url") or ""),
            **res,
        }

    workers = max(1, min(max_workers, len(items)))
    if workers == 1:
        return [_run_one(i, obs)[1] for i, obs in enumerate(items)]

    ordered: list[dict[str, Any] | None] = [None] * len(items)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_one, i, obs) for i, obs in enumerate(items)]
        for fut in as_completed(futures):
            idx, record = fut.result()
            ordered[idx] = record
    return [row for row in ordered if row is not None]
