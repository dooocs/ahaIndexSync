"""Read-only Google access. A run can propose a batch, never publish one."""

from __future__ import annotations

import re
import time
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from pipeline.article_traffic import (
    GA4_KEEP_VIEWS,
    GSC_SCOPE,
    PACIFIC,
    authorized,
    has_readership,
    load_traffic,
    signals,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
DAY = timedelta(days=1)
SITE = "https://www.amazingindex.com"
PROPERTY = SITE + "/"
RULE = PROPERTY + "web/final/ga4-events/v6"
ID = r"[a-zA-Z0-9_-]{1,128}"


def require(ok, why):
    if not ok:
        raise ValueError(why)


def article(url):
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or parts.netloc not in (
        "amazingindex.com",
        "www.amazingindex.com",
    ):
        return None
    m = re.fullmatch(r"/article/(" + ID + r")(?:/index\.html|/)?", parts.path)
    return m[1] if m else None


def window(end):
    return [(end - DAY * n).isoformat() for n in range(89, -1, -1)]


def metrics(row):
    values = [row["clicks"], row["impressions"]]
    require(
        all(isinstance(x, (int, float)) and x >= 0 and x == int(x) for x in values) and values[1] > 0,
        "invalid_metrics",
    )
    return list(map(int, values))


def pages(query, start, end, pattern=None):
    result = {}
    while True:
        body = {
            "startDate": start,
            "endDate": end,
            "type": "web",
            "dataState": "final",
            "dimensions": ["page"],
            "aggregationType": "byPage",
            "startRow": len(result),
            "rowLimit": 25000,
        }
        if pattern:
            body["dimensionFilterGroups"] = [
                {"filters": [{"dimension": "page", "operator": "includingRegex", "expression": pattern}]}
            ]
        payload = query(body)
        require(payload.get("responseAggregationType") == "byPage", "unexpected_page_response")
        rows = payload.get("rows", [])
        for row in rows:
            (url,) = row["keys"]
            require(url not in result, "duplicate_page")
            result[url] = metrics(row)
        require(len(result) < 50000, "possible_truncation")
        if len(rows) < 25000:
            return result


def collect(query, today):
    # Independent daily totals also determine the final watermark. Never slide
    # across a gap to fill the window with an older reporting day.
    raw = query(
        {
            "startDate": str(today - 100 * DAY),
            "endDate": str(today - DAY),
            "type": "web",
            "dataState": "final",
            "dimensions": ["date"],
            "aggregationType": "byProperty",
            "rowLimit": 250,
        }
    )
    require(raw.get("responseAggregationType") == "byProperty", "unexpected_totals")
    totals = {}
    for row in raw.get("rows", []):
        (d,) = row["keys"]
        require(d not in totals, "duplicate_date")
        totals[d] = metrics(row)
    require(totals, "empty_property")
    end = date.fromisoformat(max(totals))
    require(1 <= (today - end).days <= 5, "stale_watermark")
    days = window(end)
    require(all(d in totals for d in days), "missing_date")
    data = {}
    for d in days:
        values = pages(query, d, d)
        require(values, "missing_pages:" + d)
        require(not totals[d][0] or any(v[0] for v in values.values()), "click_coverage:" + d)
        data[d] = {"site": totals[d], "urls": values}
    require(any(row["site"][0] for row in data.values()), "site_clicks_zero")
    return data


def grouped(row):
    out = defaultdict(lambda: [0, 0])
    for url, (clicks, impressions) in row["urls"].items():
        pid = article(url)
        if pid:
            out[pid][0] += clicks
            out[pid][1] += impressions
    return out


def statistics(row):
    urls = row["urls"]
    result = {"site": row["site"]}
    for name, values in (("pages", urls), ("articles", {u: v for u, v in urls.items() if article(u)})):
        result[name] = [
            sum(x[0] for x in values.values()),
            sum(x[1] for x in values.values()),
            len(values),
            sum(x[0] > 0 for x in values.values()),
        ]
    return result


def compare(current, past):
    """Compare shared dates only. Do not mistake an expired click for loss."""
    issues = []
    overlap = sorted(current.keys() & past.keys())
    if not overlap or max(current) < max(past):
        return ["watermark_or_overlap"]
    old_views, new_views = Counter(), Counter()
    for d in overlap:
        old, new = statistics(past[d]), statistics(current[d])
        for scope in old:
            for index, (a, b) in enumerate(zip(old[scope], new[scope])):
                if (index == 0 and b < a) or (
                    index and a - b >= (50 if index == 1 else 10) and 10 * (a - b) > a
                ):
                    issues.append(
                        f"{d}:{scope}:{['clicks', 'impressions', 'urls', 'clicked_urls'][index]}:{a}->{b}"
                    )
        now = grouped(current[d])
        for pid, counts in grouped(past[d]).items():
            if counts[0] > now[pid][0]:
                issues.append(f"{d}:lost_click:{pid}")
        old_views.update({pid: v[0] for pid, v in past[d]["ga4"].items()})
        new_views.update({pid: v[0] for pid, v in current[d]["ga4"].items()})
        for source in ("ga4", "events"):
            for pid, old_values in past[d][source].items():
                new_values = current[d][source].get(pid, [0, 0])
                if (source == "ga4" and old_values[1] and not new_values[1]) or (
                    source == "events" and any(a > b for a, b in zip(old_values, new_values))
                ):
                    issues.append(f"{d}:lost_{source}:{pid}")
    # Check the protection threshold across all shared days, allowing older views to expire.
    for pid, views in old_views.items():
        if new_views[pid] < GA4_KEEP_VIEWS <= views:
            issues.append(f"lost_ga4_views:{pid}")
    return issues


def checks(data, history, run_day):
    # history has at most one accepted attempt per Shanghai day, plus last trusted run.
    missing, problems, comparisons = [], [], []
    previous = {x["run_day"]: x for x in history if x["rule"] == RULE}
    for n in (1, 2):
        expected = str(run_day - n * DAY)
        if expected not in previous:
            missing.append(expected)
    for day, snap in previous.items():
        if day >= str(run_day):
            continue
        old = snap["snapshot"]
        delta = compare(data, old)
        comparisons.append(
            {
                "day": day,
                "end": max(old),
                "shared": len(old.keys() & data.keys()),
                "differences": len(delta),
            }
        )
        problems.extend(day + "/" + item for item in delta)
    return missing, problems, comparisons


def recheck(query, ids, data):
    """Re-query by small groups, keeping a per-ID result, including URL aliases."""
    results = defaultdict(lambda: [0, 0])
    for i in range(0, len(ids), 20):
        part = ids[i : i + 20]
        expr = (
            r"^https?://(www\.)?amazingindex\.com/article/("
            + "|".join(part)
            + r")(/index\.html|/)?([?#].*)?$"
        )
        require(len(expr) <= 4096, "regex_too_long")
        for url, values in pages(query, min(data), max(data), expr).items():
            pid = article(url)
            require(pid in part, "unexpected_recheck_url")
            for k in (0, 1):
                results[pid][k] += values[k]
    return results


def decide(items, data, query):
    activity = signals(data)
    end = date.fromisoformat(max(data))
    totals = defaultdict(lambda: [0, 0])
    last = {}
    for d in sorted(data):
        for pid, counts in grouped(data[d]).items():
            totals[pid][0] += counts[0]
            totals[pid][1] += counts[1]
            if counts[0]:
                last[pid] = d
    candidates, rows = [], {}
    for item in items:
        pid = item["id"]
        require(re.fullmatch(ID, pid) and pid not in rows, "bad_inventory_id")
        # The inventory returns [] when a real article has no visible edition card.
        # A missing or malformed inventory field must not turn into an empty list.
        dates = item.get("dates")
        require(
            isinstance(dates, list)
            and all(isinstance(d, str) and date.fromisoformat(d).isoformat() == d for d in dates),
            "bad_inventory_dates",
        )
        first = item.get("first_public")
        click = max(last.get(pid, ""), item.get("last_click") or "")
        clicks, impressions = totals[pid]
        usage = activity[pid]
        if item.get("manual_keep"):
            tag = "MANUAL_KEEP"
        elif click >= min(data):
            tag = "KEEP" if clicks else "DATA_ABNORMAL"
        elif has_readership(usage):
            tag = "KEEP"
        elif not first or not item["published"]:
            tag = "DATA_ABNORMAL"
        elif (end - date.fromisoformat(first)).days < 28:
            tag = "PROTECTED"
        else:
            candidates.append(pid)
            tag = "RECHECK"
        rows[pid] = {
            **item,
            **usage,
            "scope": "edition" if dates else "standalone",
            "last_click": click or None,
            "decision": tag,
            "clicks": clicks,
            "impressions": impressions,
        }
    repeated = recheck(query, candidates, data)
    for pid in candidates:
        row = rows[pid]
        c, v = repeated.get(pid, [0, 0])
        row["recheck_clicks"], row["recheck_impressions"] = c, v
        if c:
            row["decision"] = "KEEP"
            row["clicks"] = c
            # Get the actual click day, never manufacture a last-click timestamp.
            row["recheck_conflict"] = True
        elif v != row["impressions"]:
            row["decision"] = "DATA_ABNORMAL"
        elif not v:
            row["decision"] = "NO_RECORD"
        else:
            row["decision"] = "OFFLINE_CANDIDATE"
    return list(rows.values())


def impact(rows, history, day, include_missing=False):
    tags = {"OFFLINE_CANDIDATE"}
    if include_missing:
        tags.add("NO_RECORD")
    ids = {r["id"] for r in rows if r["decision"] in tags}
    before, removed = Counter(), Counter()
    for row in rows:
        before.update(row["dates"])
        if row["id"] in ids:
            removed.update(row["dates"])
    empty = sorted(d for d, n in before.items() if removed[d] == n)
    # Include every published detail URL in the article limits. Only actual cards
    # contribute to edition counts and the independent all-editions guard.
    articles = {r["id"] for r in rows if r["published"]}
    blocked = not articles or not before or ids >= articles or len(empty) == len(before)
    limits = []
    for days, cap in ((0, 5), (30, 10), (90, 20)):
        drop, periods = set(ids), set(empty)
        for batch in history:
            if days and str(day - (days - 1) * DAY) <= batch["day"] <= str(day):
                drop.update(batch["ids"])
                periods.update(batch["empty"])
        if 100 * len(drop) > cap * len(articles | drop) or 100 * len(periods) > cap * len(
            before.keys() | periods
        ):
            limits.append(str(days or "batch") + ":" + str(cap) + "%")
    return {
        "ids": sorted(ids),
        "standalone_count": sum(not r["dates"] and r["id"] in ids for r in rows),
        "empty": empty,
        "blocked": blocked,
        "limits": limits,
        "dates": {d: [n, n - removed[d]] for d, n in sorted(before.items()) if removed[d]},
    }


def sitemap_ids():
    import requests

    def paths(name):
        response = requests.get(SITE + "/" + name, timeout=35, allow_redirects=False)
        require(response.status_code == 200, "sitemap_http")
        return [node.text for node in ElementTree.fromstring(response.content).iterfind(".//{*}loc")]

    ids = set()
    for url in paths("sitemap.xml"):
        if re.fullmatch(re.escape(SITE) + r"/sitemap-articles-\d{4}\.xml", url):
            for loc in paths(url.split("/")[-1]):
                pid = article(loc)
                require(pid and pid not in ids, "invalid_article_sitemap")
                ids.add(pid)
    require(ids, "missing_article_sitemap")
    return ids


def collect_sources(query, today):
    data = collect(query, today)
    ga, events, meta = load_traffic(sorted(data))
    require(set(ga) == set(events) == set(data), "traffic_days_mismatch")
    for source in ("ga4", "user_events"):
        require(not meta[source]["issues"], "traffic_incomplete_" + source)
    for d, row in data.items():
        row.update(ga4=ga[d], events=events[d])
    return data, meta


def build_report(context, query, now, attempt):
    """Run the same checks for read-only inspection and persisted reviews. No RPC writes."""
    run_day = now.astimezone(SHANGHAI).date()
    today = now.astimezone(PACIFIC).date()
    data, sources = collect_sources(query, today)
    missing, errors, refs = checks(data, context["history"], run_day)
    if errors:
        data, sources = collect_sources(query, today)
        missing, errors, refs = checks(data, context["history"], run_day)
    items = [dict(item) for item in context["items"]]
    live = sitemap_ids()
    # A real impression is independent historical evidence that Google knew
    # the article. Never backdate an unseen URL to a re-imported issue date.
    seen = {}
    for d in sorted(data):
        for pid in grouped(data[d]):
            seen.setdefault(pid, d)
    for row in items:
        row["published"] = row["id"] in live
        if row["published"]:
            # A sitemap proves visibility today, but a snapshot date is not
            # necessarily the day this URL first went public.
            row["first_public"] = min(row["first_public"] or str(today), seen.get(row["id"], str(today)))
    if live != {x["id"] for x in items}:
        errors.append("sitemap_inventory_mismatch")
    rows = decide(items, data, query)
    if any(
        r.get("recheck_conflict")
        or (r["decision"] == "DATA_ABNORMAL" and (r["last_click"] or "") >= min(data))
        for r in rows
    ):
        errors.append("historical_click_conflict")
    if not any(r["clicks"] for r in rows):
        errors.append("article_clicks_zero")
    choices = {
        key: impact(rows, context["applied"], run_day, key == "inclusive")
        for key in ("standard", "inclusive")
    }
    state = "blocked" if errors else "warming" if missing else "ready"
    report = {
        "id": attempt,
        "rule": RULE,
        "sources": sources,
        "run_day": str(run_day),
        "start": min(data),
        "end": max(data),
        "state": state,
        "errors": errors[:50],
        "missing": missing,
        "comparisons": refs,
        "counts": dict(Counter(r["decision"] for r in rows)),
        "choices": choices,
        "counts_by_scope": {
            scope: dict(Counter(r["decision"] for r in rows if r["scope"] == scope))
            for scope in ("edition", "standalone")
        },
        "items": rows,
        "inventory": context["inventory"],
    }
    require(datetime.now(SHANGHAI).date() == run_day, "run_crossed_midnight")
    return report, data


def preview(db, query, now, attempt):
    context = db.rpc("daily_review_context", {}).execute().data
    report, data = build_report(context, query, now, attempt)
    db.rpc("daily_record_review", {"report": report, "snapshot": data}).execute()
    print("Review recorded", report["state"], report["start"], report["end"])
    require(not report["errors"], "review_quarantined")


def search_query(session):
    url = (
        "https://www.googleapis.com/webmasters/v3/sites/"
        + quote(PROPERTY, safe="")
        + "/searchAnalytics/query"
    )

    def query(body):
        time.sleep(0.2)
        result = session.post(url, json=body, timeout=45, allow_redirects=False)
        require(result.status_code == 200, f"gsc_http_{result.status_code}")
        return result.json()

    return query


def execute(db, now, attempt):
    with authorized("GSC_OAUTH_JSON", GSC_SCOPE) as session:
        preview(db, search_query(session), now, attempt)


def main():
    from infra.db import get_supabase

    db = get_supabase()
    now = datetime.now(SHANGHAI)
    attempt = str(uuid.uuid4())
    db.rpc("daily_start_review", {"attempt": attempt}).execute()
    try:
        execute(db, now, attempt)
    except Exception as err:
        # Never put HTTP request headers or credentials in the owner report.
        db.rpc("daily_failed_review", {"attempt": attempt, "reason": type(err).__name__}).execute()
        raise


if __name__ == "__main__":
    main()
