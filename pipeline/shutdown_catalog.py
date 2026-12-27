"""Build the daily product shutdowns catalog (shutdowns.json), decisions log, and Markdown report."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
from typing import Any

from stages.deal_review import CN, instant
from stages.shutdown_analyst import ShutdownAnalyst
from stages.shutdown_research import render_markdown_summary, run_shutdown_research


def load_collection(sb: Any, day: date, *, history: bool = True) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load the latest completed Octopus shutdowns collection from consolidated Supabase."""
    enabled = (
        sb.table("octp_scraper_configs")
        .select("sub_source_type")
        .eq("enabled", True)
        .is_("archived_at", "null")
        .like("sub_source_type", "shutdowns_%")
        .execute()
        .data
    )
    channels = {r["sub_source_type"] for r in enabled if r["sub_source_type"].startswith("shutdowns_")}
    batches = (
        sb.table("octp_scrape_runs")
        .select("id,snapshot_date,started_at,finished_at,summary")
        .eq("summary->>collection_schedule", "shutdowns")
        .eq("summary->>write_supabase", "true")
        .in_("status", ["success", "partial"])
        .gte("snapshot_date", str(day - timedelta(days=1)))
        .lte("snapshot_date", str(day))
        .order("finished_at", desc=True)
        .limit(20)
        .execute()
        .data
    )
    batch = next(
        (
            r
            for r in batches
            if r.get("finished_at")
            and (not channels or channels.issubset(r.get("summary", {}).get("channels", [])))
        ),
        None,
    )
    if not batch:
        raise RuntimeError("没有可供核验的近期产品关闭采集批次，请先运行 octopus shutdown_sources")

    allowed_channels = channels or set(batch.get("summary", {}).get("channels", []))
    counts = {
        s["sub_source_type"]: s["written"]
        for s in batch["summary"].get("sites", [])
        if s["sub_source_type"] in allowed_channels and s["status"] == "success" and s["written"] > 0
    }
    rows: list[dict[str, Any]] = []
    if counts:
        while True:
            q = (
                sb.table("octp_raw_item_observations")
                .select("id,sub_source_type,title,url,content,context_content")
                .eq("snapshot_date", batch["snapshot_date"])
                .eq("extra->>source_tag", "产品关闭")
                .in_("sub_source_type", sorted(counts))
                .gte("updated_date", batch["started_at"])
                .lte("updated_date", batch["finished_at"])
                .order("sub_source_type")
                .order("id")
            )
            page = q.range(len(rows), len(rows) + 249).execute().data
            rows.extend(page)
            if len(page) < 250:
                break
    if Counter(r["sub_source_type"] for r in rows) != Counter(counts):
        raise RuntimeError("产品关闭采集批次与可读观测数量不一致，终止覆盖")
    for row in rows:
        row["shutdown"] = (row.pop("context_content") or {}).get("shutdown") or {}

    if history:
        existing = {(r["sub_source_type"], r["url"]) for r in rows}
        for prior in batches:
            if not prior.get("finished_at") or prior["finished_at"] >= batch["started_at"]:
                continue
            if instant(batch["finished_at"]) - instant(prior["finished_at"]) > timedelta(hours=24):
                continue
            old_sources = {
                s["sub_source_type"]
                for s in prior["summary"].get("sites", [])
                if s["sub_source_type"] in allowed_channels and s["status"] == "success" and s["written"] > 0
            }
            if not old_sources:
                continue
            older: list[dict[str, Any]] = []
            for offset in range(0, 2000, 250):
                page = (
                    sb.table("octp_raw_item_observations")
                    .select("id,sub_source_type,title,url,content,context_content")
                    .eq("snapshot_date", prior["snapshot_date"])
                    .eq("extra->>source_tag", "产品关闭")
                    .in_("sub_source_type", sorted(old_sources))
                    .gte("updated_date", prior["started_at"])
                    .lte("updated_date", prior["finished_at"])
                    .order("sub_source_type")
                    .order("id")
                    .range(offset, offset + 249)
                    .execute()
                    .data
                )
                older.extend(page)
                if len(page) < 250:
                    break
            for row in older:
                identity = (row["sub_source_type"], row["url"])
                if identity in existing:
                    continue
                existing.add(identity)
                row["shutdown"] = (row.pop("context_content") or {}).get("shutdown") or {}
                row["_prior"] = prior["id"]
                rows.append(row)
    return batch, rows


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        item = json.loads(stripped)
        ctx = item.pop("context_content", None) or {}
        if "shutdown" not in item:
            item["shutdown"] = ctx.get("shutdown") or {}
        rows.append(item)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify daily product shutdown observations")
    parser.add_argument("--date", type=date.fromisoformat, default=None, help="Beijing date YYYY-MM-DD")
    parser.add_argument("--output", type=Path, required=True, help="Output directory for shutdowns.json & reports")
    parser.add_argument("--cache", type=Path, default=None, help="Optional LLM cache file path")
    parser.add_argument("--input-jsonl", type=Path, default=None, help="Optional local JSONL input instead of Supabase")
    parser.add_argument("--no-llm", action="store_true", help="Run deterministic verification without LLM API calls")
    args = parser.parse_args(argv)

    now = datetime.now(CN)
    day = args.date or now.date()

    if args.input_jsonl is not None:
        batch = {"id": "local-jsonl", "snapshot_date": day.isoformat(), "finished_at": now.isoformat()}
        rows = load_jsonl(args.input_jsonl)
    else:
        from pipeline.runner import get_supabase

        batch, rows = load_collection(get_supabase(), day, history=True)

    checked = instant(batch["finished_at"])
    use_llm = not args.no_llm and bool(
        os.environ.get("DEEPSEEK_API_KEY")
        or os.environ.get("AHA_FAST_API_KEY")
        or os.environ.get("AHA_REASONING_API_KEY")
    )
    analyst = ShutdownAnalyst(now, args.cache) if use_llm else None
    catalog, decisions, stats = run_shutdown_research(rows, day, now, analyst, use_llm=use_llm)
    catalog["collectedAt"] = checked.isoformat()
    if analyst is not None:
        analyst.save()

    for row, dec in zip(rows, decisions):
        if row.get("_prior"):
            dec["replayedFrom"] = row["_prior"]
    stats["replayed"] = sum("_prior" in row for row in rows)
    stats["latest"] = len(rows) - stats["replayed"]

    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "shutdowns.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.output / "decisions.json").write_text(
        json.dumps({"batch": batch["id"], "stats": stats, "decisions": decisions}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    summary_md = render_markdown_summary(catalog)
    (args.output / "summary.md").write_text(summary_md, encoding="utf-8")

    print("产品关闭分析统计", json.dumps(stats, ensure_ascii=False))
    print(
        f"日期 {catalog['date']} · 今日正式关停 {catalog['counts']['closedToday']} · "
        f"今日新宣布 {catalog['counts']['announcedToday']} · 近期预告 {catalog['counts']['upcomingSoon']} · "
        f"待核验 {catalog['counts']['candidates']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
