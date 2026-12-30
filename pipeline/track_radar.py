"""
Daily Indie Track Radar Pipeline.

Reads a day's Octopus observations (from Supabase `octp_read_observations` or a local JSONL
dump), judges whether each scraped item belongs to one of the canonical 42 indie developer
product tracks, writes structured records to Supabase (optional), and emits a daily JSON
telemetry summary for category crowding reports.

Usage:
  python3 -m pipeline.track_radar --date 2026-12-24 --output outputs/track_radar/2026-12-24.json
  python3 -m pipeline.track_radar --input outputs/daily_sources/raw_items.jsonl --dry-run --no-llm
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

from infra.time_utils import get_today_str
from stages.track_classifier import classify_observations, load_taxonomy

DEFAULT_EXCLUDE_PREFIXES = ("deals_", "fitness_", "shutdowns_", "x_feed_accounts")


def should_include_observation(obs: dict[str, Any], exclude_prefixes: tuple[str, ...] = DEFAULT_EXCLUDE_PREFIXES) -> bool:
    sub = str(obs.get("sub_source_type") or "").strip().lower()
    if not sub:
        return True
    return not any(sub.startswith(prefix) for prefix in exclude_prefixes if prefix)


def fetch_observations_from_supabase(
    sb,
    snapshot_date: str,
    *,
    sources: list[str] | None = None,
    exclude_prefixes: tuple[str, ...] = DEFAULT_EXCLUDE_PREFIXES,
    page_size: int = 200,
) -> list[dict[str, Any]]:
    """Paginate through Octopus `octp_read_observations` for a single snapshot_date."""
    target_day = date.fromisoformat(snapshot_date).isoformat()
    after_id = ""
    after_source = ""
    rows: list[dict[str, Any]] = []

    while True:
        payload = (
            sb.rpc(
                "octp_read_observations",
                {
                    "p_sources": sources,
                    "p_date": target_day,
                    "p_since": None,
                    "p_ids": None,
                    "p_after_id": after_id,
                    "p_after_source": after_source,
                    "p_limit": page_size,
                },
            )
            .execute()
            .data
        )
        batch = payload if isinstance(payload, list) else []
        if not batch:
            break
        for obs in batch:
            if isinstance(obs, dict) and should_include_observation(obs, exclude_prefixes):
                rows.append(obs)
        last = batch[-1]
        after_id = str(last.get("id") or "")
        after_source = str(last.get("sub_source_type") or "")
        if len(batch) < page_size or not after_id:
            break
    return rows


def load_observations_from_jsonl(
    path: Path | str,
    *,
    snapshot_date: str | None = None,
    exclude_prefixes: tuple[str, ...] = DEFAULT_EXCLUDE_PREFIXES,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        obs = json.loads(line)
        if not isinstance(obs, dict):
            continue
        if snapshot_date and obs.get("snapshot_date") and str(obs["snapshot_date"]) != snapshot_date:
            continue
        if should_include_observation(obs, exclude_prefixes):
            rows.append(obs)
    return rows


def build_daily_summary(
    snapshot_date: str,
    classified: list[dict[str, Any]],
    taxonomy: dict[str, Any],
) -> dict[str, Any]:
    track_meta = {t["id"]: t for t in taxonomy["tracks"]}
    product_items = [r for r in classified if r.get("is_product_or_idea")]
    in_tax = [r for r in product_items if r.get("in_taxonomy")]
    out_tax_products = [r for r in product_items if not r.get("in_taxonomy")]
    non_products = [r for r in classified if not r.get("is_product_or_idea")]

    by_track: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in in_tax:
        tid = row.get("primary_track")
        if tid:
            by_track[tid].append(row)

    track_breakdown = []
    for tid, members in sorted(by_track.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        meta = track_meta.get(tid, {})
        top_samples = sorted(members, key=lambda r: -float(r.get("confidence", 0.0)))[:5]
        track_breakdown.append(
            {
                "track_id": tid,
                "name_zh": meta.get("name_zh", tid),
                "domain": meta.get("domain", ""),
                "crowding_tier": meta.get("crowding_tier", ""),
                "count": len(members),
                "samples": [
                    {
                        "title": s["title"],
                        "product_name": s.get("product_name"),
                        "url": s["url"],
                        "sub_source_type": s["sub_source_type"],
                        "confidence": s["confidence"],
                    }
                    for s in top_samples
                ],
            }
        )

    unmatched_counter = Counter(
        str(r.get("unmatched_topic") or "未归类产品").strip()
        for r in out_tax_products
    )
    unmatched_topics = [
        {"topic": topic, "count": cnt}
        for topic, cnt in unmatched_counter.most_common(20)
    ]

    source_counts = Counter(str(r.get("sub_source_type") or "unknown") for r in classified)
    method_counts = Counter(str(r.get("method") or "unknown") for r in classified)

    product_count = len(product_items)
    return {
        "snapshot_date": snapshot_date,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "taxonomy_version": taxonomy.get("version", "1.0.0"),
        "totals": {
            "observed": len(classified),
            "product_items": product_count,
            "in_taxonomy": len(in_tax),
            "out_of_taxonomy_products": len(out_tax_products),
            "non_product_items": len(non_products),
            "in_taxonomy_rate": round(len(in_tax) / product_count, 4) if product_count else 0.0,
        },
        "source_counts": dict(source_counts.most_common()),
        "method_counts": dict(method_counts.most_common()),
        "track_breakdown": track_breakdown,
        "unmatched_topics": unmatched_topics,
        "unmatched_product_samples": [
            {
                "title": r["title"],
                "product_name": r.get("product_name"),
                "unmatched_topic": r.get("unmatched_topic"),
                "url": r["url"],
                "sub_source_type": r["sub_source_type"],
            }
            for r in out_tax_products[:25]
        ],
    }


def write_results_to_supabase(
    sb,
    snapshot_date: str,
    classified: list[dict[str, Any]],
    summary: dict[str, Any],
    *,
    batch_size: int = 100,
) -> dict[str, int]:
    now_iso = datetime.now(timezone.utc).isoformat()
    obs_rows = []
    for r in classified:
        obs_id = str(r.get("observation_id") or "").strip()
        sub = str(r.get("sub_source_type") or "").strip()
        if not obs_id or not sub:
            continue
        obs_rows.append(
            {
                "snapshot_date": r.get("snapshot_date") or snapshot_date,
                "sub_source_type": sub,
                "observation_id": obs_id,
                "source_type": r.get("source_type") or "",
                "item_type": r.get("item_type") or "",
                "title": r.get("title") or "",
                "url": r.get("url") or "",
                "taxonomy_version": summary["taxonomy_version"],
                "is_product_or_idea": bool(r["is_product_or_idea"]),
                "in_taxonomy": bool(r["in_taxonomy"]),
                "primary_track": r.get("primary_track"),
                "secondary_tracks": r.get("secondary_tracks") or [],
                "unmatched_topic": r.get("unmatched_topic"),
                "product_name": r.get("product_name"),
                "confidence": float(r.get("confidence", 0.0)),
                "market_scope": r.get("market_scope") or "unknown",
                "evidence_quote": r.get("evidence_quote") or "",
                "reason": r.get("reason") or "",
                "method": r.get("method") or "unknown",
                "model": r.get("model") or "unknown",
                "classified_at": now_iso,
            }
        )

    try:
        written_obs = 0
        for start in range(0, len(obs_rows), batch_size):
            chunk = obs_rows[start : start + batch_size]
            sb.table("indie_track_observations").upsert(
                chunk,
                on_conflict="snapshot_date,sub_source_type,observation_id",
            ).execute()
            written_obs += len(chunk)

        totals = summary["totals"]
        summary_row = {
            "snapshot_date": snapshot_date,
            "taxonomy_version": summary["taxonomy_version"],
            "observed_count": totals["observed"],
            "product_count": totals["product_items"],
            "in_taxonomy_count": totals["in_taxonomy"],
            "out_of_taxonomy_product_count": totals["out_of_taxonomy_products"],
            "non_product_count": totals["non_product_items"],
            "track_breakdown": summary["track_breakdown"],
            "unmatched_topics": summary["unmatched_topics"],
            "source_counts": summary["source_counts"],
            "generated_at": summary["generated_at"],
        }
        sb.table("indie_track_daily_summaries").upsert(
            summary_row,
            on_conflict="snapshot_date",
        ).execute()
        return {"observations_written": written_obs, "summaries_written": 1}
    except Exception as exc:
        msg = str(exc)
        if any(tok in msg for tok in ("PGRST205", "42P01", "Could not find the table", "does not exist")):
            print(
                "::notice title=track-radar-supabase::indie_track_* tables not created yet; "
                "skipping Supabase table mirror (private repo & artifact persistence remain active)."
            )
            return {
                "observations_written": 0,
                "summaries_written": 0,
                "skipped_reason": "supabase_table_pending_migration",
            }
        raise


def build_markdown_summary(summary: dict[str, Any]) -> str:
    t = summary["totals"]
    lines = [
        f"# Indie Track Radar · {summary['snapshot_date']}",
        "",
        f"- **总扫描条目**: `{t['observed']}`",
        f"- **判定为产品/项目**: `{t['product_items']}`（非产品行业资讯 `{t['non_product_items']}`）",
        f"- **命中 42 赛道**: `{t['in_taxonomy']}`（覆盖率 `{t['in_taxonomy_rate']:.1%}`）",
        f"- **42 赛道外新兴/未归类产品**: `{t['out_of_taxonomy_products']}`",
        "",
        "## 当日热门扎堆赛道分布",
        "",
        "| 赛道 ID | 赛道名称 | 拥挤度分级 | 当日新品数 | 代表项目 |",
        "| :--- | :--- | :--- | :---: | :--- |",
    ]
    if summary["track_breakdown"]:
        for row in summary["track_breakdown"]:
            samples = "、".join(
                (s.get("product_name") or s.get("title") or "")[:32]
                for s in row.get("samples", [])[:3]
                if (s.get("product_name") or s.get("title"))
            )
            lines.append(
                f"| `{row['track_id']}` | {row['name_zh']} | `{row['crowding_tier']}` | **{row['count']}** | {samples or '-'} |"
            )
    else:
        lines.append("| - | 当日暂无命中赛道条目 | - | 0 | - |")

    if summary.get("unmatched_product_samples"):
        lines.extend(
            [
                "",
                "## 42 赛道外新兴/长尾产品样本",
                "",
            ]
        )
        for u in summary["unmatched_product_samples"][:12]:
            topic = u.get("unmatched_topic") or "未归类"
            name = u.get("product_name") or u.get("title") or "Untitled"
            lines.append(f"- **[{topic}]** {name} (`{u.get('sub_source_type')}`)")

    lines.append("")
    return "\n".join(lines)


def run_track_radar(
    *,
    snapshot_date: str | None = None,
    input_jsonl: str | None = None,
    output_path: str | None = None,
    summary_md_path: str | None = None,
    write_supabase: bool = False,
    use_llm: bool = True,
    max_workers: int = 4,
    limit: int | None = None,
    exclude_prefixes: tuple[str, ...] = DEFAULT_EXCLUDE_PREFIXES,
    sb=None,
    llm_fn=None,
) -> dict[str, Any]:
    target_date = snapshot_date or get_today_str()
    taxonomy = load_taxonomy()

    if input_jsonl:
        observations = load_observations_from_jsonl(
            input_jsonl,
            snapshot_date=snapshot_date,
            exclude_prefixes=exclude_prefixes,
        )
    else:
        if sb is None:
            try:
                from dotenv import load_dotenv
                load_dotenv()
            except ImportError:
                pass
            from infra.db import make_supabase_client

            sb = make_supabase_client()
        observations = fetch_observations_from_supabase(
            sb,
            target_date,
            exclude_prefixes=exclude_prefixes,
        )

    if limit is not None and limit > 0:
        observations = observations[:limit]

    effective_llm = use_llm and (llm_fn is not None or bool(os.getenv("DEEPSEEK_API_KEY") or os.getenv("AHA_FAST_API_KEY")))
    classified = classify_observations(
        observations,
        taxonomy,
        use_llm=effective_llm,
        max_workers=max_workers,
        llm_fn=llm_fn,
    )
    summary = build_daily_summary(target_date, classified, taxonomy)

    if write_supabase:
        if sb is None:
            try:
                from dotenv import load_dotenv
                load_dotenv()
            except ImportError:
                pass
            from infra.db import make_supabase_client

            sb = make_supabase_client()
        db_stats = write_results_to_supabase(sb, target_date, classified, summary)
        summary["supabase_write"] = db_stats

    if output_path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps({"summary": summary, "items": classified}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    if summary_md_path:
        md_out = Path(summary_md_path)
        md_out.parent.mkdir(parents=True, exist_ok=True)
        md_out.write_text(build_markdown_summary(summary), encoding="utf-8")

    return {"summary": summary, "items": classified}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Classify daily Octopus observations into indie developer product tracks.")
    parser.add_argument("--date", default="", help="Snapshot date YYYY-MM-DD (default: today Asia/Shanghai).")
    parser.add_argument("--input", default="", help="Optional local JSONL file instead of reading Supabase.")
    parser.add_argument("--output", default="", help="Optional output JSON report path.")
    parser.add_argument("--summary-md", default="", help="Optional output Markdown summary path.")
    parser.add_argument("--write-supabase", action="store_true", help="Persist results to indie_track_* tables.")
    parser.add_argument("--dry-run", action="store_true", help="Alias disabling Supabase writes.")
    parser.add_argument("--no-llm", action="store_true", help="Use deterministic keyword rules only.")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent classifier workers.")
    parser.add_argument("--limit", type=int, default=0, help="Optional cap on items processed.")
    parser.add_argument(
        "--exclude-prefixes",
        default=",".join(DEFAULT_EXCLUDE_PREFIXES),
        help="Comma-separated sub_source_type prefixes to skip.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    target_date = args.date.strip() or get_today_str()
    output_path = args.output.strip() or f"outputs/track_radar/{target_date}.json"
    summary_md = args.summary_md.strip() or f"outputs/track_radar/{target_date}.summary.md"
    prefixes = tuple(p.strip().lower() for p in args.exclude_prefixes.split(",") if p.strip())

    result = run_track_radar(
        snapshot_date=target_date,
        input_jsonl=args.input.strip() or None,
        output_path=output_path,
        summary_md_path=summary_md,
        write_supabase=args.write_supabase and not args.dry_run,
        use_llm=not args.no_llm,
        max_workers=max(1, args.workers),
        limit=args.limit or None,
        exclude_prefixes=prefixes,
    )
    s = result["summary"]
    t = s["totals"]
    print(
        f"[track-radar] {s['snapshot_date']} | observed={t['observed']} "
        f"products={t['product_items']} in_taxonomy={t['in_taxonomy']} "
        f"out_of_taxonomy={t['out_of_taxonomy_products']} non_product={t['non_product_items']} "
        f"rate={t['in_taxonomy_rate']:.1%}"
    )
    for row in s["track_breakdown"][:12]:
        print(f"  - {row['track_id']} ({row['name_zh']}): {row['count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
