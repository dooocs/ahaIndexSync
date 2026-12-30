"""Evaluate and backfill 今日新东西 (novelty spotlight) onto an existing published display_items edition."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from stages.novelty_rules import is_daily_new_thing_row, pin_daily_new_thing_first
from stages.novelty_spotlight import run_novelty_spotlight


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


def backfill_novelty_for_edition(
    sb: Any,
    config: Any,
    *,
    snapshot_date: str | None = None,
    table_suffix: str = "",
    force: bool = False,
) -> dict[str, Any]:
    from infra.db import table_names

    raw_table, _, display_table, _ = table_names(table_suffix)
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

    if not force and any(is_daily_new_thing_row(r) for r in display_rows):
        existing_winner = next(r for r in display_rows if is_daily_new_thing_row(r))
        return {
            "snapshot_date": target_date,
            "total": len(display_rows),
            "already_present": True,
            "winner_item_id": existing_winner.get("processed_item_id"),
        }

    pids = [str(r["processed_item_id"]) for r in display_rows if r.get("processed_item_id")]
    raw_map: dict[str, dict[str, Any]] = {}
    for i in range(0, len(pids), 100):
        chunk = pids[i : i + 100]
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
    for row in display_rows:
        pid = str(row["processed_item_id"])
        raw_info = raw_map.get(pid) or {}
        row_extra = _parse_json_dict(row.get("extra"))
        # Clear previous daily_new_thing flags when force-recomputing
        row_extra.pop("daily_new_thing", None)
        enr = _parse_json_dict(row_extra.get("enrichment"))
        enr.pop("novelty", None)
        row_extra["enrichment"] = enr
        row["extra"] = row_extra

        merged_extra = {**_parse_json_dict(raw_info.get("extra")), **row_extra}
        merged_metrics = {
            **_parse_json_dict(raw_info.get("raw_metrics")),
            **_parse_json_dict(row.get("raw_metrics")),
        }
        candidates.append({
            "item_id": pid,
            "processed_item_id": pid,
            "raw_title": raw_info.get("title") or row.get("processed_title") or "",
            "processed_title": row.get("processed_title") or "",
            "summary": row.get("summary") or "",
            "source_name": row.get("source_name") or "",
            "content_type": row.get("content_type") or "",
            "original_url": row.get("original_url") or "",
            "tags": row.get("tags") or [],
            "aha_index": float(row.get("aha_index") or 0.7),
            "raw_metrics": merged_metrics,
            "extra": merged_extra,
        })

    stats = run_novelty_spotlight(
        sb,
        config,
        candidates,
        table_suffix,
        snapshot_date=target_date,
    )
    cand_by_pid = {str(c["item_id"]): c for c in candidates}

    # Sync updated novelty enrichments back onto display_rows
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

    reordered = pin_daily_new_thing_first(display_rows)

    # Two-phase rank update to respect UNIQUE (snapshot_date, rank) on display_items
    for idx, row in enumerate(reordered, start=1):
        sb.table(display_table).update({"rank": 1000 + idx}).eq("id", row["id"]).execute()
    for row in reordered:
        sb.table(display_table).update({
            "rank": row["rank"],
            "extra": row.get("extra") or {},
        }).eq("id", row["id"]).execute()

    if not table_suffix and reordered:
        top = reordered[0]
        sb.table("daily_archives").update({
            "top_story_title": top.get("processed_title"),
            "top_story_source": top.get("source_name"),
        }).eq("snapshot_date", target_date).execute()

    return {
        "snapshot_date": target_date,
        "total": len(reordered),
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
