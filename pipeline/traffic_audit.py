"""Run independent read-only source checks. No lifecycle RPCs or repository writes."""
import json
import os
import sys
from datetime import datetime

from pipeline.article_traffic import (
    GSC_SCOPE, SCOPE, authorized, event_page, event_report, ga_client, ga_report,
)
from pipeline.daily_lifecycle import (
    PACIFIC, SITE, article, pages, window, DAY, metrics,
)
from urllib.parse import quote


def search(query, today):
    payload = query(dict(startDate=str(today - DAY * 100), endDate=str(today - DAY),
                         dimensions=["date"], type="web", dataState="final", aggregationType="byProperty"))
    dates = {row["keys"][0]: metrics(row) for row in payload["rows"]}
    end = datetime.fromisoformat(max(dates)).date()
    days = window(end)
    if not 1 <= (today - end).days <= 5 or any(d not in dates for d in days):
        raise ValueError("missing_or_stale_gsc_days")
    urls = pages(query, days[0], days[-1])
    articles = {}
    for url, (clicks, _) in urls.items():
        pid = article(url)
        if pid:
            articles[pid] = articles.get(pid, 0) + clicks
    if not sum(articles.values()):
        raise ValueError("no_gsc_clicks")
    return days, articles, sum(dates[d][0] for d in days)


def summary(search_clicks, ga, events):
    zero = {pid for pid, clicks in search_clicks.items() if not clicks}
    engaged = {pid for rows in ga.values() for pid, (_, yes) in rows.items() if yes}
    clicked = {pid for rows in events.values() for pid, (n, _) in rows.items() if n}
    original = {pid for rows in events.values() for pid, (_, n) in rows.items() if n}
    protected = engaged | clicked | original
    return dict(gsc_zero=len(zero), ga_engaged=len(engaged), site_clicked=len(clicked),
                original_clicked=len(original), zero_with_ga=len(zero & engaged),
                zero_with_site=len(zero & (clicked | original)), zero_with_both=len(zero & engaged & (clicked | original)),
                zero_protected=len(zero & protected), zero_without_signals=len(zero - protected))


def audit():
    import requests
    with authorized("GSC_OAUTH_JSON", GSC_SCOPE) as session:
        endpoint = "https://www.googleapis.com/webmasters/v3/sites/" + quote(SITE + "/", safe="") + "/searchAnalytics/query"

        def query(body):
            response = session.post(endpoint, json=body, timeout=55, allow_redirects=False)
            if response.status_code != 200:
                raise ValueError(f"gsc_http_{response.status_code}")
            return response.json()

        days, clicks, site = search(query, datetime.now(PACIFIC).date())
        print("GSC", days[0], days[-1], "site clicks", site, "articles", len(clicks), "article clicks", sum(clicks.values()), flush=True)

    with requests.Session() as session:
        read = event_page(session, os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
        events, meta = event_report(read, days)
    print("user_events", json.dumps(meta), "click", sum(v[0] for r in events.values() for v in r.values()),
          "click_original", sum(v[1] for r in events.values() for v in r.values()), flush=True)
    with authorized("GA4_OAUTH_JSON", SCOPE) as session:
        ga, ga_meta = ga_report(ga_client(session, os.environ["GA4_PROPERTY_ID"]), days)
    print("GA4", json.dumps(ga_meta), "views", sum(v[0] for r in ga.values() for v in r.values()), flush=True)
    print("Coverage", json.dumps(summary(clicks, ga, events)), flush=True)
    if meta["issues"] or ga_meta["issues"]:
        raise ValueError("coverage_incomplete")


if __name__ == "__main__":
    try:
        audit()
    except Exception as exc:
        import re
        detail = str(exc) if type(exc) is ValueError and re.fullmatch("[a-zA-Z0-9_]{1,70}", str(exc)) else ""
        print("Audit failed", type(exc).__name__, detail)
        sys.exit(1)
