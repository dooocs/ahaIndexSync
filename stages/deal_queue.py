"""Persistent rotation. A queue entry can schedule work, never grant publication."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from datetime import timedelta
import hashlib
import json
from stages.deal_bundles import is_bundle
import re

from stages.deal_publication import origin
from stages.deal_review import instant
from stages.deal_sources import FOLLOW_UP, LEADS, pack_slug, source_link


def fingerprint(row):
    data = [row.get(k) for k in ('title', 'content', 'deal')]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def key(row):
    return origin(row["sub_source_type"], row["url"])


def load(path, now):
    if not path or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
        return {k:v for k,v in data.items() if now-timedelta(days=21) < instant(v["seen"]) <= now
                and instant(v["first"]) <= now and (not v.get("last") or instant(v["last"]) <= now)}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {}


def choose(rows, audit, seeds, screens, now, state, active, limit):
    """Refresh published and proven offers outside the prospect budget.
    Give every eligible source a turn before filling extra slots from large feeds.
    """
    always, lanes, reposts = [], defaultdict(lambda: defaultdict(list)), set()
    has_azure = any(rows[j]["sub_source_type"] == "deals_azure_student" for j in seeds)
    for i in sorted(screens.keys() | seeds.keys(), key=lambda i: (-screens.get(i,[0])[0],i)):
        row, log = rows[i], audit[i]
        if log["status"] in ("不入选","重复"):
            continue
        slug, source = pack_slug(row), row["sub_source_type"]
        if slug == "microsoft" and has_azure:
            log.update(status="重复", reason="Azure 学生权益已使用微软直接来源复核")
            continue
        ident, checksum = key(row), fingerprint(row)
        prior = state.get(ident, {})
        changed = bool(prior) and prior.get("hash") != checksum
        log["change"] = "changed" if changed else "same" if prior else "new"
        last = None if changed else prior.get("last")
        log["firstReview"] = not prior.get("last")
        state[ident] = dict(hash=checksum, first=prior.get("first", now.isoformat()),
                            seen=now.isoformat(), last=last, retry=prior.get("retry", False))
        if (i in seeds or ident in active or is_bundle(row) or slug == "jetbrains" or
            any(k in row["title"] for k in FOLLOW_UP) or
            (source == "deals_psbc" and "肯德基" in row["title"])):
            log["queue"] = "refresh"
            always.append(i)
            continue
        if not (source_link(row) or slug):
            log["queue"] = "unmapped"
            continue
        if source in LEADS:
            # Only collapse identical terms and descriptions, never distinct tiers.
            signature = re.sub(r"\s+", "", row["title"] + row["content"]) + json.dumps(row["deal"],sort_keys=True)
            if signature in reposts:
                log.update(status="重复", reason="相同权益正文和条款的重复转载", queue="repost")
                continue
            reposts.add(signature)
        if last and now-instant(last) < timedelta(hours=6 if prior.get('retry') else 24):
            log["queue"] = "cooldown"
            continue
        priority = screens[i][0]
        if priority < 3 and not slug:
            log["queue"] = "lowPriority"
            continue
        # Unseen or changed leads first. Aged work must not starve.
        age = now - instant(last or state[ident]["first"])
        lane = 0 if age >= timedelta(days=3) else 1 if not last else 2
        if priority == 3 and not slug:
            lane = 3
        log["queue"] = "waiting"
        lanes[lane][source].append(((-priority, -age.total_seconds(), ident), i))

    selected = []
    for lane in sorted(lanes):
        groups = deque(deque(sorted(q)) for q in sorted(lanes[lane].values(), key=min))
        while groups and len(selected) < limit:
            q = groups.popleft()
            _, i = q.popleft()
            audit[i]["queue"] = "selected"
            selected.append(i)
            if q:
                groups.append(q)
    return always + selected


def finish(rows, audit, selected, votes, state, now, path):
    for i in selected:
        state[key(rows[i])].update(last=now.isoformat(), retry=i not in votes)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, sort_keys=True))
    return dict(queue=dict(Counter(d.get("queue","filtered") for d in audit)),
                changes=dict(Counter(d["change"] for d in audit if "change" in d)),
                firstInvestigations=sum(audit[i]["firstReview"] and i in votes for i in selected),
                overdue=sum(d.get("queue")=="waiting" and
                            now-instant(state[key(rows[i])]["last"] or state[key(rows[i])]["first"])>=timedelta(days=1)
                            for i,d in enumerate(audit)),
                retry=len(selected)-len(votes))
