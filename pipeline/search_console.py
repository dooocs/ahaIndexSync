"""Import Google Web Search page metrics, using Google's Pacific reporting days."""
import argparse
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from infra.db import get_supabase

PROPERTY = "sc-domain:amazingindex.com"
PACIFIC = ZoneInfo("America/Los_Angeles")
ROW_LIMIT = 25_000


def canonical_page(url):
    """Only the known article route has equivalent host, slash and query aliases."""
    parts = urlsplit(url)
    if (parts.scheme in ("https", "http") and parts.netloc in ("amazingindex.com", "www.amazingindex.com")
            and re.fullmatch(r"/article/[A-Za-z0-9_-]+/?", parts.path)):
        return "https://www.amazingindex.com" + parts.path.rstrip("/")
    return url


def read_day(query, day):
    rows_by_url = {}
    seen_urls = set()
    offset = 0
    partial = False
    while True:
        response = query({
            "startDate": day, "endDate": day, "dimensions": ["date", "page"],
            "type": "web", "aggregationType": "byPage", "dataState": "all",
            "startRow": offset, "rowLimit": ROW_LIMIT,
        })
        marker = response.get("metadata") or {}
        first_incomplete = marker.get("first_incomplete_date") or marker.get("firstIncompleteDate")
        partial |= bool(first_incomplete and day >= first_incomplete)
        rows = response.get("rows", [])
        for row in rows:
            row_day, url = row["keys"]
            if row_day != day:
                raise ValueError(f"Unexpected reporting day {row_day} for {day}")
            # Fresh results can move between pages while a multi-page request runs.
            if url in seen_urls:
                continue
            seen_urls.add(url)
            impressions = int(row["impressions"])
            if impressions <= 0:
                continue
            page = canonical_page(url)
            totals = rows_by_url.setdefault(page, {"page_url": page, "impressions": 0, "clicks": 0, "position": 0.0})
            totals["impressions"] += impressions
            totals["clicks"] += int(row["clicks"])
            totals["position"] += impressions * row["position"]
        if len(rows) < ROW_LIMIT:
            break
        offset += len(rows)
    for totals in rows_by_url.values():
        totals["position"] /= totals["impressions"]
    state = "pending" if not rows_by_url else ("partial" if partial else "final")
    return state, list(rows_by_url.values())


def sync(query, db, end_day, days):
    start_day = end_day - timedelta(days=days - 1)
    known = (db.table("gsc_days").select("data_date").eq("state", "final")
             .gte("data_date", start_day.isoformat()).lte("data_date", end_day.isoformat()).execute())
    final_dates = {row["data_date"] for row in known.data}
    new_final = False
    for step in range(days):
        day = (end_day - timedelta(days=step)).isoformat()
        if day in final_dates:
            continue
        fetched_at = datetime.now(timezone.utc).isoformat()
        state, pages = read_day(query, day)
        # No writes until Google's entire (paginated) response is available.
        db.rpc("save_gsc_day", {"p_date": day, "p_state": state, "p_fetched_at": fetched_at,
                                "p_pages": pages}).execute()
        print(f"{day} (Pacific): {state}", flush=True)
        new_final |= state == "final"
    return new_final


def main():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials

    yesterday = datetime.now(PACIFIC).date() - timedelta(days=1)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end-date", type=date.fromisoformat, default=yesterday)
    parser.add_argument("--days", type=int, default=28)
    args = parser.parse_args()
    if args.end_date > yesterday or not 1 <= args.days <= 90:
        parser.error("Use 1–90 days ending no later than yesterday in America/Los_Angeles.")
    raw = os.getenv("GSC_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        parser.error("Configure the GSC_SERVICE_ACCOUNT_JSON Actions secret.")
    credentials = Credentials.from_service_account_info(
        json.loads(raw), scopes=["https://www.googleapis.com/auth/webmasters.readonly"])
    site = os.getenv("GSC_SITE_URL") or PROPERTY
    endpoint = f"https://www.googleapis.com/webmasters/v3/sites/{quote(site, safe='')}/searchAnalytics/query"
    with AuthorizedSession(credentials) as session:
        retries = Retry(total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504),
                        allowed_methods={"POST"})
        session.mount("https://www.googleapis.com/", HTTPAdapter(max_retries=retries))

        def query(body):
            response = session.post(endpoint, json=body, timeout=45)
            response.raise_for_status()
            return response.json()

        new_final = sync(query, get_supabase(), args.end_date, args.days)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"new_final={str(new_final).lower()}", file=output)


if __name__ == "__main__":
    main()
