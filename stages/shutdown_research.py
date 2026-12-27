"""End-to-end daily product shutdown verification, deduplication, and summary generation."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import re
from typing import Any

from stages.quality_gates import sanitize_candidate_url
from stages.shutdown_analyst import ShutdownAnalyst, valid_shutdown_vote
from stages.shutdown_rules import (
    CATEGORY_LABELS,
    SOURCE_TRUST_RANK,
    VALID_CATEGORIES,
    classify_shutdown_event,
    extract_effective_date,
    infer_category,
    is_rumor_only,
    normalize_product_key,
    parse_iso_date,
    shutdown_item_id,
    shutdown_noise_reason,
)


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _extract_product_fallback(title: str, meta: dict[str, Any]) -> str:
    if meta.get("product"):
        return _clean_text(meta["product"])[:100]
    cleaned = _clean_text(title)
    m = re.search(r"《([^》]{1,40})》", cleaned)
    if m:
        return m.group(1).strip()
    m = re.match(
        r"^(.{2,48}?)(?:\s+(?:is\s+)?(?:shutting\s+down|shuts\s+down|sunsetting|discontinued|retiring|will\s+shut\s+down)|"
        r"(?:宣布|将于|定于|拟于|今日|今天|正式|全面|永久|停服|停运|关停|停止运营|停止服务|下线|终止运营|即将关闭))",
        cleaned,
        re.I,
    )
    if m and len(m.group(1).strip()) >= 2:
        return m.group(1).strip(" ：:·-—")
    return cleaned[:60]


def _pick_verbatim_quote(evidence: str) -> str:
    text = _clean_text(evidence)
    if not text:
        return ""
    if len(text) <= 100:
        return text
    for sep in ("。", "！", "；", ". ", " | "):
        idx = text.find(sep)
        if 12 <= idx <= 110:
            return text[: idx + len(sep)].strip()
    return text[:96].strip()


def _deterministic_vote(row: dict[str, Any], target_day: date, evidence: str) -> dict[str, Any]:
    meta = row.get("shutdown") or {}
    title = _clean_text(row.get("title"))
    product = _extract_product_fallback(title, meta)
    vendor = _clean_text(meta.get("vendor"))
    category = meta.get("category") if meta.get("category") in VALID_CATEGORIES else infer_category(f"{title} {evidence}")
    eff = parse_iso_date(meta.get("effective_date")) or extract_effective_date(f"{title} {evidence}", target_day)
    ann = parse_iso_date(meta.get("announced_date"))
    replacement = _clean_text(meta.get("replacement"))
    cause = _clean_text(meta.get("cause"))
    reason = f"{product} 停服/关停" + (f"（{cause}）" if cause else "")
    if len(reason) < 16 and evidence:
        reason = _pick_verbatim_quote(evidence)[:140]
    migration = (
        f"官方建议迁移至 {replacement}"
        if replacement
        else "暂无明确替代方案，建议尽快导出历史数据并确认退款/迁移通道"
    )
    source_kind = meta.get("source_kind", "media")
    base_severity = 75 if source_kind in ("official", "registry") else 62
    if eff == target_day:
        base_severity = min(100, base_severity + 10)
    return {
        "isShutdown": True,
        "productName": product,
        "vendor": vendor,
        "category": category,
        "announcedDate": ann.isoformat() if ann else None,
        "effectiveDate": eff.isoformat() if eff else None,
        "severity": base_severity,
        "reason": reason[:160],
        "migration": migration[:160],
        "evidenceQuote": _pick_verbatim_quote(evidence),
    }


def _candidate_record(
    row: dict[str, Any],
    *,
    url: str,
    reason: str,
    target_day: date,
    reviewed_iso: str,
) -> dict[str, Any]:
    meta = row.get("shutdown") or {}
    title = _clean_text(row.get("title"))
    product = _extract_product_fallback(title, meta)
    eff = parse_iso_date(meta.get("effective_date"))
    ann = parse_iso_date(meta.get("announced_date"))
    return {
        "id": shutdown_item_id(product or url, "candidate", (eff or ann or target_day).isoformat()),
        "productName": product,
        "title": title[:180],
        "category": meta.get("category") if meta.get("category") in VALID_CATEGORIES else infer_category(title),
        "source": row.get("sub_source_type", ""),
        "url": url,
        "effectiveDate": eff.isoformat() if eff else None,
        "announcedDate": ann.isoformat() if ann else None,
        "note": reason[:160],
        "reviewedAt": reviewed_iso,
    }


def _dedupe_verified(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for item in items:
        key = (normalize_product_key(item["productName"], item.get("vendor", "")), item["eventType"])
        existing = by_key.get(key)
        if not existing:
            by_key[key] = item
            continue
        # Merge corroborating sources; prefer higher-trust primary evidence.
        merged_sources = list(dict.fromkeys([*existing["sources"], *item["sources"]]))
        old_rank = SOURCE_TRUST_RANK.get(existing.get("sourceKind", "media"), 0)
        new_rank = SOURCE_TRUST_RANK.get(item.get("sourceKind", "media"), 0)
        winner = item if (new_rank, item["severity"]) > (old_rank, existing["severity"]) else existing
        other = existing if winner is item else item
        merged = dict(winner)
        merged["sources"] = merged_sources
        if not merged.get("effectiveDate") and other.get("effectiveDate"):
            merged["effectiveDate"] = other["effectiveDate"]
            merged["countdownDays"] = other["countdownDays"]
        if not merged.get("announcedDate") and other.get("announcedDate"):
            merged["announcedDate"] = other["announcedDate"]
        if not merged.get("vendor") and other.get("vendor"):
            merged["vendor"] = other["vendor"]
        # Boost severity slightly for multi-source corroboration.
        if len(merged_sources) > 1:
            merged["severity"] = min(100, merged["severity"] + 5)
        by_key[key] = merged
    return sorted(
        by_key.values(),
        key=lambda x: (-x["severity"], x["countdownDays"] if x["countdownDays"] is not None else 9999, x["productName"]),
    )


def run_shutdown_research(
    rows: list[dict[str, Any]],
    target_day: date | str,
    now: datetime,
    analyst: ShutdownAnalyst | None = None,
    *,
    use_llm: bool = True,
    upcoming_days: int = 14,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Verify raw shutdown observations into closedToday / announcedToday / upcomingSoon / candidates."""
    day = parse_iso_date(target_day)
    if day is None:
        raise ValueError(f"Invalid target_day: {target_day!r}")
    reviewed_iso = now.isoformat()

    decisions: list[dict[str, Any]] = []
    screen_docs: dict[int, list[Any]] = {}
    registry_indices: set[int] = set()
    clean_urls: dict[int, str] = {}
    evidence_texts: dict[int, str] = {}

    for idx, row in enumerate(rows):
        title = _clean_text(row.get("title"))
        content = _clean_text(row.get("content"))
        meta = row.get("shutdown") or {}
        source = str(row.get("sub_source_type") or "")
        source_kind = str(meta.get("source_kind") or "media")
        raw_url = str(meta.get("source_link") or row.get("url") or "")
        safe_url = sanitize_candidate_url(raw_url)
        if not safe_url or not safe_url.startswith("https://"):
            decisions.append(
                {"index": idx, "source": source, "title": title, "url": raw_url, "status": "excluded", "reason": "invalid_https_url"}
            )
            continue

        evidence = content or title
        clean_urls[idx] = safe_url
        evidence_texts[idx] = evidence

        if source_kind != "registry":
            noise = shutdown_noise_reason(title, content)
            if noise:
                decisions.append(
                    {"index": idx, "source": source, "title": title, "url": safe_url, "status": "excluded", "reason": noise}
                )
                continue

        decisions.append(
            {
                "index": idx,
                "source": source,
                "sourceKind": source_kind,
                "title": title,
                "url": safe_url,
                "status": "pending",
                "reason": "",
            }
        )
        if source_kind == "registry":
            registry_indices.add(idx)
        else:
            screen_docs[idx] = [source, title[:180], evidence[:360]]

    screens: dict[int, Any] = {}
    deep_docs: dict[int, dict[str, Any]] = {}
    votes: dict[int, dict[str, Any]] = {}

    if use_llm and analyst is not None:
        if screen_docs:
            screens = analyst.batch(screen_docs, deep=False)
        for idx, dec in enumerate(decisions):
            if dec["status"] != "pending":
                continue
            row = rows[idx]
            meta = row.get("shutdown") or {}
            if idx in registry_indices:
                deep_docs[idx] = {
                    "source": dec["source"],
                    "sourceKind": "registry",
                    "title": dec["title"],
                    "structured": {
                        "product": meta.get("product"),
                        "vendor": meta.get("vendor"),
                        "effectiveDate": meta.get("effective_date"),
                        "announcedDate": meta.get("announced_date"),
                        "replacement": meta.get("replacement"),
                    },
                    "evidence": evidence_texts[idx][:2000],
                }
            else:
                scr = screens.get(idx)
                if scr is not None:
                    dec["screen"] = {"priority": scr[0], "label": scr[1], "productHint": scr[2]}
                    if scr[0] < 3 or scr[1] in ("噪声", "无关"):
                        dec.update(status="excluded", reason=f"screen_{scr[1]}")
                        continue
                deep_docs[idx] = {
                    "source": dec["source"],
                    "sourceKind": dec["sourceKind"],
                    "title": dec["title"],
                    "structured": {
                        "effectiveDateHint": meta.get("effective_date"),
                        "announcedDateHint": meta.get("announced_date"),
                    },
                    "evidence": evidence_texts[idx][:2000],
                }
        if deep_docs:
            votes = analyst.batch(deep_docs, deep=True)

    verified_buckets: dict[str, list[dict[str, Any]]] = {
        "closed_today": [],
        "announced_today": [],
        "upcoming_soon": [],
    }
    candidates: list[dict[str, Any]] = []

    for idx, dec in enumerate(decisions):
        if dec["status"] != "pending":
            continue
        row = rows[idx]
        meta = row.get("shutdown") or {}
        source_kind = dec["sourceKind"]
        evidence = evidence_texts[idx]
        safe_url = clean_urls[idx]

        vote = votes.get(idx)
        verification_mode = "llm_verified"
        if vote is None:
            if not use_llm or source_kind == "registry":
                vote = _deterministic_vote(row, day, evidence)
                verification_mode = "registry_structured" if source_kind == "registry" else "deterministic_preview"
            else:
                # LLM deep pass did not return a valid verbatim vote: park as candidate, never fabricate verified.
                dec.update(status="candidate", reason="deep_review_missing_or_invalid_quote")
                candidates.append(
                    _candidate_record(
                        row,
                        url=safe_url,
                        reason="待人工核验：深度复核未返回有效原文引证",
                        target_day=day,
                        reviewed_iso=reviewed_iso,
                    )
                )
                continue

        if not valid_shutdown_vote(vote, {"evidence": evidence}):
            dec.update(status="excluded", reason="invalid_vote_contract")
            continue

        if not vote["isShutdown"]:
            dec.update(status="excluded", reason=f"llm_rejected:{vote['reason'][:80]}")
            continue

        # Rumors from non-official/non-registry channels never enter verified catalog.
        if source_kind not in ("official", "registry") and is_rumor_only(f"{dec['title']} {evidence}"):
            dec.update(status="candidate", reason="unconfirmed_rumor")
            candidates.append(
                _candidate_record(
                    row,
                    url=safe_url,
                    reason="待核实传闻：尚无官方停服公告",
                    target_day=day,
                    reviewed_iso=reviewed_iso,
                )
            )
            continue

        eff = parse_iso_date(vote.get("effectiveDate")) or parse_iso_date(meta.get("effective_date"))
        ann = parse_iso_date(vote.get("announcedDate")) or parse_iso_date(meta.get("announced_date"))
        classification = classify_shutdown_event(day, eff, ann, upcoming_days=upcoming_days)
        event_type = classification["eventType"]

        if event_type == "out_of_window":
            dec.update(
                status="excluded",
                reason="out_of_window",
                effectiveDate=eff.isoformat() if eff else None,
                announcedDate=ann.isoformat() if ann else None,
            )
            continue

        # Community leads without an explicit date stay in candidates for human confirmation.
        if source_kind == "community" and eff is None and ann != day:
            dec.update(status="candidate", reason="community_missing_dates")
            candidates.append(
                _candidate_record(
                    row,
                    url=safe_url,
                    reason="社区线索缺少明确关停/公告日期，待核实",
                    target_day=day,
                    reviewed_iso=reviewed_iso,
                )
            )
            continue

        anchor_date = (eff or ann or day).isoformat()
        entry = {
            "id": shutdown_item_id(vote["productName"], event_type, anchor_date),
            "productName": vote["productName"].strip(),
            "vendor": vote.get("vendor", "").strip(),
            "category": vote["category"],
            "categoryLabel": CATEGORY_LABELS[vote["category"]],
            "eventType": event_type,
            "statusLabel": classification["statusLabel"],
            "sameDayAnnouncement": classification["sameDayAnnouncement"],
            "effectiveDate": eff.isoformat() if eff else None,
            "announcedDate": ann.isoformat() if ann else None,
            "countdownDays": classification["countdownDays"],
            "severity": vote["severity"],
            "reason": vote["reason"].strip(),
            "migration": vote["migration"].strip(),
            "evidenceQuote": vote["evidenceQuote"].strip(),
            "evidenceUrl": safe_url,
            "source": dec["source"],
            "sourceKind": source_kind,
            "sources": [dec["source"]],
            "verification": verification_mode,
            "reviewedAt": reviewed_iso,
        }
        verified_buckets[event_type].append(entry)
        dec.update(
            status="verified",
            eventType=event_type,
            productName=entry["productName"],
            effectiveDate=entry["effectiveDate"],
            announcedDate=entry["announcedDate"],
            countdownDays=entry["countdownDays"],
            severity=entry["severity"],
        )

    closed_today = _dedupe_verified(verified_buckets["closed_today"])
    announced_today = _dedupe_verified(verified_buckets["announced_today"])
    upcoming_soon = _dedupe_verified(verified_buckets["upcoming_soon"])

    # Remove candidates that overlap verified products or URLs.
    verified_urls = {
        it["evidenceUrl"] for bucket in (closed_today, announced_today, upcoming_soon) for it in bucket
    }
    verified_keys = {
        normalize_product_key(it["productName"], it.get("vendor", ""))
        for bucket in (closed_today, announced_today, upcoming_soon)
        for it in bucket
    }
    clean_candidates = []
    seen_cand_urls: set[str] = set()
    for cand in candidates:
        ckey = normalize_product_key(cand["productName"])
        if cand["url"] in verified_urls or cand["url"] in seen_cand_urls or (ckey and ckey in verified_keys):
            continue
        seen_cand_urls.add(cand["url"])
        clean_candidates.append(cand)

    catalog = {
        "version": 1,
        "date": day.isoformat(),
        "timezone": "Asia/Shanghai",
        "checkedAt": reviewed_iso,
        "collectedAt": reviewed_iso,
        "counts": {
            "closedToday": len(closed_today),
            "announcedToday": len(announced_today),
            "upcomingSoon": len(upcoming_soon),
            "candidates": len(clean_candidates),
        },
        "closedToday": closed_today,
        "announcedToday": announced_today,
        "upcomingSoon": upcoming_soon,
        "candidates": clean_candidates,
    }

    stats = {
        "total": len(rows),
        "screened": len(screens),
        "deepReviewed": len(deep_docs),
        "validVotes": len(votes),
        "closedToday": len(closed_today),
        "announcedToday": len(announced_today),
        "upcomingSoon": len(upcoming_soon),
        "candidates": len(clean_candidates),
        "llmCalls": analyst.calls if analyst else 0,
        "llmCacheHits": analyst.hits if analyst else 0,
        "llmFailures": analyst.failures if analyst else 0,
        "byStatus": dict(Counter(d["status"] for d in decisions)),
    }
    return catalog, decisions, stats


