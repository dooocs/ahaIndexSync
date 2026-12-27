"""Weekly People automated discovery, verification, 6D tagging, and 100-seat lifecycle CLI.

Usage:
  python -m pipeline.people_weekly --previous people-previous.json --output people-review
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
import json
import os
from pathlib import Path

from stages.people_agents.agents import CN, run_weekly_people_pipeline
from stages.people_agents.sources import (
    fetch_curated_creator_rss,
    load_octopus_people_signals,
    probe_deliverable_health,
)

# 24 baseline cross-web verified dossiers hosted in ahaIndex2
BASELINE_DOSSIER_SLUGS = frozenset(
    {
        "bhanu-teja-pachipulusu",
        "dai-canglong",
        "fangzheng-xunji",
        "jason-zigelbaum",
        "kookybread",
        "milly-tamati",
        "zhong-ying",
        "zach-yadegari",
        "huanxi-run",
        "wilson-wilson",
        "brock-mcgoff",
        "zhao-chunxiang",
        "jinzhou-antdv",
        "ivan-first-marathon",
        "brian-casel",
        "philip-baretto",
        "kaleb-garner",
        "alex-hu-weplate",
        "tao-xinle",
        "ali-abouelatta",
        "phoebe-voong-fadel",
        "keith-perhac",
        "xiaobao-sports",
        "kai-qwerty",
    }
)


def _try_supabase():
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return None
    from pipeline.runner import get_supabase

    return get_supabase()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run weekly People 5-agent discovery & rotation pipeline")
    parser.add_argument("--previous", type=Path, default=None, help="Previously published people-weekly.json")
    parser.add_argument("--output", type=Path, required=True, help="Output directory for catalog.json & decisions.json")
    parser.add_argument("--date", type=date.fromisoformat, default=None, help="Optional reference date (YYYY-MM-DD)")
    parser.add_argument("--offline", action="store_true", help="Skip live network RSS/probe requests")
    args = parser.parse_args(argv)

    now_dt = datetime.now(CN)
    ref_day = args.date or now_dt.date()

    if args.previous and args.previous.is_file():
        previous = json.loads(args.previous.read_text(encoding="utf-8"))
    else:
        previous = {
            "version": 1,
            "checkedAt": now_dt.isoformat(),
            "featuredLimit": 100,
            "dossiers": [],
            "tagsBySlug": {},
            "evictedSlugs": [],
            "watchlist": [],
        }

    observations: list[dict] = []
    if not args.offline:
        sb = _try_supabase()
        observations.extend(load_octopus_people_signals(sb, ref_day, lookback_days=7))
        observations.extend(fetch_curated_creator_rss())

    # Extract deliverable URLs from dynamic dossiers for weekly heartbeat checks
    heartbeat_urls: dict[str, str] = {}
    if not args.offline:
        for d in previous.get("dossiers") or []:
            slug = d.get("slug")
            works = d.get("works") or []
            if isinstance(slug, str) and works and isinstance(works[0], dict) and works[0].get("status") == "主力在跑":
                wurl = works[0].get("url")
                if isinstance(wurl, str) and wurl.startswith("https://"):
                    heartbeat_urls[slug] = wurl

    catalog, decisions = run_weekly_people_pipeline(
        observations=observations,
        previous_catalog=previous,
        now_dt=now_dt,
        baseline_dossier_slugs=set(BASELINE_DOSSIER_SLUGS),
        probe_fn=probe_deliverable_health,
        heartbeat_urls=heartbeat_urls,
        use_llm=not args.offline,
    )

    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (args.output / "decisions.json").write_text(json.dumps(decisions, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"[PEOPLE WEEKLY] active={decisions['activeCount']} "
        f"promoted={len(decisions['promoted'])} updated={len(decisions['updated'])} "
        f"evicted={len(decisions['evicted'])} watchlist={decisions['watchlistCount']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
