"""Create the public deals catalog and a separate decision log for one completed collection."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline.runner import get_supabase
from stages.deal_evidence import collect_evidence
from stages.deal_review import CN, instant
from stages.deal_analyst import Analyst
from stages.deal_research import run
from stages.deal_candidates import deal_candidates


def load_collection(sb, day, *, history=False):
    enabled = sb.table("octp_scraper_configs").select("sub_source_type").eq("enabled", True).is_(
        "archived_at", "null").like("sub_source_type", "deals_%").execute().data
    channels = {r["sub_source_type"] for r in enabled if r["sub_source_type"].startswith("deals_")}
    batches = (sb.table("octp_scrape_runs").select("id,snapshot_date,started_at,finished_at,summary")
               .eq("summary->>collection_schedule", "deals").eq("summary->>write_supabase", "true")
               .in_("status", ["success", "partial"]).gte("snapshot_date", str(day - timedelta(days=1)))
               .lte("snapshot_date", str(day)).order("finished_at", desc=True).limit(20).execute().data)
    batch = next((r for r in batches if r["finished_at"] and channels and
                  channels.issubset(r["summary"].get("channels", []))), None)
    if not batch:
        raise RuntimeError("没有可供核验的近期完整批次，保留上次发布结果")
    counts = {s["sub_source_type"]: s["written"] for s in batch["summary"]["sites"]
              if s["sub_source_type"] in channels and s["status"] == "success" and s["written"] > 0}
    rows = []
    if counts:
        # Pin the collection window and source set for every page. A later run
        # on the same date can update the same observation; detect a mixed read.
        while True:
            q = (sb.table("octp_raw_item_observations").select("id,sub_source_type,title,url,content,context_content")
                 .eq("snapshot_date", batch["snapshot_date"]).eq("extra->>source_tag", "优惠信息")
                 .in_("sub_source_type", sorted(counts)).gte("updated_date", batch["started_at"])
                 .lte("updated_date", batch["finished_at"]).order("sub_source_type").order("id"))
            page = q.range(len(rows), len(rows) + 249).execute().data
            rows.extend(page)
            if len(page) < 250:
                break
    if Counter(r["sub_source_type"] for r in rows) != Counter(counts):
        raise RuntimeError("采集批次与可读素材数量不一致，保留上次发布结果")
    for row in rows:
        row["deal"] = (row.pop("context_content") or {}).get("deal") or {}
    if history:
        # Some sites rotate their first page several times on the same day.
        # Replay the *observations* from earlier completed windows, never old
        # decisions. Updated observations stay exclusively in their newest batch.
        existing = {(r["sub_source_type"],r["url"]) for r in rows}
        for prior in batches:
            if not prior["finished_at"] or prior["finished_at"] >= batch["started_at"]:
                continue
            if instant(batch["finished_at"]) - instant(prior["finished_at"]) > timedelta(hours=24):
                continue
            old_sources = {s["sub_source_type"] for s in prior["summary"]["sites"]
                           if s["sub_source_type"] in channels and s["status"]=="success" and s["written"] > 0}
            if not old_sources:
                continue
            older = []
            for offset in range(0, 2000, 250):
                page = (sb.table("octp_raw_item_observations")
                        .select("id,sub_source_type,title,url,content,context_content")
                        .eq("snapshot_date", prior["snapshot_date"]).eq("extra->>source_tag", "优惠信息")
                        .in_("sub_source_type", sorted(old_sources)).gte("updated_date", prior["started_at"])
                        .lte("updated_date", prior["finished_at"]).order("sub_source_type").order("id")
                        .range(offset, offset+249).execute().data)
                older.extend(page)
                if len(page) < 250:
                    break
            for row in older:
                identity = row["sub_source_type"],row["url"]
                if identity in existing:
                    continue
                existing.add(identity)
                row["deal"] = (row.pop("context_content") or {}).get("deal") or {}
                row["_prior"] = prior["id"]
                row["_observed"] = prior["finished_at"]
                rows.append(row)
    return batch, rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    now = datetime.now(CN)
    day = args.date or now.date()
    batch, rows = load_collection(get_supabase(), day, history=True)
    checked = instant(batch["finished_at"])
    analyst = Analyst(now, args.cache)
    previous = Path("previous.json")
    active = {o["origin"] for o in json.loads(previous.read_text())["offers"]} if previous.exists() else set()
    queue_path = args.cache.with_name("queue-v2.json") if args.cache and not args.date else None
    offers, decisions, stats = run(rows, now, collect_evidence(rows), analyst, queue_path=queue_path, active=active)
    candidates = deal_candidates(rows, decisions, now, checked)
    for row, decision in zip(rows, decisions):
        if row.get("_prior"):
            decision["replayedFrom"] = row["_prior"]
    stats["replayed"] = sum("_prior" in row for row in rows)
    stats["latest"] = len(rows)-stats["replayed"]
    analyst.save()
    print("研究统计", json.dumps(stats, ensure_ascii=False))
    offers.sort(key=lambda o: (-o["research"]["score"], o["title"]))
    catalog = {"version": 1, "checkedAt": now.isoformat(), "collectedAt": checked.isoformat(), "offers": offers}
    catalog["candidates"] = candidates
    args.output.mkdir(parents=True, exist_ok=True)
    for name, data in (("catalog", catalog), ("decisions", {"batch": batch["id"], "stats": stats, "decisions": decisions})):
        (args.output / (name + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts = Counter(r["status"] for r in decisions)
    print(f"采集日期 {batch['snapshot_date']}，逐条核验 {len(rows)}，公开权益 {len(offers)}，各判断数量 {dict(counts)}")
    for item in offers:
        print(f"{item['source']} · {item['title']} · {item['benefit']}")


if __name__ == "__main__":
    main()
