"""Backfill full-text content_digest onto an existing published display_items edition."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
import json
import os
import sys
import time
from typing import Any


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


def backfill_edition(
    sb: Any,
    config: Any,
    *,
    snapshot_date: str | None = None,
    table_suffix: str = "",
    force: bool = False,
    max_workers: int = 5,
    timeout_s: int = 300,
) -> dict[str, Any]:
    from enrichers.content_digest import ContentDigestEnricher
    from infra.db import item_enrichments_table, table_names

    t_start = time.monotonic()
    raw_table, _, display_table, _ = table_names(table_suffix)
    ie_table = item_enrichments_table(table_suffix)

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
    print(
        f"[backfill] snapshot_date={target_date} display_rows={len(display_rows)} force={force}",
        flush=True,
    )
    if not display_rows:
        return {
            "snapshot_date": target_date,
            "total": 0,
            "updated": 0,
            "skipped": 0,
            "failed": 0,
            "timed_out": False,
        }

    pids = [str(r["processed_item_id"]) for r in display_rows if r.get("processed_item_id")]
    raw_map: dict[str, dict[str, Any]] = {}
    for i in range(0, len(pids), 100):
        chunk = pids[i : i + 100]
        raw_rows = (
            sb.table(raw_table)
            .select("id, title, extra")
            .in_("id", chunk)
            .execute()
            .data
            or []
        )
        for rr in raw_rows:
            raw_map[str(rr["id"])] = rr

    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    enricher = ContentDigestEnricher(sb, config, api_key=api_key, table_suffix=table_suffix)
    prompt_cfg = enricher._resolve_prompt_cfg()
    print(
        f"[backfill] model={prompt_cfg.model} base_url={prompt_cfg.model_base_url} raw_rows={len(raw_map)}",
        flush=True,
    )

    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    skipped = 0
    already_enriched = 0
    for row in display_rows:
        pid = str(row["processed_item_id"])
        row_extra = _parse_json_dict(row.get("extra"))
        existing_enrich = _parse_json_dict(row_extra.get("enrichment"))
        if not force and existing_enrich.get("content_digest"):
            skipped += 1
            already_enriched += 1
            continue

        raw_info = raw_map.get(pid) or {}
        raw_extra = _parse_json_dict(raw_info.get("extra"))
        merged_extra = {**raw_extra, **row_extra}
        cand = {
            "item_id": pid,
            "processed_item_id": pid,
            "raw_title": raw_info.get("title") or row.get("processed_title") or "",
            "processed_title": row.get("processed_title") or "",
            "source_name": row.get("source_name") or "",
            "content_type": row.get("content_type") or "",
            "original_url": row.get("original_url") or "",
            "extra": merged_extra,
        }
        if not enricher.applies_to(cand):
            skipped += 1
            continue
        candidates.append((row, cand))

    print(
        f"[backfill] candidates={len(candidates)} skipped={skipped} (already_enriched={already_enriched})",
        flush=True,
    )
    if not candidates:
        return {
            "snapshot_date": target_date,
            "total": len(display_rows),
            "updated": 0,
            "skipped": skipped,
            "already_enriched": already_enriched,
            "failed": 0,
            "timed_out": False,
        }

    enricher.preload([c for _, c in candidates], target_date)
    print(f"[backfill] preloaded bodies={len(enricher._body_cache)}", flush=True)

    updated = 0
    failed = 0
    timed_out = False
    deadline = time.monotonic() + max(30, timeout_s)

    pool = ThreadPoolExecutor(max_workers=max(1, max_workers))
    try:
        future_map = {pool.submit(enricher.run, cand): (row, cand) for row, cand in candidates}
        pending = set(future_map.keys())
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                failed += len(pending)
                print(f"⏰ [backfill] deadline reached with {len(pending)} pending tasks", flush=True)
                break
            try:
                done_iter = as_completed(pending, timeout=min(remaining, 95.0))
                fut = next(done_iter)
            except FuturesTimeoutError:
                if time.monotonic() >= deadline:
                    timed_out = True
                    failed += len(pending)
                    print(f"⏰ [backfill] timeout with {len(pending)} pending tasks", flush=True)
                    break
                continue

            pending.discard(fut)
            row, cand = future_map[fut]
            pid = cand["item_id"]
            try:
                res = fut.result(timeout=1.0)
            except Exception as exc:
                print(f"  ⚠️ [backfill] {pid} failed: {exc}", flush=True)
                failed += 1
                continue
            if not res or not res.data:
                print(f"  ⏭️ [backfill] {pid} returned empty digest", flush=True)
                skipped += 1
                continue

            ie_row = {
                "item_id": pid,
                "snapshot_date": target_date,
                "enrichment_type": res.enrichment_type,
                "enricher_name": res.enricher_name,
                "data": res.data,
            }
            sb.table(ie_table).upsert([ie_row], on_conflict="item_id,snapshot_date,enrichment_type").execute()

            row_extra = _parse_json_dict(row.get("extra"))
            enrichment_obj = _parse_json_dict(row_extra.get("enrichment"))
            enrichment_obj["content_digest"] = res.data
            row_extra["enrichment"] = enrichment_obj
            sb.table(display_table).update({"extra": row_extra}).eq("id", row["id"]).execute()
            updated += 1
            print(
                f"  ✅ [backfill] ({updated}/{len(candidates)}) {pid} fidelity={res.data.get('source_fidelity')} "
                f"pts={len(res.data.get('key_points') or [])} (+{time.monotonic() - t_start:.1f}s)",
                flush=True,
            )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return {
        "snapshot_date": target_date,
        "total": len(display_rows),
        "updated": updated,
        "skipped": skipped,
        "already_enriched": already_enriched,
        "failed": failed,
        "timed_out": timed_out,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill content_digest onto an existing display_items edition.")
    parser.add_argument("--date", default="", help="Target snapshot_date (YYYY-MM-DD); defaults to latest edition.")
    parser.add_argument("--suffix", default="", help="Optional table suffix (e.g. _test).")
    parser.add_argument("--force", action="store_true", help="Recompute even if content_digest already exists.")
    parser.add_argument("--timeout", type=int, default=300, help="Hard wall-clock timeout in seconds.")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv
    from infra.db import make_supabase_client
    from pipeline.config_loader import load_config

    load_dotenv()
    sb = make_supabase_client()
    config = load_config(sb)
    summary = backfill_edition(
        sb,
        config,
        snapshot_date=args.date or None,
        table_suffix=args.suffix,
        force=args.force,
        timeout_s=args.timeout,
    )
    print(f"[CONTENT DIGEST BACKFILL] {json.dumps(summary, ensure_ascii=False)}", flush=True)
    if summary.get("timed_out"):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
