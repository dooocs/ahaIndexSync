"""Read-only GSC/GA4/Supabase SEO migration audit exporter.

Exports Top N article pages (with 30d/90d/450d GSC trends, per-page top search
queries, GA4 readership, first-party user_events, live sitemap coverage, and
database article metadata/content/enrichments) to local files intended for a
private repository. Never prints URLs, queries, titles, or click metrics when
running in public GitHub Actions.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

from pipeline.article_traffic import (
    DAY,
    GSC_SCOPE,
    HOST,
    PACIFIC,
    SCOPE as GA4_SCOPE,
    authorized,
    ga_client,
)
from pipeline.daily_lifecycle import SITE, article, require, search_query

from zoneinfo import ZoneInfo

LONG_WINDOW_DAYS = 450
SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_RAW_BODY_CHARS = 3000
MAX_ENRICHED_BODY_CHARS = 6000
MAX_ENRICHMENT_DATA_CHARS = 4000


def classify_site_section(raw_path: str) -> str:
    path = (raw_path or "/").split("?", 1)[0].split("#", 1)[0].strip() or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/") or "/"
    if path in ("/", "/index.html"):
        return "home"
    for prefix, label in (
        ("/article", "article"),
        ("/blog", "blog"),
        ("/deals", "deals"),
        ("/startups", "startups"),
        ("/people", "people"),
        ("/feed", "feed"),
        ("/meet", "meet"),
        ("/dream", "dream"),
        ("/race", "race"),
        ("/dark-room", "dark-room"),
        ("/white-noise", "white-noise"),
        ("/lab", "lab"),
        ("/daily", "daily"),
        ("/membership", "membership"),
    ):
        if path == prefix or path.startswith(prefix + "/"):
            return label
    return "other"


def normalize_non_article_path(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or parts.netloc not in (
        "amazingindex.com",
        "www.amazingindex.com",
    ):
        return None
    path = parts.path or "/"
    if path.endswith("/index.html"):
        path = path[:-11] or "/"
    elif len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return path


def latest_final_date(query, today: date) -> date:
    raw = query(
        {
            "startDate": str(today - 20 * DAY),
            "endDate": str(today - DAY),
            "type": "web",
            "dataState": "final",
            "dimensions": ["date"],
            "aggregationType": "byProperty",
            "rowLimit": 30,
        }
    )
    rows = raw.get("rows", [])
    require(bool(rows), "empty_gsc_property")
    dates = [row["keys"][0] for row in rows]
    end = date.fromisoformat(max(dates))
    require(1 <= (today - end).days <= 7, f"stale_gsc_watermark:{end}")
    return end


def fetch_gsc_daily(query, start: str, end: str) -> list[dict[str, Any]]:
    raw = query(
        {
            "startDate": start,
            "endDate": end,
            "type": "web",
            "dataState": "final",
            "dimensions": ["date"],
            "aggregationType": "byProperty",
            "rowLimit": 500,
        }
    )
    out: list[dict[str, Any]] = []
    for row in raw.get("rows", []):
        d = row["keys"][0]
        c = int(round(row.get("clicks", 0)))
        v = int(round(row.get("impressions", 0)))
        pos = float(row.get("position", 0.0))
        out.append(
            {
                "date": d,
                "clicks": c,
                "impressions": v,
                "ctr": round(c / v, 6) if v else 0.0,
                "position": round(pos, 2),
            }
        )
    out.sort(key=lambda r: r["date"])
    return out


def fetch_site_totals(query, start: str, end: str) -> dict[str, Any]:
    raw = query(
        {
            "startDate": start,
            "endDate": end,
            "type": "web",
            "dataState": "final",
            "dimensions": ["date"],
            "aggregationType": "byProperty",
            "rowLimit": 500,
        }
    )
    clicks = 0
    impressions = 0
    weighted_pos = 0.0
    days = 0
    for row in raw.get("rows", []):
        c = int(round(row.get("clicks", 0)))
        v = int(round(row.get("impressions", 0)))
        pos = float(row.get("position", 0.0))
        clicks += c
        impressions += v
        weighted_pos += pos * v
        days += 1
    return {
        "days": days,
        "clicks": clicks,
        "impressions": impressions,
        "ctr": round(clicks / impressions, 6) if impressions else 0.0,
        "position": round(weighted_pos / impressions, 2) if impressions else 0.0,
    }


def fetch_page_window(query, start: str, end: str) -> dict[str, dict[str, Any]]:
    """Fetch aggregated page-level GSC rows for [start, end] across all URLs."""
    articles: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0.0])
    non_articles: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0.0])
    daily_totals = [0, 0, 0.0]
    fetched = 0

    while True:
        payload = query(
            {
                "startDate": start,
                "endDate": end,
                "type": "web",
                "dataState": "final",
                "dimensions": ["page"],
                "aggregationType": "byPage",
                "startRow": fetched,
                "rowLimit": 25000,
            }
        )
        rows = payload.get("rows", [])
        for row in rows:
            (url,) = row["keys"]
            c = int(round(row.get("clicks", 0)))
            v = int(round(row.get("impressions", 0)))
            pos = float(row.get("position", 0.0))
            pid = article(url)
            if pid:
                agg = articles[pid]
                agg[0] += c
                agg[1] += v
                agg[2] += pos * v
            else:
                path = normalize_non_article_path(url)
                if path is None:
                    continue
                agg = non_articles[path]
                agg[0] += c
                agg[1] += v
                agg[2] += pos * v
                if path == "/daily" or path.startswith("/daily/"):
                    daily_totals[0] += c
                    daily_totals[1] += v
                    daily_totals[2] += pos * v
        fetched += len(rows)
        if len(rows) < 25000 or fetched >= 100000:
            break

    def finalize(mapping: dict[str, list[float]]) -> dict[str, dict[str, Any]]:
        out = {}
        for key, (c, v, wp) in mapping.items():
            ci, vi = int(c), int(v)
            out[key] = {
                "clicks": ci,
                "impressions": vi,
                "ctr": round(ci / vi, 6) if vi else 0.0,
                "position": round(wp / vi, 2) if vi else 0.0,
            }
        return out

    return {
        "articles": finalize(articles),
        "non_articles": finalize(non_articles),
        "daily_totals": {
            "clicks": int(daily_totals[0]),
            "impressions": int(daily_totals[1]),
            "ctr": round(daily_totals[0] / daily_totals[1], 6) if daily_totals[1] else 0.0,
            "position": round(daily_totals[2] / daily_totals[1], 2) if daily_totals[1] else 0.0,
        },
        "raw_row_count": fetched,
    }


def select_candidates(
    w30: dict[str, dict[str, Any]],
    w90: dict[str, dict[str, Any]],
    w450: dict[str, dict[str, Any]],
    top_n: int = 200,
    top_long_n: int = 100,
    high_impr_n: int = 30,
) -> tuple[list[str], dict[str, list[str]]]:
    all_pids = set(w30) | set(w90) | set(w450)
    zero = {"clicks": 0, "impressions": 0, "ctr": 0.0, "position": 0.0}

    def m(win, pid):
        return win.get(pid, zero)

    ranked_90 = sorted(
        all_pids,
        key=lambda p: (-m(w90, p)["clicks"], -m(w450, p)["clicks"], -m(w90, p)["impressions"], p),
    )
    ranked_450 = sorted(
        all_pids,
        key=lambda p: (-m(w450, p)["clicks"], -m(w90, p)["clicks"], -m(w450, p)["impressions"], p),
    )
    ranked_impr = sorted(
        [p for p in all_pids if m(w90, p)["impressions"] >= 100],
        key=lambda p: (-m(w90, p)["impressions"], -m(w90, p)["clicks"], p),
    )

    reasons: dict[str, list[str]] = defaultdict(list)
    for pid in ranked_90[:top_n]:
        reasons[pid].append(f"top_{top_n}_clicks_90d")
    for pid in ranked_450[:top_long_n]:
        if m(w450, pid)["clicks"] > 0:
            reasons[pid].append(f"top_{top_long_n}_clicks_{LONG_WINDOW_DAYS}d")
    for pid in ranked_impr[:high_impr_n]:
        reasons[pid].append(f"top_{high_impr_n}_impressions_90d")

    selected = sorted(
        reasons.keys(),
        key=lambda p: (-m(w90, p)["clicks"], -m(w450, p)["clicks"], -m(w90, p)["impressions"], p),
    )
    return selected, dict(reasons)


def fetch_top_queries(
    query,
    pids: list[str],
    start: str,
    end: str,
    per_article_limit: int = 15,
    batch_size: int = 15,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch top search queries for candidate article PIDs using batched page regex filters."""
    agg: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0, 0, 0.0]))
    for i in range(0, len(pids), batch_size):
        part = pids[i : i + batch_size]
        expr = (
            r"^https?://(www\.)?amazingindex\.com/article/("
            + "|".join(re.escape(p) for p in part)
            + r")(/index\.html|/)?([?#].*)?$"
        )
        require(len(expr) <= 4096, "query_regex_too_long")
        start_row = 0
        while True:
            payload = query(
                {
                    "startDate": start,
                    "endDate": end,
                    "type": "web",
                    "dataState": "final",
                    "dimensions": ["page", "query"],
                    "dimensionFilterGroups": [
                        {
                            "filters": [
                                {
                                    "dimension": "page",
                                    "operator": "includingRegex",
                                    "expression": expr,
                                }
                            ]
                        }
                    ],
                    "startRow": start_row,
                    "rowLimit": 25000,
                }
            )
            rows = payload.get("rows", [])
            for row in rows:
                page_url, search_term = row["keys"]
                pid = article(page_url)
                if not pid or pid not in part:
                    continue
                c = int(round(row.get("clicks", 0)))
                v = int(round(row.get("impressions", 0)))
                pos = float(row.get("position", 0.0))
                slot = agg[pid][search_term]
                slot[0] += c
                slot[1] += v
                slot[2] += pos * v
            start_row += len(rows)
            if len(rows) < 25000 or start_row >= 50000:
                break

    out: dict[str, list[dict[str, Any]]] = {}
    for pid in pids:
        terms = []
        for term, (c, v, wp) in agg.get(pid, {}).items():
            ci, vi = int(c), int(v)
            terms.append(
                {
                    "query": term,
                    "clicks": ci,
                    "impressions": vi,
                    "ctr": round(ci / vi, 6) if vi else 0.0,
                    "position": round(wp / vi, 2) if vi else 0.0,
                }
            )
        terms.sort(key=lambda x: (-x["clicks"], -x["impressions"], x["query"]))
        out[pid] = terms[:per_article_limit]
    return out


