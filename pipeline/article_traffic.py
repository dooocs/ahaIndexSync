"""Read aggregate GA4 usage and first-party events. Never use an edition date as event time."""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
HOST = "www.amazingindex.com"
TRACKING_ORIGIN = "https://spb-bp1i9c0v2h0d8a82.supabase.opentrust.net"
ARTICLE = re.compile(r"/article/([A-Za-z0-9_-]{1,128})(?:/index\.html|/)?")
EVENTS = ("impression", "click", "click_original")
GA4_KEEP_VIEWS = 10
DAY = timedelta(days=1)


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def authorized(name, scope):
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    info = json.loads(os.environ[name])
    ensure(
        info.get("type") == "authorized_user"
        and info.get("scopes") == [scope]
        and info.get("token_uri") == "https://oauth2.googleapis.com/token",
        "wrong_scope_" + name,
    )
    creds = Credentials.from_authorized_user_info(info, scopes=[scope])
    session = AuthorizedSession(creds)
    retry = Retry(
        total=3, backoff_factor=2, allowed_methods=["GET", "POST"], status_forcelist=[429, 500, 502, 503, 504]
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def ga_client(session, property_id):
    ensure(re.fullmatch(r"[1-9][0-9]{3,15}", property_id), "ga4_property_id")
    url = f"https://analyticsdata.googleapis.com/v1beta/properties/{property_id}:runReport"

    def query(body):
        result = session.post(url, json=body, timeout=60, allow_redirects=False)
        if result.status_code != 200:
            raise ValueError(f"ga4_http_{result.status_code}")
        return result.json()

    return query


def bounds(days):
    start, end = date.fromisoformat(min(days)), date.fromisoformat(max(days))
    ensure(len(days) == (end - start).days + 1, "traffic_date_gap")
    return (
        datetime.combine(start, datetime.min.time(), PACIFIC),
        datetime.combine(end + DAY, datetime.min.time(), PACIFIC),
    )


def ga_report(query, days, page_size=20000):
    """Keep only exact Pacific reporting hours. Sessions may span hours, so use a boolean."""
    start, stop = bounds(days)
    dimensions = ["dateHour", "pagePath"]
    metrics = ["screenPageViews", "engagedSessions"]
    body = {
        "dateRanges": [{"startDate": str(start.date() - DAY), "endDate": str(stop.date())}],
        "dimensions": [{"name": name} for name in dimensions],
        "metrics": [{"name": name} for name in metrics],
        "dimensionFilter": {
            "andGroup": {
                "expressions": [
                    {
                        "filter": {
                            "fieldName": "hostName",
                            "stringFilter": {"matchType": "EXACT", "value": HOST},
                        }
                    },
                    {
                        "filter": {
                            "fieldName": "pagePath",
                            "stringFilter": {
                                "matchType": "BEGINS_WITH",
                                "value": "/article/",
                                "caseSensitive": True,
                            },
                        }
                    },
                ]
            }
        },
        "orderBys": [{"dimension": {"dimensionName": name}} for name in dimensions],
        "limit": str(page_size),
    }
    seen = set()
    times = {}
    result = {d: {} for d in days}
    total = zone = None
    issues = set()
    while True:
        response = query(dict(body, offset=str(len(seen))))
        meta = response["metadata"]
        if (
            meta.get("dataLossFromOtherRow")
            or meta.get("samplingMetadatas")
            or meta.get("subjectToThresholding")
        ):
            issues.add("ga4_limited")
        if zone is None:
            zone = ZoneInfo(meta["timeZone"])
            ensure(all(x.astimezone(zone).minute == 0 for x in (start, stop)), "ga4_fractional_timezone")
            total = response["rowCount"]
        ensure(meta["timeZone"] == zone.key and total == response["rowCount"], "ga4_changed")
        ensure(
            [h["name"] for h in response["dimensionHeaders"]] == dimensions
            and [h["name"] for h in response["metricHeaders"]] == metrics,
            "ga4_schema",
        )
        rows = response.get("rows", [])
        ensure(rows and len(seen) + len(rows) <= total, "ga4_missing_rows")
        for row in rows:
            hour, path = [x["value"] for x in row["dimensionValues"]]
            ensure((hour, path) not in seen, "ga4_duplicate")
            seen.add((hour, path))
            if hour not in times:
                stamp = datetime.strptime(hour, "%Y%m%d%H").replace(tzinfo=zone)
                times[hour] = str(stamp.astimezone(PACIFIC).date())
            d = times[hour]
            match = ARTICLE.fullmatch(path)
            if not match or d not in result:
                continue
            views, engaged = [int(x["value"]) for x in row["metricValues"]]
            ensure(min(views, engaged) >= 0, "ga4_invalid_metrics")
            values = result[d].setdefault(match[1], [0, False])
            values[0] += views
            values[1] |= engaged > 0
        if len(seen) == total:
            break
    if any(not any(v[0] for v in rows.values()) for rows in result.values()):
        issues.add("ga4_missing_days")
    if not any(v[1] for rows in result.values() for v in rows.values()):
        issues.add("ga4_no_engagement")
    return result, {"timezone": zone.key, "row_count": total, "issues": sorted(issues)}


def read_headers(base, key):
    ensure(base.rstrip("/") == TRACKING_ORIGIN, "unexpected_tracking_origin")
    headers = {"apikey": key, "Prefer": "count=exact"}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = "Bearer " + key
    return headers


def event_page(session, base, key):
    headers = read_headers(base, key)

    def read(start, stop, offset, limit):
        params = [
            ("select", "item_id,event_type,created_at"),
            ("created_at", "gte." + start.isoformat()),
            ("created_at", "lt." + stop.isoformat()),
            ("event_type", "in.(" + ",".join(EVENTS) + ")"),
            ("order", "created_at.asc,item_id.asc,event_type.asc"),
            ("offset", str(offset)),
            ("limit", str(limit)),
        ]
        response = session.get(
            base.rstrip("/") + "/rest/v1/user_events",
            params=params,
            headers=headers,
            timeout=45,
            allow_redirects=False,
        )
        if response.status_code not in (200, 206):
            raise ValueError(f"user_events_http_{response.status_code}")
        span = response.headers.get("Content-Range", "")
        rows = response.json()
        first, sep, count = span.partition("/")
        ensure(sep and count.isdigit(), "events_count_missing")
        ensure(
            first == f"{offset}-{offset + len(rows) - 1}" or (first == "*" and not rows), "events_wrong_range"
        )
        return rows, int(count)

    return read


def event_report(read, days, page_size=1000):
    start, stop = (v.astimezone(UTC) for v in bounds(days))
    result = {d: {} for d in days}
    coverage = Counter()
    offset = 0
    total = None
    while True:
        rows, count = read(start, stop, offset, page_size)
        if total is None:
            total = count
        ensure(total == count and offset + len(rows) <= total, "events_changed")
        ensure(rows or offset == total, "events_truncated")
        for row in rows:
            stamp = datetime.fromisoformat(row["created_at"])
            ensure(stamp.tzinfo and start <= stamp < stop, "events_outside_window")
            day = str(stamp.astimezone(PACIFIC).date())
            pid, event = row["item_id"], row["event_type"]
            ensure(event in EVENTS and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", pid), "events_invalid_row")
            coverage[day] += 1
            if event != "impression":
                result[day].setdefault(pid, [0, 0])[int(event == "click_original")] += 1
        offset += len(rows)
        if offset == total:
            break
    issues = []
    if len(coverage) != len(days):
        issues.append("events_missing_days")
    if not any(result.values()):
        issues.append("events_no_clicks")
    return result, {"row_count": total, "covered_days": len(coverage), "issues": issues}


def load_traffic(days):
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    with authorized("GA4_OAUTH_JSON", SCOPE) as session:
        ga, ga_meta = ga_report(ga_client(session, os.environ["GA4_PROPERTY_ID"]), days)
    with requests.Session() as session:
        session.mount(
            "https://",
            HTTPAdapter(
                max_retries=Retry(total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504])
            ),
        )
        read = event_page(session, os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
        events, event_meta = event_report(read, days)
    return ga, events, {"ga4": ga_meta, "user_events": event_meta}


def ga4_protects(values):
    """Count detail-page views per article over the entire reporting window."""
    return values["ga4_engaged"] or values["ga4_views"] >= GA4_KEEP_VIEWS


def has_readership(values):
    return bool(ga4_protects(values) or values["site_clicks"] or values["original_clicks"])


def signals(days):
    out = defaultdict(lambda: {"ga4_views": 0, "ga4_engaged": False, "site_clicks": 0, "original_clicks": 0})
    for d in days:
        for pid, (views, engaged) in days[d]["ga4"].items():
            out[pid]["ga4_views"] += views
            out[pid]["ga4_engaged"] |= engaged
        for pid, (clicks, original) in days[d]["events"].items():
            out[pid]["site_clicks"] += clicks
            out[pid]["original_clicks"] += original
    return out
