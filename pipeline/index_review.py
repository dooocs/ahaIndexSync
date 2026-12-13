"""Read-only Google URL Inspection overlay on an existing lifecycle review."""

import csv
import json
import time
from datetime import date, datetime, timedelta

from pipeline.article_traffic import GSC_SCOPE, authorized, has_readership
from pipeline.daily_lifecycle import PROPERTY, RULE, SHANGHAI, SITE, article, require

ENDPOINT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
REASONS = {
    "Discovered - currently not indexed": "DISCOVERED",
    "Crawled - currently not indexed": "CRAWLED",
}


def exact_id(url):
    pid = article(url)
    require(pid and url == SITE + "/article/" + pid, "index_invalid_article_url")
    return pid


def read_scope(path, day):
    """Only explicit entries from the two GSC exclusion reports define the cohort."""
    scope = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            pid = exact_id(row["url"])
            require(pid not in scope and row["status"] in REASONS.values(), "index_bad_scope")
            require(date.fromisoformat(row["observed_on"]) <= day, "index_future_report")
            scope[pid] = row
    require(scope, "index_empty_scope")
    return scope


def inspect_url(session, url):
    exact_id(url)
    resp = session.post(
        ENDPOINT, json={"inspectionUrl": url, "siteUrl": PROPERTY, "languageCode": "en-US"},
        timeout=45, allow_redirects=False,
    )
    require(resp.status_code == 200, f"inspection_http_{resp.status_code}")
    status = resp.json()["inspectionResult"]["indexStatusResult"]
    canonical = status.get("googleCanonical")
    return {
        "url": url,
        "checked_at": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
        "verdict": status.get("verdict", "VERDICT_UNSPECIFIED"),
        "coverage": status.get("coverageState", ""),
        "indexing": status.get("indexingState", ""),
        "fetch": status.get("pageFetchState", ""),
        "last_crawl": status.get("lastCrawlTime", ""),
        "canonical_other": bool(canonical and canonical.rstrip("/") != url),
    }


def collect(scope):
    # The caller selects a bounded cohort, never the complete inventory implicitly.
    require(len(scope) <= 2000, "inspection_site_daily_limit")
    with authorized("GSC_OAUTH_JSON", GSC_SCOPE) as session:
        for row in scope.values():
            yield inspect_url(session, row["url"])
            time.sleep(0.2)


def index_status(observation):
    if observation["verdict"] == "PASS":
        return "INDEXED"
    if observation.get("canonical_other") is not False:
        return "REVIEW"
    if observation["verdict"] == "NEUTRAL":
        if observation["coverage"] == "URL is unknown to Google":
            return "UNKNOWN"
        if observation.get("indexing") in {"INDEXING_ALLOWED", "INDEXING_STATE_UNSPECIFIED"} and (
            observation.get("fetch") in {"SUCCESSFUL", "PAGE_FETCH_STATE_UNSPECIFIED"}
        ):
            return REASONS.get(observation["coverage"], "REVIEW")
    # Unknown enum, fetch error, canonical conflict, noindex, etc. cannot qualify.
    return "REVIEW"


def outcome(row, status, start, end):
    """Never promote a protected, manually held, anomalous or no-record v6 decision."""
    tag = row["decision"]
    if tag in {"KEEP", "MANUAL_KEEP", "PROTECTED", "DATA_ABNORMAL", "NO_RECORD"}:
        return tag
    require(tag == "OFFLINE_CANDIDATE", "index_unexpected_decision")
    # A replayed review must contain the same affirmative evidence as a live candidate.
    require(
        row["manual_keep"] is False and row["first_public"]
        and (end - date.fromisoformat(row["first_public"])).days >= 28
        and (row["last_click"] or "") < start and row["clicks"] == row["recheck_clicks"] == 0
        and row["impressions"] == row["recheck_impressions"] > 0
        and not has_readership(row),
        "index_candidate_conflict",
    )
    if status == "INDEXED":
        return "INDEXED_KEEP"
    if status not in REASONS.values():
        return "INDEX_REVIEW"
    return "OFFLINE_CANDIDATE"


def evaluate(report, scope, observations, day):
    require(
        report["rule"] == RULE and report["state"] in {"warming", "ready"}
        and not report["errors"] and report["run_day"] == day.isoformat(),
        "index_invalid_review",
    )
    start, end = report["start"], date.fromisoformat(report["end"])
    require(
        end - date.fromisoformat(start) == timedelta(days=89) and end <= day,
        "index_window",
    )
    rows = {row["id"]: row for row in report["items"]}
    require(len(rows) == len(report["items"]) and scope.keys() <= rows.keys(), "index_inventory_mismatch")
    require(all(rows[pid]["published"] is True for pid in scope), "index_not_published")
    results = {}
    for obs in observations:
        pid = exact_id(obs["url"])
        checked = datetime.fromisoformat(obs["checked_at"])
        require(checked.tzinfo and checked.astimezone(SHANGHAI).date() == day, "index_stale_check")
        require(pid in scope and pid not in results, "index_unexpected_check")
        source, row = scope[pid], rows[pid]
        status = index_status(obs)
        results[pid] = {
            **row,
            "url": obs["url"],
            "observed_on": source["observed_on"],
            "previous_status": source["status"],
            "checked_at": obs["checked_at"],
            "index_status": status,
            "index_decision": outcome(row, status, start, end),
        }
    require(results.keys() == scope.keys(), "index_incomplete")
    return list(results.values())


def preview_index(report, scope_path, checks_path, day):
    scope = read_scope(scope_path, day)
    if checks_path is None:
        return evaluate(report, scope, collect(scope), day)
    with checks_path.open(encoding="utf-8") as f:
        return evaluate(report, scope, (json.loads(line) for line in f), day)