def fetch_ga4_90d(start: str, end: str) -> tuple[dict[str, dict[str, int]], dict[str, Any]]:
    if not os.environ.get("GA4_OAUTH_JSON") or not os.environ.get("GA4_PROPERTY_ID"):
        return {}, {"enabled": False}
    result: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    with authorized("GA4_OAUTH_JSON", GA4_SCOPE) as session:
        query = ga_client(session, os.environ["GA4_PROPERTY_ID"])
        offset = 0
        total = None
        while True:
            resp = query(
                {
                    "dateRanges": [{"startDate": start, "endDate": end}],
                    "dimensions": [{"name": "pagePath"}],
                    "metrics": [{"name": "screenPageViews"}, {"name": "engagedSessions"}],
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
                    "limit": "20000",
                    "offset": str(offset),
                }
            )
            if total is None:
                total = int(resp.get("rowCount", 0))
            rows = resp.get("rows", [])
            for row in rows:
                path = row["dimensionValues"][0]["value"]
                pid = article(SITE + path)
                if not pid:
                    continue
                views = int(row["metricValues"][0]["value"])
                engaged = int(row["metricValues"][1]["value"])
                result[pid][0] += views
                result[pid][1] += engaged
            offset += len(rows)
            if not rows or offset >= total:
                break
    return (
        {pid: {"views_90d": v, "engaged_sessions_90d": e} for pid, (v, e) in result.items()},
        {"enabled": True, "row_count": total or 0},
    )


def supabase_headers(key: str) -> dict[str, str]:
    headers = {"apikey": key}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = "Bearer " + key
    return headers