def render_markdown_summary(catalog: dict[str, Any]) -> str:
    """Render a concise Chinese daily report for GitHub Step Summary and operators."""
    counts = catalog["counts"]
    lines = [
        f"## 今日产品关闭追踪 · {catalog['date']} ({catalog['timezone']})",
        "",
        f"- **今日正式关停**：`{counts['closedToday']}` 项",
        f"- **今日新宣布停服**：`{counts['announcedToday']}` 项",
        f"- **未来 14 天即将关停**：`{counts['upcomingSoon']}` 项",
        f"- **待人工核验线索**：`{counts['candidates']}` 项",
        "",
    ]

    def emit_section(heading: str, items: list[dict[str, Any]]) -> None:
        lines.append(f"### {heading}")
        if not items:
            lines.append("_今日暂无核验记录。_")
            lines.append("")
            return
        lines.append("| 产品 | 分类 | 状态 / 倒计时 | 关停日 | 宣布日 | 摘要与迁移建议 | 原文证据 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for it in items:
            cd = f"倒计时 {it['countdownDays']} 天" if isinstance(it["countdownDays"], int) and it["countdownDays"] > 0 else it["statusLabel"]
            vendor = f" ({it['vendor']})" if it.get("vendor") else ""
            summary = f"{it['reason']}；迁移：{it['migration']}".replace("|", "/")
            quote = it["evidenceQuote"].replace("|", "/")[:60]
            lines.append(
                f"| **{it['productName']}**{vendor} | {it['categoryLabel']} | {cd} | "
                f"{it['effectiveDate'] or '待定'} | {it['announcedDate'] or '-'} | {summary} | "
                f"[{quote}]({it['evidenceUrl']}) |"
            )
        lines.append("")

    emit_section("1. 今日正式关停 (Closed Today)", catalog["closedToday"])
    emit_section("2. 今日新宣布停服 (Announced Today)", catalog["announcedToday"])
    emit_section("3. 未来 14 天即将关停预警 (Upcoming Soon)", catalog["upcomingSoon"])

    if catalog["candidates"]:
        lines.append("### 4. 待核验线索 (Candidates)")
        for cand in catalog["candidates"][:20]:
            lines.append(f"- [{cand['title']}]({cand['url']}) — `{cand['source']}` · {cand['note']}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"
