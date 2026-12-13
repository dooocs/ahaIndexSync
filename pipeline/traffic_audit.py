"""Read-only audit. No approval changes, review writes or publication steps."""

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from pipeline.article_traffic import (
    GSC_SCOPE,
    authorized,
    ga4_protects,
    has_readership,
    read_headers,
    signals,
)
from pipeline.daily_lifecycle import (
    PACIFIC,
    SHANGHAI,
    SITE,
    article,
    build_report,
    collect_sources,
    grouped,
    pages,
    require,
    search_query,
)


def reconcile(data, urls):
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
    return clicks, impressions


def report_rows(data, urls):
    clicks, impressions = reconcile(data, urls)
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
    ga = {r["url"] for r in zero if ga4_protects(r)}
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


def read_context(session):
    base = os.environ["SUPABASE_URL"].rstrip("/")
    headers = read_headers(base, os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    response = session.get(
        base + "/rest/v1/rpc/daily_review_context", headers=headers, timeout=60, allow_redirects=False
    )
    if response.status_code == 404 and response.json().get("code") == "PGRST202":
        raise ValueError("review_context_not_installed")
    require(response.status_code == 200, "review_context_unavailable")
    return response.json()


def inspect_review(context, now):
    with authorized("GSC_OAUTH_JSON", GSC_SCOPE) as session:
        query = search_query(session)
        report, data = build_report(context, query, now, "read-only")
        # Check the full-period response against the daily observations used for decisions.
        reconcile(data, pages(query, min(data), max(data)))
    return report


def dry_run(csv_path=None, *, index_scope=None, inspections=None, review_json=None):
    import requests

    now = datetime.now(SHANGHAI)
    require(index_scope or not (inspections or review_json), "index_scope_required")
    if review_json is None:
        with requests.Session() as session:
            context = read_context(session)
        report = inspect_review(context, now)
    else:
        report = json.loads(review_json.read_text(encoding="utf-8"))
    rows = report["items"]
    if index_scope:
        from pipeline.index_review import preview_index

        rows = preview_index(report, index_scope, inspections, now.date())
    print("Read-only preview", report["state"], report["start"], report["end"])
    if os.environ.get("GITHUB_ACTIONS") != "true":
        if index_scope:
            print("Index status", dict(Counter(row["index_status"] for row in rows)))
            print("Index decisions", dict(Counter(row["index_decision"] for row in rows)))
            print("By status and decision", dict(Counter(
                (row["index_status"], row["index_decision"]) for row in rows
            )))
        else:
            print("Decisions", report["counts"])
            print("By scope", report["counts_by_scope"])
    if csv_path is not None:
        fields = (
            "id",
            "scope",
            "decision",
            "first_public",
            "published",
            "manual_keep",
            "last_click",
            "clicks",
            "impressions",
            "recheck_clicks",
            "recheck_impressions",
            "ga4_views",
            "ga4_engaged",
            "site_clicks",
            "original_clicks",
        )
        if index_scope:
            fields += ("url", "observed_on", "previous_status", "checked_at", "index_status", "index_decision")
        with csv_path.open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    require(not report["errors"], "review_quarantined")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="Write only per-article aggregates into a new local file.")
    parser.add_argument(
        "--preview", action="store_true", help="Check the live inventory without saving a review."
    )
    parser.add_argument("--index-scope", type=Path, help="CSV of excluded article URLs to recheck in preview.")
    parser.add_argument("--inspections", type=Path, help="Use same-day local URL Inspection JSONL.")
    parser.add_argument("--review-json", type=Path, help="Replay a same-day owner review without database access.")
    args = parser.parse_args()
    if any((args.index_scope, args.inspections, args.review_json)) and not (args.preview and args.index_scope):
        parser.error("Index review requires --preview and --index-scope.")
    try:
        if args.preview:
            dry_run(args.csv, index_scope=args.index_scope, inspections=args.inspections, review_json=args.review_json)
        else:
            audit(args.csv)
    except Exception as exc:  # noqa: BLE001 - avoid exposing any provider credentials in CI.
        detail = str(exc) if type(exc) is ValueError and re.fullmatch("[a-zA-Z0-9_]{1,70}", str(exc)) else ""
        print("Audit failed", type(exc).__name__, detail)
        sys.exit(1)
