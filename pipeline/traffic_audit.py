"""Read-only audit. No lifecycle RPCs, site writes or publication steps."""

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from pipeline.article_traffic import GSC_SCOPE, authorized, has_readership, signals
from pipeline.daily_lifecycle import (
    PACIFIC,
    SITE,
    article,
    collect_sources,
    grouped,
    pages,
    require,
    search_query,
)


def report_rows(data, urls):
    # Reconcile the independent 90-day report with the daily data used in preview.
    clicks, impressions = Counter(), Counter()
    for url, (n, v) in urls.items():
        pid = article(url)
        if pid:
            clicks[pid] += n
            impressions[pid] += v
    per_day = Counter()
    for row in data.values():
        for pid, (n, _) in grouped(row).items():
            per_day[pid] += n
    require(sum(clicks.values()) > 0 and per_day == clicks, "gsc_article_click_mismatch")
    activity = signals(data)
    for pid in sorted(clicks):
        values = activity[pid]
        yield {
            "url": SITE + "/article/" + pid,
            "gsc_clicks": clicks[pid],
            "gsc_impressions": impressions[pid],
            **values,
            "newly_protected": has_readership(values) and not clicks[pid],
        }


def summary(rows):
    zero = [r for r in rows if not r["gsc_clicks"]]
    ga = {r["url"] for r in zero if r["ga4_engaged"]}
    site = {r["url"] for r in zero if r["site_clicks"] or r["original_clicks"]}
    return {
        "gsc_zero": len(zero),
        "zero_with_ga": len(ga),
        "zero_with_site": len(site),
        "zero_with_both": len(ga & site),
        "zero_protected": len(ga | site),
        "zero_without_signals": len(zero) - len(ga | site),
    }


def audit(csv_path=None):
    today = datetime.now(PACIFIC).date()
    with authorized("GSC_OAUTH_JSON", GSC_SCOPE) as session:
        query = search_query(session)
        data, sources = collect_sources(query, today)
        urls = pages(query, min(data), max(data))
    rows = list(report_rows(data, urls))
    events = [v for day in data.values() for v in day["events"].values()]
    ga_ids = {pid for day in data.values() for pid, v in day["ga4"].items() if v[1]}
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print("Read-only verification passed for GSC, GA4 and user_events", min(data), max(data))
    else:
        print(
            "GSC",
            min(data),
            max(data),
            "site clicks",
            sum(r["site"][0] for r in data.values()),
            "articles",
            len(rows),
            "article clicks",
            sum(r["gsc_clicks"] for r in rows),
        )
        print(
            "user_events",
            json.dumps(sources["user_events"]),
            "click",
            sum(v[0] for v in events),
            "click_original",
            sum(v[1] for v in events),
        )
        print(
            "GA4",
            json.dumps(sources["ga4"]),
            "views",
            sum(v[0] for day in data.values() for v in day["ga4"].values()),
            "engaged articles",
            len(ga_ids),
        )
        print("Coverage", json.dumps(summary(rows)))
    if csv_path is not None:
        with csv_path.open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="Write only per-article aggregates into a new local file.")
    args = parser.parse_args()
    try:
        audit(args.csv)
    except Exception as exc:  # noqa: BLE001 - avoid exposing any provider credentials in CI.
        detail = str(exc) if type(exc) is ValueError and re.fullmatch("[a-zA-Z0-9_]{1,70}", str(exc)) else ""
        print("Audit failed", type(exc).__name__, detail)
        sys.exit(1)
