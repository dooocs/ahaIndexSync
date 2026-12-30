"""Evaluate and backfill 今日新东西 (novelty spotlight) onto an existing published display_items edition."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from stages.novelty_rules import is_daily_new_thing_row, pin_daily_new_thing_first
from stages.novelty_spotlight import LlmFn, RepoMetaFn, SearchFn, run_novelty_spotlight
from stages.quality_gates import evaluate_content_hygiene, sanitize_candidate_url


def _parse_json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _resolve_table_names(suffix: str = "") -> tuple[str, str, str, str]:
    try:
        from infra.db import table_names

        return table_names(suffix)
    except ModuleNotFoundError:
        s = suffix or ""
        return f"raw_items{s}", f"processed_items{s}", f"display_items{s}", f"items_content{s}"


def _fetch_all_processed_for_date(sb: Any, processed_table: str, target_date: str) -> list[dict[str, Any]]:
    query = sb.table(processed_table).select("*").eq("snapshot_date", target_date).order("item_id")
    if hasattr(query, "range") and not callable(getattr(query.execute, "assert_called", None)):
        try:
            from infra.db import pages

            return list(pages(query))
        except ModuleNotFoundError:
            pass
    return list(query.execute().data or [])


def _load_existing_enrichments_for_item(sb: Any, pid: str, table_suffix: str) -> dict[str, Any]:
    ie_table = f"item_enrichments{table_suffix}"
    enrichment: dict[str, Any] = {}
    try:
        rows = (
            sb.table(ie_table)
            .select("enrichment_type, data")
            .eq("item_id", pid)
            .execute()
            .data
            or []
        )
    except Exception:
        return enrichment

    by_type: dict[str, dict[str, Any]] = {}
    for r in rows:
        etype = str(r.get("enrichment_type") or "")
        data = _parse_json_dict(r.get("data"))
        if etype and data:
            by_type[etype] = data

    if comments := by_type.get("comments"):
        for k in ("sentiment", "comment_count", "core_debate", "top_insights", "top_comments_raw", "alternatives"):
            if k in comments:
                enrichment[k] = comments[k]
    if eco := by_type.get("ecosystem"):
        for k in ("maturity", "ecosystem_position", "unique_value", "competitors", "saas_potential", "saas_angle"):
            if eco.get(k) is not None:
                enrichment[k] = eco[k]
    if v2ex := by_type.get("v2ex_digest"):
        enrichment["v2ex_digest"] = v2ex
    if digest := by_type.get("content_digest"):
        enrichment["content_digest"] = digest
    if nov := by_type.get("novelty"):
        enrichment["novelty"] = nov
    return enrichment


def _build_promoted_display_row(
    proc_row: dict[str, Any],
    winner_novelty: dict[str, Any],
    target_date: str,
    existing_enrichment: dict[str, Any],
) -> dict[str, Any]:
    pid = str(proc_row.get("item_id") or proc_row.get("processed_item_id") or "")
    raw_aha = proc_row.get("aha_index")
    try:
        aha_val = float(raw_aha) if raw_aha is not None else 0.8
    except (TypeError, ValueError):
        aha_val = 0.8
    nov_score = winner_novelty.get("novelty_score")
    if isinstance(nov_score, (int, float)):
        aha_val = max(aha_val, round(min(1.0, max(0.0, float(nov_score) / 100.0)), 2))
    aha_val = round(min(1.0, max(0.0, aha_val)), 2)

    extra = _parse_json_dict(proc_row.get("extra"))
    enr = {**_parse_json_dict(extra.get("enrichment")), **existing_enrichment}
    enr["novelty"] = winner_novelty
    extra["enrichment"] = enr
    extra["daily_new_thing"] = True

    return {
        "processed_item_id": pid,
        "snapshot_date": target_date,
        "source_name": str(proc_row.get("source_name") or "Unknown"),
        "content_type": str(proc_row.get("content_type") or "article"),
        "original_url": str(proc_row.get("original_url") or ""),
        "author": proc_row.get("author"),
        "processed_title": proc_row.get("processed_title") or proc_row.get("raw_title") or winner_novelty.get("term"),
        "summary": proc_row.get("summary") or winner_novelty.get("why_new") or winner_novelty.get("one_liner"),
        "category": proc_row.get("category"),
        "tags": proc_row.get("tags") or [],
        "keywords": proc_row.get("keywords") or [],
        "aha_index": aha_val,
        "expert_insight": proc_row.get("expert_insight") or winner_novelty.get("why_new"),
        "display_metrics": proc_row.get("display_metrics"),
        "raw_metrics": proc_row.get("raw_metrics"),
        "rank": 1,
        "model": proc_row.get("model"),
        "rank_group": "今日新东西",
        "extra": extra,
    }


def backfill_novelty_for_edition(
    sb: Any,
    config: Any,
    *,
    snapshot_date: str | None = None,
    table_suffix: str = "",
    force: bool = False,
    search_fn: SearchFn | None = None,
    repo_meta_fn: RepoMetaFn | None = None,
    llm_fn: LlmFn | None = None,
) -> dict[str, Any]:
    raw_table, processed_table, display_table, _ = _resolve_table_names(table_suffix)
    target_date = (snapshot_date or "").strip()
    if not target_date:
        latest = (
            sb.table(display_table)
            .select("snapshot_date")
            .order("snapshot_date", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        if not latest:
            raise RuntimeError(f"No editions found in {display_table}")
        target_date = str(latest[0]["snapshot_date"])

    display_rows = (
        sb.table(display_table)
        .select("*")
        .eq("snapshot_date", target_date)
        .order("rank")
        .execute()
        .data
        or []
    )
    if not display_rows:
        return {"snapshot_date": target_date, "total": 0, "winner_item_id": None}

    had_previous_spotlight = any(is_daily_new_thing_row(r) for r in display_rows)
    if not force and had_previous_spotlight:
        existing_winner = next(r for r in display_rows if is_daily_new_thing_row(r))
        return {
            "snapshot_date": target_date,
            "total": len(display_rows),
            "already_present": True,
            "winner_item_id": existing_winner.get("processed_item_id"),
        }

    # Load the FULL processed_items pool for target_date (matching runner.py Stage 3c),
    # not just the 25-30 already-ranked mainstream display_items!
    min_aha = float(config.get_param("coarse_filter_min_aha", 0.25))
    max_age_days = int(config.get_param("coarse_filter_max_age_days", 7))
    min_hn_stars = int(config.get_param("coarse_filter_min_hn_github_stars", 50))

    processed_rows = _fetch_all_processed_for_date(sb, processed_table, target_date)
    processed_by_pid: dict[str, dict[str, Any]] = {}
    seen_urls: dict[str, str] = {}

    for pr in processed_rows:
        pid = str(pr.get("item_id") or "")
        if not pid:
            continue
        cleaned_url = sanitize_candidate_url(str(pr.get("original_url") or ""))
        if not cleaned_url:
            continue
        pr["original_url"] = cleaned_url
        ok_hygiene, _ = evaluate_content_hygiene(
            pr,
            reference_date=target_date,
            max_age_days=max_age_days,
            min_hn_github_stars=min_hn_stars,
        )
        if not ok_hygiene:
            continue
        if float(pr.get("aha_index") or 0.0) < min_aha:
            continue
        pr_extra = _parse_json_dict(pr.get("extra"))
        if pr_extra.get("link_accessible") is False:
            continue
        prev_pid = seen_urls.get(cleaned_url)
        if prev_pid:
            prev_aha = float(processed_by_pid[prev_pid].get("aha_index") or 0.0)
            if float(pr.get("aha_index") or 0.0) <= prev_aha:
                continue
            processed_by_pid.pop(prev_pid, None)
        seen_urls[cleaned_url] = pid
        processed_by_pid[pid] = pr

    display_by_pid: dict[str, dict[str, Any]] = {}
    for row in display_rows:
        pid = str(row["processed_item_id"])
        row_extra = _parse_json_dict(row.get("extra"))
        row_extra.pop("daily_new_thing", None)
        enr = _parse_json_dict(row_extra.get("enrichment"))
        enr.pop("novelty", None)
        row_extra["enrichment"] = enr
        row["extra"] = row_extra
        display_by_pid[pid] = row

    all_pids = sorted(set(processed_by_pid.keys()) | set(display_by_pid.keys()))
    raw_map: dict[str, dict[str, Any]] = {}
    for i in range(0, len(all_pids), 100):
        chunk = all_pids[i : i + 100]
        raw_rows = (
            sb.table(raw_table)
            .select("id, title, extra, raw_metrics")
            .in_("id", chunk)
            .execute()
            .data
            or []
        )
        for rr in raw_rows:
            raw_map[str(rr["id"])] = rr

    candidates: list[dict[str, Any]] = []
    for pid in all_pids:
        disp = display_by_pid.get(pid)
        proc = processed_by_pid.get(pid)
        base = disp or proc or {}
        raw_info = raw_map.get(pid) or {}
        merged_extra = {
            **_parse_json_dict(raw_info.get("extra")),
            **_parse_json_dict((proc or {}).get("extra")),
            **_parse_json_dict((disp or {}).get("extra")),
        }
        merged_metrics = {
            **_parse_json_dict(raw_info.get("raw_metrics")),
            **_parse_json_dict((proc or {}).get("raw_metrics")),
            **_parse_json_dict((disp or {}).get("raw_metrics")),
        }
        candidates.append({
            "item_id": pid,
            "processed_item_id": pid,
            "raw_title": raw_info.get("title") or (proc or {}).get("raw_title") or base.get("processed_title") or "",
            "processed_title": base.get("processed_title") or "",
            "summary": base.get("summary") or "",
            "source_name": base.get("source_name") or "",
            "content_type": base.get("content_type") or "",
            "original_url": base.get("original_url") or "",
            "tags": base.get("tags") or [],
            "aha_index": float(base.get("aha_index") or 0.7),
            "raw_metrics": merged_metrics,
            "extra": merged_extra,
        })

    print(
        f"[backfill_novelty] snapshot_date={target_date} display_rows={len(display_rows)} "
        f"processed_pool={len(processed_by_pid)} merged_candidates={len(candidates)}",
        flush=True,
    )

    stats = run_novelty_spotlight(
        sb,
        config,
        candidates,
        table_suffix,
        snapshot_date=target_date,
        search_fn=search_fn,
        repo_meta_fn=repo_meta_fn,
        llm_fn=llm_fn,
    )
    winner_pid = str(stats.get("winner_item_id") or "").strip()
    winner_novelty = _parse_json_dict(stats.get("winner_novelty"))
    cand_by_pid = {str(c["item_id"]): c for c in candidates}

    # Sync any verified novelty enrichments onto existing display_rows
    for row in display_rows:
        pid = str(row["processed_item_id"])
        cand = cand_by_pid.get(pid)
        if not cand:
            continue
        cand_extra = _parse_json_dict(cand.get("extra"))
        cand_nov = _parse_json_dict(_parse_json_dict(cand_extra.get("enrichment")).get("novelty"))
        row_extra = _parse_json_dict(row.get("extra"))
        row_enr = _parse_json_dict(row_extra.get("enrichment"))
        if cand_nov:
            row_enr["novelty"] = cand_nov
            row_extra["enrichment"] = row_enr
            if cand_nov.get("is_daily_new_thing"):
                row_extra["daily_new_thing"] = True
        row["extra"] = row_extra

    promoted_from_processed = False
    if not winner_pid:
        if had_previous_spotlight:
            for row in display_rows:
                sb.table(display_table).update({"extra": row.get("extra") or {}}).eq("id", row["id"]).execute()
        return {
            "snapshot_date": target_date,
            "total": len(display_rows),
            "candidate_pool": len(candidates),
            "promoted_from_processed": False,
            **stats,
        }

    if winner_pid in display_by_pid:
        reordered = pin_daily_new_thing_first(display_rows)
        for idx, row in enumerate(reordered, start=1):
            sb.table(display_table).update({"rank": 1000 + idx}).eq("id", row["id"]).execute()
        for row in reordered:
            sb.table(display_table).update({
                "rank": row["rank"],
                "extra": row.get("extra") or {},
            }).eq("id", row["id"]).execute()
        final_rows = reordered
    else:
        proc_winner = processed_by_pid.get(winner_pid) or cand_by_pid[winner_pid]
        existing_enr = _load_existing_enrichments_for_item(sb, winner_pid, table_suffix)
        if "content_digest" not in existing_enr and os.getenv("DEEPSEEK_API_KEY", "").strip():
            try:
                from enrichers.content_digest import ContentDigestEnricher

                digest_enricher = ContentDigestEnricher(
                    sb,
                    config,
                    api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
                    table_suffix=table_suffix,
                )
                digest_enricher.preload([cand_by_pid[winner_pid]], target_date)
                digest_res = digest_enricher.run(cand_by_pid[winner_pid])
                if digest_res and isinstance(digest_res.data, dict) and digest_res.data:
                    existing_enr["content_digest"] = digest_res.data
                    sb.table(f"item_enrichments{table_suffix}").upsert(
                        [{
                            "item_id": winner_pid,
                            "snapshot_date": target_date,
                            "enrichment_type": "content_digest",
                            "enricher_name": digest_res.enricher_name,
                            "data": digest_res.data,
                        }],
                        on_conflict="item_id,snapshot_date,enrichment_type",
                    ).execute()
            except Exception as exc:
                print(f"  ⚠️ [backfill_novelty] 补充首条原文精要跳过: {exc}")

        promoted_row = _build_promoted_display_row(proc_winner, winner_novelty, target_date, existing_enr)
        promoted_from_processed = True

        # Phase 1: move existing display_rows out of ranks 1..N+1
        for idx, row in enumerate(display_rows, start=1):
            sb.table(display_table).update({"rank": 1000 + idx}).eq("id", row["id"]).execute()
        # Phase 2a: insert promoted 今日新东西 winner directly at rank = 1
        sb.table(display_table).insert(promoted_row).execute()
        # Phase 2b: assign ranks 2..N+1 to existing rows
        for offset, row in enumerate(display_rows, start=2):
            row["rank"] = offset
            sb.table(display_table).update({
                "rank": offset,
                "extra": row.get("extra") or {},
            }).eq("id", row["id"]).execute()
        final_rows = [promoted_row, *display_rows]

    if not table_suffix and final_rows:
        top = final_rows[0]
        sb.table("daily_archives").update({
            "item_count": len(final_rows),
            "top_story_title": top.get("processed_title"),
            "top_story_source": top.get("source_name"),
        }).eq("snapshot_date", target_date).execute()

    return {
        "snapshot_date": target_date,
        "total": len(final_rows),
        "candidate_pool": len(candidates),
        "promoted_from_processed": promoted_from_processed,
        **stats,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill 今日新东西 novelty spotlight onto an existing edition.")
    parser.add_argument("--date", default="", help="Target snapshot_date (YYYY-MM-DD); defaults to latest edition.")
    parser.add_argument("--suffix", default="", help="Optional table suffix (e.g. _test).")
    parser.add_argument("--force", action="store_true", help="Recompute even if 今日新东西 already exists.")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv
    from infra.db import make_supabase_client
    from pipeline.config_loader import load_config

    load_dotenv()
    sb = make_supabase_client()
    config = load_config(sb)
    summary = backfill_novelty_for_edition(
        sb,
        config,
        snapshot_date=args.date or None,
        table_suffix=args.suffix,
        force=args.force,
    )
    print(f"[NOVELTY SPOTLIGHT BACKFILL] {json.dumps(summary, ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