def supabase_get_in(
    session,
    base_url: str,
    headers: dict[str, str],
    table: str,
    select: str,
    column: str,
    values: list[str],
    extra_params: list[tuple[str, str]] | None = None,
    chunk_size: int = 40,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    endpoint = base_url.rstrip("/") + "/rest/v1/" + table
    for i in range(0, len(values), chunk_size):
        chunk = values[i : i + chunk_size]
        in_expr = "in.(" + ",".join(chunk) + ")"
        offset = 0
        while True:
            params: list[tuple[str, str]] = [
                ("select", select),
                (column, in_expr),
                ("offset", str(offset)),
                ("limit", "1000"),
            ]
            if extra_params:
                params.extend(extra_params)
            resp = session.get(endpoint, headers=headers, params=params, timeout=45, allow_redirects=False)
            if resp.status_code != 200:
                raise RuntimeError(f"supabase_{table}_http_{resp.status_code}")
            page = resp.json()
            rows.extend(page)
            if len(page) < 1000:
                break
            offset += len(page)
    return rows


def classify_referrer(referrer: str | None, utm_source: str | None) -> str:
    utm = (utm_source or "").strip().lower()
    if utm == "rss":
        return "rss"
    ref = (referrer or "").strip().lower()
    if not ref:
        return f"utm:{utm}" if utm else "direct"
    if "amazingindex.com" in ref:
        return "internal"
    if "google." in ref:
        return "google"
    if "bing.com" in ref:
        return "bing"
    if "baidu.com" in ref:
        return "baidu"
    if any(h in ref for h in ("v2ex.com", "news.ycombinator.com", "linux.do", "github.com", "x.com", "t.co", "twitter.com", "reddit.com", "xiaohongshu.com", "zhihu.com", "mp.weixin.qq.com")):
        return "community_social"
    return "other_referral"


EXACT_TRACKED_ROUTES = {
    "/",
    "/deals",
    "/startups",
    "/people",
    "/blog",
    "/lab",
    "/feed",
    "/meet",
    "/dream",
    "/race",
    "/dark-room",
    "/white-noise",
    "/about",
    "/membership",
}


def aggregate_ga4_engagement(
    site_rows: list[dict[str, Any]],
    event_rows: list[dict[str, Any]],
    event_path_rows: list[dict[str, Any]],
    channel_rows: list[dict[str, Any]],
    time_zone: str | None = None,
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    daily_site: dict[str, dict[str, Any]] = {}
    for row in site_rows:
        d = row["dimensionValues"][0]["value"]
        vals = [x["value"] for x in row["metricValues"]]
        sessions = int(float(vals[3]))
        engaged = int(float(vals[4]))
        dur = round(float(vals[6]), 1)
        active = int(float(vals[1]))
        daily_site[d] = {
            "total_users": int(float(vals[0])),
            "active_users": active,
            "new_users": int(float(vals[2])),
            "sessions": sessions,
            "engaged_sessions": engaged,
            "engagement_rate": round(engaged / sessions, 4) if sessions else 0.0,
            "views": int(float(vals[5])),
            "engagement_duration_sec": dur,
            "avg_engagement_per_active_user_sec": round(dur / active, 1) if active else 0.0,
        }

    daily_events: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    for row in event_rows:
        d, ev_name = [x["value"] for x in row["dimensionValues"]]
        users = int(float(row["metricValues"][0]["value"]))
        count = int(float(row["metricValues"][1]["value"]))
        daily_events[d][ev_name] = {"users": users, "events": count}

    by_date_section: dict[str, dict[str, dict[str, dict[str, int]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(lambda: {"events": 0, "path_users_sum": 0}))
    )
    exact_routes_daily: dict[str, dict[str, dict[str, dict[str, int]]]] = defaultdict(lambda: defaultdict(dict))
    path_15s_split: dict[str, dict[str, int]] = defaultdict(
        lambda: {"pre_1224_events": 0, "pre_1224_users_sum": 0, "post_1224_events": 0, "post_1224_users_sum": 0}
    )

    for row in event_path_rows:
        d, ev_name, raw_path = [x["value"] for x in row["dimensionValues"]]
        users = int(float(row["metricValues"][0]["value"]))
        count = int(float(row["metricValues"][1]["value"]))
        norm_path = (raw_path or "/").split("?", 1)[0].strip() or "/"
        if norm_path != "/" and norm_path.endswith("/"):
            norm_path = norm_path.rstrip("/") or "/"
        sec = classify_site_section(norm_path)
        slot = by_date_section[d][sec][ev_name]
        slot["events"] += count
        slot["path_users_sum"] += users

        if norm_path in EXACT_TRACKED_ROUTES or norm_path.startswith("/blog/"):
            prev = exact_routes_daily[norm_path][d].get(ev_name)
            if prev:
                prev["users"] += users
                prev["events"] += count
            else:
                exact_routes_daily[norm_path][d][ev_name] = {"users": users, "events": count}

        if ev_name == "ai_visible_15s":
            p_slot = path_15s_split[norm_path]
            if d <= "20261223":
                p_slot["pre_1224_events"] += count
                p_slot["pre_1224_users_sum"] += users
            else:
                p_slot["post_1224_events"] += count
                p_slot["post_1224_users_sum"] += users

    top_15s_paths = [
        {"path": p, "section": classify_site_section(p), **vals}
        for p, vals in sorted(
            path_15s_split.items(),
            key=lambda kv: (-(kv[1]["pre_1224_events"] + kv[1]["post_1224_events"]), kv[0]),
        )[:60]
    ]

    daily_channels: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in channel_rows:
        d, ch = [x["value"] for x in row["dimensionValues"]]
        vals = [x["value"] for x in row["metricValues"]]
        daily_channels[d][ch] = {
            "users": int(float(vals[0])),
            "sessions": int(float(vals[1])),
            "engaged_sessions": int(float(vals[2])),
            "views": int(float(vals[3])),
            "engagement_duration_sec": round(float(vals[4]), 1),
        }

    all_dates = sorted(set(daily_site) | set(daily_events) | set(by_date_section) | set(daily_channels))
    timeline = []
    for d in all_dates:
        s = daily_site.get(d, {})
        ev = daily_events.get(d, {})
        v15_users = (ev.get("ai_visible_15s") or {}).get("users", 0)
        total_u = s.get("total_users", 0)
        sessions = s.get("sessions", 0)
        timeline.append(
            {
                "date": d,
                "site": s,
                "events": ev,
                "visible_15s_user_rate": round(v15_users / total_u, 4) if total_u else 0.0,
                "visible_15s_per_session": round(v15_users / sessions, 4) if sessions else 0.0,
                "sections": {sec: dict(evs) for sec, evs in sorted(by_date_section.get(d, {}).items())},
                "channels": daily_channels.get(d, {}),
            }
        )

    return {
        "enabled": True,
        "time_zone": time_zone,
        "errors": errors or {},
        "daily_timeline": timeline,
        "exact_routes_daily": {route: dict(sorted(days.items())) for route, days in sorted(exact_routes_daily.items())},
        "top_visible_15s_paths": top_15s_paths,
    }


def fetch_ga4_engagement(start_date: str, end_date: str = "today") -> dict[str, Any]:
    if not os.environ.get("GA4_OAUTH_JSON") or not os.environ.get("GA4_PROPERTY_ID"):
        return {"enabled": False}
    errors: dict[str, str] = {}
    site_rows: list[dict[str, Any]] = []
    event_rows: list[dict[str, Any]] = []
    event_path_rows: list[dict[str, Any]] = []
    channel_rows: list[dict[str, Any]] = []
    time_zone: str | None = None

    with authorized("GA4_OAUTH_JSON", GA4_SCOPE) as session:
        query = ga_client(session, os.environ["GA4_PROPERTY_ID"])
        try:
            resp = query(
                {
                    "dateRanges": [{"startDate": start_date, "endDate": end_date}],
                    "dimensions": [{"name": "date"}],
                    "metrics": [
                        {"name": "totalUsers"},
                        {"name": "activeUsers"},
                        {"name": "newUsers"},
                        {"name": "sessions"},
                        {"name": "engagedSessions"},
                        {"name": "screenPageViews"},
                        {"name": "userEngagementDuration"},
                    ],
                    "orderBys": [{"dimension": {"dimensionName": "date"}}],
                    "limit": "500",
                }
            )
            time_zone = (resp.get("metadata") or {}).get("timeZone")
            site_rows = resp.get("rows", [])
        except Exception as exc:
            errors["daily_site"] = str(exc)[:160]

        try:
            resp = query(
                {
                    "dateRanges": [{"startDate": start_date, "endDate": end_date}],
                    "dimensions": [{"name": "date"}, {"name": "eventName"}],
                    "metrics": [{"name": "totalUsers"}, {"name": "eventCount"}],
                    "dimensionFilter": {
                        "filter": {
                            "fieldName": "eventName",
                            "inListFilter": {
                                "values": [
                                    "ai_visible_15s",
                                    "ai_human_interaction",
                                    "page_view",
                                    "session_start",
                                    "user_engagement",
                                    "first_visit",
                                ]
                            },
                        }
                    },
                    "orderBys": [{"dimension": {"dimensionName": "date"}}],
                    "limit": "5000",
                }
            )
            event_rows = resp.get("rows", [])
        except Exception as exc:
            errors["daily_events"] = str(exc)[:160]

        try:
            offset = 0
            total = None
            while True:
                resp = query(
                    {
                        "dateRanges": [{"startDate": start_date, "endDate": end_date}],
                        "dimensions": [{"name": "date"}, {"name": "eventName"}, {"name": "pagePath"}],
                        "metrics": [{"name": "totalUsers"}, {"name": "eventCount"}],
                        "dimensionFilter": {
                            "filter": {
                                "fieldName": "eventName",
                                "inListFilter": {
                                    "values": ["ai_visible_15s", "ai_human_interaction", "page_view"]
                                },
                            }
                        },
                        "limit": "20000",
                        "offset": str(offset),
                    }
                )
                if total is None:
                    total = int(resp.get("rowCount", 0))
                batch = resp.get("rows", [])
                event_path_rows.extend(batch)
                offset += len(batch)
                if not batch or offset >= total or offset >= 60000:
                    break
        except Exception as exc:
            errors["daily_event_paths"] = str(exc)[:160]

        try:
            resp = query(
                {
                    "dateRanges": [{"startDate": start_date, "endDate": end_date}],
                    "dimensions": [{"name": "date"}, {"name": "sessionDefaultChannelGroup"}],
                    "metrics": [
                        {"name": "totalUsers"},
                        {"name": "sessions"},
                        {"name": "engagedSessions"},
                        {"name": "screenPageViews"},
                        {"name": "userEngagementDuration"},
                    ],
                    "orderBys": [{"dimension": {"dimensionName": "date"}}],
                    "limit": "5000",
                }
            )
            channel_rows = resp.get("rows", [])
        except Exception as exc:
            errors["daily_channels"] = str(exc)[:160]

    return aggregate_ga4_engagement(
        site_rows=site_rows,
        event_rows=event_rows,
        event_path_rows=event_path_rows,
        channel_rows=channel_rows,
        time_zone=time_zone,
        errors=errors,
    )


def fetch_live_sitemaps(session) -> dict[str, Any]:
    def get_locs(url: str) -> list[str]:
        resp = session.get(url, timeout=35, allow_redirects=False)
        require(resp.status_code == 200, f"sitemap_http_{resp.status_code}")
        return [
            node.text.strip()
            for node in ElementTree.fromstring(resp.content).iterfind(".//{*}loc")
            if node.text and node.text.strip()
        ]

    def ingest_page_loc(loc: str, live_articles: set[str], live_dailies: set[str], live_blogs: set[str]) -> None:
        pid = article(loc)
        if pid:
            live_articles.add(pid)
            return
        path = normalize_non_article_path(loc)
        if not path:
            return
        if path == "/daily" or path.startswith("/daily/"):
            live_dailies.add(path)
        elif path == "/blog" or path.startswith("/blog/"):
            live_blogs.add(path)

    index_urls = get_locs(SITE + "/sitemap.xml")
    live_articles: set[str] = set()
    live_dailies: set[str] = set()
    live_blogs: set[str] = set()

    for sm_url in index_urls:
        name = sm_url.rsplit("/", 1)[-1]
        if name.endswith(".xml") and name.startswith("sitemap-"):
            if re.fullmatch(r"sitemap-articles-\d{4}\.xml", name):
                for loc in get_locs(sm_url):
                    pid = article(loc)
                    if pid:
                        live_articles.add(pid)
            elif name == "sitemap-pages.xml":
                for loc in get_locs(sm_url):
                    path = normalize_non_article_path(loc)
                    if path and (path == "/daily" or path.startswith("/daily/")):
                        live_dailies.add(path)
            elif name == "sitemap-blog.xml":
                for loc in get_locs(sm_url):
                    path = normalize_non_article_path(loc)
                    if path:
                        live_blogs.add(path)
            else:
                for loc in get_locs(sm_url):
                    ingest_page_loc(loc, live_articles, live_dailies, live_blogs)
        else:
            ingest_page_loc(sm_url, live_articles, live_dailies, live_blogs)

    return {
        "article_ids": live_articles,
        "daily_paths": live_dailies,
        "blog_paths": live_blogs,
        "counts": {
            "live_articles": len(live_articles),
            "live_dailies": len(live_dailies),
            "live_blogs": len(live_blogs),
        },
    }


def supabase_get_range(
    session,
    base_url: str,
    headers: dict[str, str],
    table: str,
    select: str,
    start_ts: str,
    max_rows: int = 50000,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    endpoint = base_url.rstrip("/") + "/rest/v1/" + table
    offset = 0
    while offset < max_rows:
        params = [
            ("select", select),
            ("created_at", "gte." + start_ts),
            ("order", "created_at.asc"),
            ("offset", str(offset)),
            ("limit", "1000"),
        ]
        resp = session.get(endpoint, headers=headers, params=params, timeout=45, allow_redirects=False)
        if resp.status_code != 200:
            raise RuntimeError(f"supabase_{table}_http_{resp.status_code}")
        page = resp.json()
        rows.extend(page)
        if len(page) < 1000:
            break
        offset += len(page)
    return rows


def aggregate_first_party_daily(
    site_event_rows: list[dict[str, Any]],
    user_event_rows: list[dict[str, Any]],
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    def to_shanghai_day_and_epoch(ts: str | None) -> tuple[str, float] | None:
        if not ts:
            return None
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(SHANGHAI)
            return dt.strftime("%Y-%m-%d"), dt.timestamp()
        except Exception:
            return None

    day_visitors: dict[str, set[str]] = defaultdict(set)
    day_sessions: dict[str, set[str]] = defaultdict(set)
    day_pv: Counter[str] = Counter()
    day_searches: Counter[str] = Counter()
    session_pv_counts: dict[tuple[str, str], int] = Counter()
    session_span: dict[tuple[str, str], list[float]] = {}
    uid_day_span: dict[tuple[str, str], list[float]] = {}
    sec_visitors: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    sec_sessions: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    sec_pv: dict[str, Counter[str]] = defaultdict(Counter)
    ref_sessions: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    home_visitors_by_day: dict[str, set[str]] = defaultdict(set)

    for row in site_event_rows:
        parsed = to_shanghai_day_and_epoch(row.get("created_at"))
        if not parsed:
            continue
        day_str, epoch = parsed
        ev_type = row.get("event_type") or ""
        uid = str(row.get("uid") or "")
        sid = str(row.get("session_id") or "")
        path = str(row.get("path") or "/")
        sec = classify_site_section(path)

        if uid:
            bounds_u = uid_day_span.get((day_str, uid))
            if bounds_u is None:
                uid_day_span[(day_str, uid)] = [epoch, epoch]
            else:
                if epoch < bounds_u[0]:
                    bounds_u[0] = epoch
                if epoch > bounds_u[1]:
                    bounds_u[1] = epoch

        if sid:
            bounds_s = session_span.get((day_str, sid))
            if bounds_s is None:
                session_span[(day_str, sid)] = [epoch, epoch]
            else:
                if epoch < bounds_s[0]:
                    bounds_s[0] = epoch
                if epoch > bounds_s[1]:
                    bounds_s[1] = epoch

        if ev_type == "page_view":
            day_pv[day_str] += 1
            if uid:
                day_visitors[day_str].add(uid)
                sec_visitors[day_str][sec].add(uid)
                if sec == "home":
                    home_visitors_by_day[day_str].add(uid)
            if sid:
                day_sessions[day_str].add(sid)
                session_pv_counts[(day_str, sid)] += 1
                sec_sessions[day_str][sec].add(sid)
                ref_kind = classify_referrer(row.get("referrer"), row.get("utm_source"))
                if ref_kind != "internal":
                    ref_sessions[day_str][ref_kind].add(sid)
            sec_pv[day_str][sec] += 1
        elif ev_type == "search_query":
            day_searches[day_str] += 1

    ue_counts: dict[str, Counter[str]] = defaultdict(Counter)
    ue_users: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for row in user_event_rows:
        parsed = to_shanghai_day_and_epoch(row.get("created_at"))
        if not parsed:
            continue
        day_str, epoch = parsed
        ev_type = str(row.get("event_type") or "")
        uid = str(row.get("user_id") or "")
        ue_counts[day_str][ev_type] += 1
        if uid:
            ue_users[day_str][ev_type].add(uid)
            bounds_u = uid_day_span.get((day_str, uid))
            if bounds_u is not None:
                if epoch < bounds_u[0]:
                    bounds_u[0] = epoch
                if epoch > bounds_u[1]:
                    bounds_u[1] = epoch

    all_days = sorted(set(day_pv) | set(day_visitors) | set(ue_counts))
    daily_rows = []
    for d in all_days:
        sids = day_sessions.get(d, set())
        uids = day_visitors.get(d, set())
        home_uids = home_visitors_by_day.get(d, set())
        multi_sids = sum(1 for sid in sids if session_pv_counts[(d, sid)] >= 2)
        observed_15s_uids = sum(
            1 for uid in uids if (uid_day_span.get((d, uid), [0.0, 0.0])[1] - uid_day_span.get((d, uid), [0.0, 0.0])[0]) >= 15.0
        )
        impr_uids = ue_users[d].get("impression", set())
        orig_click_uids = ue_users[d].get("click_original", set())
        art_click_uids = ue_users[d].get("click", set())
        daily_rows.append(
            {
                "date": d,
                "unique_visitors": len(uids),
                "unique_sessions": len(sids),
                "page_views": day_pv[d],
                "multi_page_sessions": multi_sids,
                "multi_page_session_rate": round(multi_sids / len(sids), 4) if sids else 0.0,
                "multi_event_span_15s_visitors": observed_15s_uids,
                "search_queries": day_searches[d],
                "home_visitors": len(home_uids),
                "home_visitors_with_5s_card_impression": len(home_uids & impr_uids),
                "home_visitors_with_click_original": len(home_uids & orig_click_uids),
                "home_visitors_with_click_article": len(home_uids & art_click_uids),
                "user_events": {
                    "impression_events": ue_counts[d]["impression"],
                    "impression_users": len(impr_uids),
                    "click_events": ue_counts[d]["click"],
                    "click_users": len(art_click_uids),
                    "click_original_events": ue_counts[d]["click_original"],
                    "click_original_users": len(orig_click_uids),
                },
                "by_section": {
                    sec: {
                        "visitors": len(sec_visitors[d][sec]),
                        "sessions": len(sec_sessions[d][sec]),
                        "page_views": pv_cnt,
                    }
                    for sec, pv_cnt in sorted(sec_pv[d].items(), key=lambda kv: (-kv[1], kv[0]))
                },
                "by_referrer": {
                    rk: len(r_sids)
                    for rk, r_sids in sorted(ref_sessions[d].items(), key=lambda kv: (-len(kv[1]), kv[0]))
                },
            }
        )

    return {
        "time_zone": "Asia/Shanghai",
        "errors": errors or {},
        "site_event_row_count": len(site_event_rows),
        "user_event_row_count": len(user_event_rows),
        "daily": daily_rows,
    }


def fetch_first_party_daily(
    session,
    base_url: str,
    service_key: str,
    start_date: date,
) -> dict[str, Any]:
    headers = supabase_headers(service_key)
    start_ts = datetime.combine(start_date, datetime.min.time(), SHANGHAI).isoformat()
    errors: dict[str, str] = {}
    site_rows: list[dict[str, Any]] = []
    user_rows: list[dict[str, Any]] = []

    try:
        site_rows = supabase_get_range(
            session,
            base_url,
            headers,
            "site_events",
            "created_at,event_type,uid,session_id,path,referrer,utm_source",
            start_ts,
        )
    except Exception as exc:
        errors["site_events"] = str(exc)[:160]

    try:
        user_rows = supabase_get_range(
            session,
            base_url,
            headers,
            "user_events",
            "created_at,event_type,user_id,item_id",
            start_ts,
        )
    except Exception as exc:
        errors["user_events"] = str(exc)[:160]

    return aggregate_first_party_daily(site_rows, user_rows, errors=errors)


def truncate_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "...[truncated]"


def fetch_db_context(
    session,
    base_url: str,
    service_key: str,
    pids: list[str],
    start_90d: date,
    end_date: date,
) -> dict[str, Any]:
    headers = supabase_headers(service_key)

    display_rows = supabase_get_in(
        session,
        base_url,
        headers,
        "display_items",
        "processed_item_id,snapshot_date,source_name,content_type,original_url,author,processed_title,summary,category,tags,keywords,aha_index,expert_insight,rank",
        "processed_item_id",
        pids,
    )
    processed_rows = supabase_get_in(
        session,
        base_url,
        headers,
        "processed_items",
        "item_id,snapshot_date,raw_title,processed_title,summary,category,tags,keywords,original_url,source_name,author,aha_index,expert_insight",
        "item_id",
        pids,
    )
    content_rows = supabase_get_in(
        session,
        base_url,
        headers,
        "items_content",
        "item_id,raw_body,enriched_body,enriched_source",
        "item_id",
        pids,
    )
    enrichment_rows = supabase_get_in(
        session,
        base_url,
        headers,
        "item_enrichments",
        "item_id,snapshot_date,enrichment_type,enricher_name,data",
        "item_id",
        pids,
    )

    start_ts = datetime.combine(start_90d, datetime.min.time(), PACIFIC).isoformat()
    stop_ts = datetime.combine(end_date + DAY, datetime.min.time(), PACIFIC).isoformat()
    event_rows = supabase_get_in(
        session,
        base_url,
        headers,
        "user_events",
        "item_id,event_type",
        "item_id",
        pids,
        extra_params=[
            ("created_at", "gte." + start_ts),
            ("created_at", "lt." + stop_ts),
            ("event_type", "in.(click,click_original)"),
        ],
    )

    display_by_pid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in display_rows:
        display_by_pid[row["processed_item_id"]].append(row)

    processed_by_pid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in processed_rows:
        processed_by_pid[row["item_id"]].append(row)

    content_by_pid = {
        row["item_id"]: {
            "enriched_source": row.get("enriched_source"),
            "raw_body": truncate_text(row.get("raw_body"), MAX_RAW_BODY_CHARS),
            "enriched_body": truncate_text(row.get("enriched_body"), MAX_ENRICHED_BODY_CHARS),
        }
        for row in content_rows
    }

    enrichments_by_pid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in enrichment_rows:
        serialized = json.dumps(row.get("data"), ensure_ascii=False)
        data_val: Any = row.get("data")
        if len(serialized) > MAX_ENRICHMENT_DATA_CHARS:
            data_val = truncate_text(serialized, MAX_ENRICHMENT_DATA_CHARS)
        enrichments_by_pid[row["item_id"]].append(
            {
                "snapshot_date": row.get("snapshot_date"),
                "enrichment_type": row.get("enrichment_type"),
                "enricher_name": row.get("enricher_name"),
                "data": data_val,
            }
        )

    events_by_pid: dict[str, dict[str, int]] = defaultdict(lambda: {"site_clicks_90d": 0, "original_clicks_90d": 0})
    for row in event_rows:
        pid = row["item_id"]
        if row["event_type"] == "click":
            events_by_pid[pid]["site_clicks_90d"] += 1
        elif row["event_type"] == "click_original":
            events_by_pid[pid]["original_clicks_90d"] += 1

    return {
        "display": display_by_pid,
        "processed": processed_by_pid,
        "content": content_by_pid,
        "enrichments": enrichments_by_pid,
        "events": events_by_pid,
    }


def click_concentration(article_metrics: dict[str, dict[str, Any]]) -> dict[str, Any]:
    clicks_sorted = sorted((m["clicks"] for m in article_metrics.values()), reverse=True)
    total_clicks = sum(clicks_sorted)
    nonzero_pages = sum(1 for c in clicks_sorted if c > 0)
    buckets = {}
    for n in (10, 20, 50, 100, 150, 200):
        top_sum = sum(clicks_sorted[:n])
        buckets[f"top_{n}"] = {
            "clicks": top_sum,
            "share": round(top_sum / total_clicks, 4) if total_clicks else 0.0,
        }
    return {
        "total_article_clicks": total_clicks,
        "articles_with_impressions": len(article_metrics),
        "articles_with_clicks": nonzero_pages,
        "buckets": buckets,
    }


def assemble_report(
    windows: dict[str, dict[str, Any]],
    site_totals: dict[str, dict[str, Any]],
    candidates: list[str],
    reasons: dict[str, list[str]],
    queries_90d: dict[str, list[dict[str, Any]]],
    queries_long: dict[str, list[dict[str, Any]]],
    ga4_map: dict[str, dict[str, int]],
    ga4_meta: dict[str, Any],
    sitemaps: dict[str, Any],
    db_ctx: dict[str, Any],
    date_ranges: dict[str, list[str]],
    gsc_daily_30d: list[dict[str, Any]] | None = None,
    ga4_engagement: dict[str, Any] | None = None,
    first_party_daily: dict[str, Any] | None = None,
) -> dict[str, Any]:
    zero = {"clicks": 0, "impressions": 0, "ctr": 0.0, "position": 0.0}
    w30 = windows["30d"]["articles"]
    w90 = windows["90d"]["articles"]
    wlong = windows[f"{LONG_WINDOW_DAYS}d"]["articles"]

    records = []
    for idx, pid in enumerate(candidates, start=1):
        m30 = w30.get(pid, zero)
        m90 = w90.get(pid, zero)
        mlong = wlong.get(pid, zero)

        d_rows = sorted(db_ctx["display"].get(pid, []), key=lambda r: r.get("snapshot_date") or "", reverse=True)
        p_rows = sorted(db_ctx["processed"].get(pid, []), key=lambda r: r.get("snapshot_date") or "", reverse=True)
        latest = d_rows[0] if d_rows else (p_rows[0] if p_rows else {})
        editions = sorted({r["snapshot_date"] for r in d_rows if r.get("snapshot_date")})
        raw_title = p_rows[0].get("raw_title") if p_rows else None

        rate_30 = m30["clicks"] / 30.0
        rate_90 = m90["clicks"] / 90.0
        trend_30_vs_90 = round(rate_30 / rate_90, 2) if rate_90 > 0 else (1.0 if rate_30 > 0 else 0.0)
        share_90_of_long = round(m90["clicks"] / mlong["clicks"], 3) if mlong["clicks"] > 0 else 0.0

        ga = ga4_map.get(pid, {"views_90d": 0, "engaged_sessions_90d": 0})
        ev = db_ctx["events"].get(pid, {"site_clicks_90d": 0, "original_clicks_90d": 0})
        q_list = queries_90d.get(pid) or queries_long.get(pid) or []
        q_window = "90d" if queries_90d.get(pid) else (f"{LONG_WINDOW_DAYS}d" if queries_long.get(pid) else "none")

        records.append(
            {
                "rank": idx,
                "pid": pid,
                "url": f"{SITE}/article/{pid}",
                "in_live_sitemap": pid in sitemaps["article_ids"],
                "selection_reasons": reasons.get(pid, []),
                "gsc_30d": m30,
                "gsc_90d": m90,
                f"gsc_{LONG_WINDOW_DAYS}d": mlong,
                "trend_30d_vs_90d": trend_30_vs_90,
                "share_90d_of_long": share_90_of_long,
                "ga4_90d": ga,
                "site_events_90d": ev,
                "top_queries_window": q_window,
                "top_queries": q_list,
                "article": {
                    "processed_title": latest.get("processed_title"),
                    "raw_title": raw_title,
                    "summary": latest.get("summary"),
                    "expert_insight": latest.get("expert_insight"),
                    "category": latest.get("category"),
                    "tags": latest.get("tags") or [],
                    "keywords": latest.get("keywords") or [],
                    "source_name": latest.get("source_name"),
                    "content_type": latest.get("content_type"),
                    "author": latest.get("author"),
                    "original_url": latest.get("original_url"),
                    "aha_index": latest.get("aha_index"),
                    "editions": editions,
                    "first_date": editions[0] if editions else latest.get("snapshot_date"),
                    "latest_date": editions[-1] if editions else latest.get("snapshot_date"),
                    "in_display_items": bool(d_rows),
                    "in_processed_items": bool(p_rows),
                },
                "content": db_ctx["content"].get(pid),
                "enrichments": db_ctx["enrichments"].get(pid, []),
            }
        )

    non_art_90 = windows["90d"]["non_articles"]
    non_art_long = windows[f"{LONG_WINDOW_DAYS}d"]["non_articles"]
    top_non_articles = []
    for path in sorted(
        set(non_art_90) | set(non_art_long),
        key=lambda p: (
            -non_art_90.get(p, zero)["clicks"],
            -non_art_long.get(p, zero)["clicks"],
            -non_art_90.get(p, zero)["impressions"],
            p,
        ),
    )[:50]:
        top_non_articles.append(
            {
                "path": path,
                "gsc_90d": non_art_90.get(path, zero),
                f"gsc_{LONG_WINDOW_DAYS}d": non_art_long.get(path, zero),
            }
        )

    return {
        "generated_at": datetime.now(PACIFIC).isoformat(),
        "date_ranges": date_ranges,
        "site_totals": site_totals,
        "gsc_daily_30d": gsc_daily_30d or [],
        "sitemap_counts": sitemaps["counts"],
        "ga4_meta": ga4_meta,
        "ga4_engagement_30d": ga4_engagement or {"enabled": False},
        "first_party_daily_30d": first_party_daily or {},
        "daily_edition_gsc": {
            "30d": windows["30d"]["daily_totals"],
            "90d": windows["90d"]["daily_totals"],
            f"{LONG_WINDOW_DAYS}d": windows[f"{LONG_WINDOW_DAYS}d"]["daily_totals"],
        },
        "article_concentration": {
            "30d": click_concentration(w30),
            "90d": click_concentration(w90),
            f"{LONG_WINDOW_DAYS}d": click_concentration(wlong),
        },
        "candidate_count": len(records),
        "candidates": records,
        "top_non_article_pages": top_non_articles,
    }


def write_outputs(report: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "gsc-top-articles.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_path = out_dir / "gsc-top-articles.csv"
    fieldnames = [
        "rank",
        "pid",
        "url",
        "in_live_sitemap",
        "clicks_30d",
        "clicks_90d",
        f"clicks_{LONG_WINDOW_DAYS}d",
        "impressions_90d",
        "ctr_90d",
        "position_90d",
        "trend_30d_vs_90d",
        "share_90d_of_long",
        "ga4_views_90d",
        "ga4_engaged_90d",
        "site_clicks_90d",
        "original_clicks_90d",
        "first_date",
        "latest_date",
        "category",
        "source_name",
        "processed_title",
        "top_queries_3",
        "selection_reasons",
        "original_url",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in report["candidates"]:
            art = row["article"]
            top3 = " | ".join(
                f"{q['query']} ({q['clicks']}/{q['impressions']})" for q in row["top_queries"][:3]
            )
            writer.writerow(
                {
                    "rank": row["rank"],
                    "pid": row["pid"],
                    "url": row["url"],
                    "in_live_sitemap": row["in_live_sitemap"],
                    "clicks_30d": row["gsc_30d"]["clicks"],
                    "clicks_90d": row["gsc_90d"]["clicks"],
                    f"clicks_{LONG_WINDOW_DAYS}d": row[f"gsc_{LONG_WINDOW_DAYS}d"]["clicks"],
                    "impressions_90d": row["gsc_90d"]["impressions"],
                    "ctr_90d": row["gsc_90d"]["ctr"],
                    "position_90d": row["gsc_90d"]["position"],
                    "trend_30d_vs_90d": row["trend_30d_vs_90d"],
                    "share_90d_of_long": row["share_90d_of_long"],
                    "ga4_views_90d": row["ga4_90d"]["views_90d"],
                    "ga4_engaged_90d": row["ga4_90d"]["engaged_sessions_90d"],
                    "site_clicks_90d": row["site_events_90d"]["site_clicks_90d"],
                    "original_clicks_90d": row["site_events_90d"]["original_clicks_90d"],
                    "first_date": art.get("first_date") or "",
                    "latest_date": art.get("latest_date") or "",
                    "category": art.get("category") or "",
                    "source_name": art.get("source_name") or "",
                    "processed_title": art.get("processed_title") or art.get("raw_title") or "",
                    "top_queries_3": top3,
                    "selection_reasons": ",".join(row["selection_reasons"]),
                    "original_url": art.get("original_url") or "",
                }
            )

    c90 = report["article_concentration"]["90d"]
    clong = report["article_concentration"][f"{LONG_WINDOW_DAYS}d"]
    lines = [
        f"# AmazingIndex GSC SEO 迁移审计报告 ({report['date_ranges']['90d'][0]} ~ {report['date_ranges']['90d'][1]})",
        "",
        "## 整站与文章流量概览",
        f"- 线上 Sitemap 文章总数: **{report['sitemap_counts']['live_articles']}**，日报期数页: **{report['sitemap_counts']['live_dailies']}**，博客页: **{report['sitemap_counts']['live_blogs']}**",
        f"- 整站近 90 天总点击: **{report['site_totals']['90d']['clicks']}**（曝光 {report['site_totals']['90d']['impressions']}）",
        f"- `/article/*` 近 90 天总点击: **{c90['total_article_clicks']}**（有点击文章 {c90['articles_with_clicks']} 篇 / 有曝光 {c90['articles_with_impressions']} 篇）",
        f"- `/daily/*` 近 90 天总点击: **{report['daily_edition_gsc']['90d']['clicks']}**（曝光 {report['daily_edition_gsc']['90d']['impressions']}）",
        f"- 导出候选文章总数: **{report['candidate_count']}**",
        "",
        "## 文章点击集中度",
        "| 分档 | 近 90 天点击 | 占全站文章点击比 | 近 450 天点击 | 占 450 天文章点击比 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for n in (10, 20, 50, 100, 150, 200):
        b90 = c90["buckets"][f"top_{n}"]
        bl = clong["buckets"][f"top_{n}"]
        lines.append(
            f"| Top {n} | {b90['clicks']} | {b90['share']*100:.1f}% | {bl['clicks']} | {bl['share']*100:.1f}% |"
        )

    lines.extend(
        [
            "",
            "## Top 30 文章速览（按近 90 天点击）",
            "| # | 90d点击 | 30d点击 | 450d点击 | 90d曝光 | 排名 | 标题 | 核心搜索词 |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
        ]
    )
    for row in report["candidates"][:30]:
        title = (row["article"].get("processed_title") or row["article"].get("raw_title") or row["pid"]).replace("|", "/")
        top_q = " / ".join(q["query"].replace("|", "/") for q in row["top_queries"][:3])
        lines.append(
            f"| {row['rank']} | {row['gsc_90d']['clicks']} | {row['gsc_30d']['clicks']} | "
            f"{row[f'gsc_{LONG_WINDOW_DAYS}d']['clicks']} | {row['gsc_90d']['impressions']} | "
            f"{row['gsc_90d']['position']} | {title} | {top_q} |"
        )
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_export(out_dir: Path, top_n: int = 200) -> dict[str, Any]:
    import requests

    today = datetime.now(PACIFIC).date()
    with authorized("GSC_OAUTH_JSON", GSC_SCOPE) as gsc_session:
        query = search_query(gsc_session)
        end = latest_final_date(query, today)
        ranges = {
            "30d": [str(end - 29 * DAY), str(end)],
            "90d": [str(end - 89 * DAY), str(end)],
            f"{LONG_WINDOW_DAYS}d": [str(end - (LONG_WINDOW_DAYS - 1) * DAY), str(end)],
        }
        site_totals = {name: fetch_site_totals(query, s, e) for name, (s, e) in ranges.items()}
        gsc_daily_30d = fetch_gsc_daily(query, *ranges["30d"])
        windows = {name: fetch_page_window(query, s, e) for name, (s, e) in ranges.items()}
        candidates, reasons = select_candidates(
            windows["30d"]["articles"],
            windows["90d"]["articles"],
            windows[f"{LONG_WINDOW_DAYS}d"]["articles"],
            top_n=top_n,
        )
        queries_90d = fetch_top_queries(query, candidates, *ranges["90d"])
        missing_q = [pid for pid in candidates if not queries_90d.get(pid)]
        queries_long = fetch_top_queries(query, missing_q, *ranges[f"{LONG_WINDOW_DAYS}d"]) if missing_q else {}

    ga4_map, ga4_meta = fetch_ga4_90d(*ranges["90d"])
    ga4_engagement = fetch_ga4_engagement(ranges["30d"][0], "today")

    with requests.Session() as http:
        sitemaps = fetch_live_sitemaps(http)
        db_ctx = fetch_db_context(
            http,
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SERVICE_ROLE_KEY"],
            candidates,
            date.fromisoformat(ranges["90d"][0]),
            end,
        )
        first_party_daily = fetch_first_party_daily(
            http,
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SERVICE_ROLE_KEY"],
            date.fromisoformat(ranges["30d"][0]),
        )

    report = assemble_report(
        windows=windows,
        site_totals=site_totals,
        candidates=candidates,
        reasons=reasons,
        queries_90d=queries_90d,
        queries_long=queries_long,
        ga4_map=ga4_map,
        ga4_meta=ga4_meta,
        sitemaps=sitemaps,
        db_ctx=db_ctx,
        date_ranges=ranges,
        gsc_daily_30d=gsc_daily_30d,
        ga4_engagement=ga4_engagement,
        first_party_daily=first_party_daily,
    )
    write_outputs(report, out_dir)
    return {
        "end_date": str(end),
        "start_90d": ranges["90d"][0],
        "start_long": ranges[f"{LONG_WINDOW_DAYS}d"][0],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export GSC Top N SEO migration audit to a directory.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory for JSON/CSV/Markdown outputs.")
    parser.add_argument("--top-n", type=int, default=200, help="Primary Top N articles by 90d GSC clicks.")
    args = parser.parse_args(argv)

    meta = run_export(args.out_dir, top_n=args.top_n)
    # Never print URLs, queries, titles, or traffic metrics in public CI logs.
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"SEO migration export complete ({meta['start_90d']}..{meta['end_date']})")
    else:
        print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
