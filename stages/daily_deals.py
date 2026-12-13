"""Optional daily supplement. Offers never enter the regular article roster."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

FIRST_EDITION = date(2026, 12, 14)
MAX_PICKS = 3
CN = timezone(timedelta(hours=8))

# Only link to known activity pages. A scraped lead or a price comparison
# alone is not evidence that the reader can claim a benefit.
SOURCES = {
    "deals_epic_free": ("store.epicgames.com", "Epic 游戏商城", "游戏"),
    "deals_azure_student": ("www.microsoft.com", "Microsoft Azure", "教育"),
    "deals_github_education": ("education.github.com", "GitHub 教育", "教育"),
    "deals_apple_edu": ("www.apple.com.cn", "Apple 教育商店", "教育"),
    "deals_tencent_cloud": ("cloud.tencent.com", "腾讯云", "云服务"),
    "deals_aliyun": ("free.aliyun.com", "阿里云", "云服务"),
    "deals_meituan": ("source.meituan.com", "美团", "生活"),
    "deals_wool_payments": ("bank.vooqqqm.com", "支付优惠汇总", "生活"),
}


def _details(source: str, info: dict, body: str) -> tuple[int, str] | None:
    """Prefer specific, dated benefits and first-party terms to generic offers."""
    benefit = info.get("benefit", "")
    terms = info.get("conditions", "")
    if source == "deals_epic_free" and benefit == "限时免费" and info.get("expires_at"):
        return 100, "国区限时免费，登录 Epic 账户领取"
    if source == "deals_azure_student" and "学校邮箱" in body and "USD" in body and "每年" in body:
        return 95, "需使用符合条件的学校邮箱注册，保留学生资格可每年续领"
    if source == "deals_tencent_cloud" and benefit and terms and "试用" in body:
        config = info.get("variant")
        return (90 if "企业认证" not in terms else 70), " · ".join(
            part for part in (terms, config, f"试用 {benefit}") if part
        )
    if source == "deals_aliyun" and "产品新用户" in terms and "实名" in terms and "免费试用" in body:
        return 75, "面向产品新用户，需实名认证，可用时长及额度因产品而异"
    if source == "deals_github_education" and terms == "GitHub Student Developer Pack":
        lines = body.splitlines()
        if len(lines) > 1 and re.search(r"free|credit|off\b", lines[1], re.I):
            return 85, f"需 GitHub 学生认证 · {lines[1]}"
    if source == "deals_apple_edu" and terms == "教育优惠价" and info.get("price_text"):
        return 65, f"需符合教育优惠资格 · {info['price_text']}"
    if source == "deals_meituan" and info.get("ends_on") and info.get("reduction_text"):
        description = body.split("\n", 1)[-1].split("活动时间")[0].strip()
        if info.get("discount_text") and info["discount_text"] in description:
            return 92, " · ".join(filter(None, [info.get("region"), description]))
    if source == "deals_wool_payments" and info.get("ends_on") and terms and benefit and info.get("region"):
        return 78, f"{info['region']} · {terms}"
    return None


def _instant(value: str) -> datetime:
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("Missing time zone")
    return instant.astimezone(CN)


def _candidate(row: dict, when: datetime):
    source = row["sub_source_type"]
    if source not in SOURCES:
        return None
    host, label, category = SOURCES[source]
    url = row["url"]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != host or re.search(r"[\s\\]", url):
        return None
    info = row["deal"]
    title = " ".join(row["title"].split())
    body = row["content"]
    if not isinstance(info, dict) or not title or len(title) > 72 or not body:
        return None
    if re.search(r"已结束|已失效|已过期|已领完|已抢光|已售罄|抽奖|抽取|抽至|有机会|开盲盒", title + body):
        return None
    if info.get("starts_on") and date.fromisoformat(info["starts_on"]) > when.date():
        return None
    end = info.get("ends_on")
    if end and date.fromisoformat(end) < when.date():
        return None
    if info.get("starts_at") and _instant(info["starts_at"]) > when:
        return None
    if info.get("expires_at"):
        expires = _instant(info["expires_at"])
        if expires <= when:
            return None
        end = expires.strftime("%Y-%m-%d %H:%M")
    details = _details(source, info, body)
    if not details or len(details[1]) > 140:
        return None
    score, detail = details
    return score, category, {
        "title": title, "detail": detail, "source": label, "url": url, "ends": end,
    }


def select_deals(rows: list[dict], when: datetime, exclude: list[dict]) -> list[dict]:
    candidates = []
    for row in rows:
        try:
            offer = _candidate(row, when)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue  # One malformed observation must not drop other sites.
        if offer:
            candidates.append(offer)
    candidates.sort(key=lambda c: (-c[0], c[2]["ends"] or "9999", c[2]["url"]))
    urls = {r.get("url") for r in exclude}
    titles = {r.get("title", "").casefold() for r in exclude}
    picks, sources, categories = [], set(), set()
    # Try distinct categories first, then allow another issuer in a category.
    for diversify in (True, False):
        for _, category, pick in candidates:
            key = pick["title"].casefold()
            if pick["url"] in urls or key in titles or pick["source"] in sources:
                continue
            if diversify and category in categories:
                continue
            picks.append(pick)
            urls.add(pick["url"])
            titles.add(key)
            sources.add(pick["source"])
            categories.add(category)
            if len(picks) == MAX_PICKS:
                return picks
    return picks


def preview_deals(sb, target: date, stories: list[dict]) -> list[dict]:
    if target < FIRST_EDITION:
        return []
    rows = []
    while True:
        page = (sb.rpc("sync_daily_deal_candidates", {"p_date": str(target)})
                .in_("sub_source_type", list(SOURCES))
                .order("sub_source_type").order("url").range(len(rows), len(rows) + 499).execute().data)
        rows.extend(page)
        if len(page) < 500:
            break
    history = (sb.table("daily_archives").select("deal_picks")
               .gte("snapshot_date", str(target - timedelta(days=7)))
               .lt("snapshot_date", str(target)).execute().data)
    exclude = [pick for day in history for pick in day.get("deal_picks") or []]
    exclude.extend({"url": s.get("original_url"), "title": s.get("processed_title") or ""} for s in stories)
    now = datetime.now(CN)
    when = now if target == now.date() else datetime(target.year, target.month, target.day, 2, tzinfo=CN)
    return select_deals(rows, when, exclude)


def save_deals(sb, target: date, stories: list[dict]) -> int:
    """Attach once after normal archive verification. A retry cannot reshuffle a published set."""
    if target < FIRST_EDITION:
        return 0
    try:
        archive = sb.table("daily_archives")
        existing = archive.select("deal_picks").eq("snapshot_date", str(target)).execute().data
        if existing and existing[0].get("deal_picks") is not None:
            return len(existing[0]["deal_picks"])
        picks = preview_deals(sb, target, stories)
        if not picks:
            print(f"::warning::{target} 没有可用优惠，保留正常日报")
            return 0
        saved = (archive.update({"deal_picks": picks}).eq("snapshot_date", str(target))
                 .is_("deal_picks", "null").select("deal_picks").execute().data)
        if saved != [{"deal_picks": picks}]:
            raise RuntimeError("Unconfirmed deal update")
        print(f"[deals] {target} · 额外精选 {len(picks)} 条优惠")
        return len(picks)
    except Exception as exc:
        print(f"::warning::{target} 优惠精选异常 ({type(exc).__name__})，保留正常日报")
        return 0
