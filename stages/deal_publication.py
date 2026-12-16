"""Publish only reviewed, current fields. Retain unrelated items through transient outages."""
from __future__ import annotations
import json
import hashlib
from pathlib import Path
from datetime import datetime
from urllib.parse import urlsplit

from stages.deal_devices import device_offer
from stages.deal_proposals import live
from stages.deal_review import CN, instant
from stages.deal_sources import HOSTS

PUBLIC = {"title", "benefit", "eligibility", "terms", "source", "url", "evidenceUrl",
          "category", "endsAt", "reviewedAt", "validUntil", "research", "origin"}
GUIDE = {"score", "why", "steps", "alternative", "caution"}


def origin(source, url):
    return hashlib.sha256((source + "\n" + url).encode()).hexdigest()[:24]


def safe_item(o, now):
    try:
        if not live(o, now) or device_offer(o) or set(o) != PUBLIC or set(o["research"]) != GUIDE:
            return False
        desc = o["research"]
        if not (type(desc["score"]) is int and 65 <= desc["score"] <= 100 and
                isinstance(desc["steps"], list) and 1 <= len(desc["steps"]) <= 5):
            return False
        for key in ("url", "evidenceUrl"):
            link = urlsplit(o[key])
            if link.scheme != "https" or link.netloc not in HOSTS or link.query:
                return False
        text = [o[k] for k in PUBLIC - {"research", "endsAt"}] + desc["steps"] + [
            desc["why"], desc["alternative"], desc["caution"]]
        return all(isinstance(s, str) and 0 < len(s.strip()) <= 500 for s in text)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def combine(current, previous, decisions, stats, now):
    if not stats["initial"] or stats["screened"] < stats["initial"] * 0.8:
        raise ValueError("初筛不完整，保留上次清单")
    if not stats["investigated"] or stats["scored"] < stats["investigated"] * 0.7:
        raise ValueError("深度研究覆盖异常，保留上次清单")
    if instant(previous.get("collectedAt") or previous.get("checkedAt") or "1970-01-01T00:00:00Z") > instant(current["collectedAt"]):
        raise ValueError("拒绝旧批次覆盖新批次")
    offers = {o["url"]: o for o in current["offers"]}
    if len(offers) != len(current["offers"]) or any(not safe_item(o, now) for o in offers.values()):
        raise ValueError("公开清单结构、域名或时效异常")
    # Only bridge absence or a fetch failure, never an explicit rejection,
    # changed conditions or withdrawn offer. In particular keep old timestamps.
    checked = {origin(d["source"], d["url"]) for d in decisions if d["source"] and d["url"]
               and d.get("queue") not in ("cooldown", "waiting", "screenFailed")
               and d["reason"] not in ("无法读取可用的核验页面", "深度复核未返回有效依据")}
    for old in previous.get("offers", []):
        if safe_item(old, now) and old["origin"] not in checked:
            offers.setdefault(old["url"], old)
    if not offers and (stats["failures"] or stats["scored"] < stats["investigated"] or
                       stats["screened"] < stats["initial"] or stats["proven"] == 0):
        raise ValueError("核验异常且结果为空，停止自动覆盖并等待检查")
    current["offers"] = sorted(offers.values(), key=lambda o: (-o["research"]["score"], o["title"]))
    return current


def main():
    folder = Path("reviewed")
    report = json.loads((folder/"decisions.json").read_text())
    path = folder/"catalog.json"
    previous = Path("previous.json")
    current = json.loads(path.read_text())
    catalog = combine(current, json.loads(previous.read_text()) if previous.is_file() else {},
                      report["decisions"], report["stats"], datetime.now(CN))
    # A verified offer carried through a transport failure must not also
    # appear in the review queue. Never promote a candidate to an offer.
    active = {o["origin"] for o in catalog["offers"]}
    urls = {o["url"] for o in catalog["offers"]}
    catalog["candidates"] = [c for c in catalog.get("candidates", [])
                              if c["id"] not in active and c["url"] not in urls]
    path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
    print("可发布福利", len(catalog["offers"]))


if __name__ == "__main__":
    main()
