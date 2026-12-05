"""Verify the dated Octopus projection before changing the day's ranking."""

from __future__ import annotations

import hashlib
import os
import time


def require_handoff(sb, snapshot_date: str, suffix: str) -> int:
    slug = "aha_daily_handoff" + suffix
    pipeline = sb.table("octp_pipelines").select("id").eq("slug", slug).limit(1).execute().data
    if not pipeline:
        raise RuntimeError(f"Missing Octopus subscription {slug}")
    deadline = time.monotonic() + int(os.getenv("OCTOPUS_WAIT_SECONDS", "0"))
    while True:
        runs = (
            sb.table("octp_pipeline_runs")
            .select("status,summary")
            .eq("pipeline_id", pipeline[0]["id"])
            .eq("summary->>snapshot_date", snapshot_date)
            .order("started_at", desc=True)
            .limit(1)
            .execute()
            .data
        )
        if runs and runs[0]["status"] != "running":
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(30, remaining))
    summary = runs[0]["summary"] if runs else {}
    count = summary.get("handed_off", 0)
    if not runs or runs[0]["status"] != "success" or not summary.get("collection_only") or count <= 0:
        raise RuntimeError(f"No completed Octopus input for {slug} on {snapshot_date}")
    ids = []
    page_size = 500
    while True:
        page = (
            sb.table("raw_items" + suffix)
            .select(f"id,items_content{suffix}!inner(item_id)")
            .eq("snapshot_date", snapshot_date)
            .eq("scraper_slug", "octopus")
            .neq("content_type", "tweet_digest")
            .order("id")
            .range(len(ids), len(ids) + page_size - 1)
            .execute()
            .data
        )
        ids.extend(row["id"] for row in page)
        if len(page) < page_size:
            break
    digest = hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()
    if len(ids) != count or digest != summary.get("item_ids_sha256"):
        raise RuntimeError(
            f"Octopus receipt does not match the projected input for {slug} on {snapshot_date}"
        )
    return count
