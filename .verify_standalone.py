"""Single read-only consistency check. Do not print any inventory or activity data."""
from datetime import datetime
import sys

import requests
from pipeline.traffic_audit import read_context, inspect_review, SHANGHAI, has_readership


def main():
    now = datetime.now(SHANGHAI)
    with requests.Session() as s:
        ctx = read_context(s)
        report = inspect_review(ctx, now)
        if read_context(s)["inventory"] != ctx["inventory"]:
            return 1
    print("Read-only preview", report["state"], report["start"], report["end"])
    rows = report["items"]
    plan = report["choices"]["standard"]
    if report["errors"] or plan["blocked"]:
        return 1
    ids = set(plan["ids"])
    if ids != {r["id"] for r in rows if r["decision"] == "OFFLINE_CANDIDATE"}:
        return 1
    if plan["standalone_count"] != sum(not r["dates"] and r["id"] in ids for r in rows):
        return 1
    for r in rows:
        if (r["scope"] == "standalone") != (not r["dates"]):
            return 1
        if r["id"] not in ids:
            continue
        age = (datetime.fromisoformat(report["end"]) - datetime.fromisoformat(r["first_public"])).days
        if (has_readership(r) or r["manual_keep"] or not r["published"] or age < 28
                or r["clicks"] or r["recheck_clicks"] or r["impressions"] <= 0
                or r["impressions"] != r["recheck_impressions"]):
            return 1
    print("Read-only verification passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("Audit failed", type(exc).__name__)
        sys.exit(1)
