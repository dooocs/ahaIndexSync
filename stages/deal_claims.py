"""Verify a new issuer format without trusting generated prices, URLs or eligibility."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import re
from urllib.parse import urlsplit

from stages.deal_evidence import CASH_HOSTS
from stages.deal_proposals import guided
from stages.deal_review import (CASH, CHANCE, CN, OVERSEAS, TRIAL, UNAVAILABLE,
                                approve, cn_scope)
from stages.deal_sources import ISSUERS, LEADS, allowed

# Known issuers may change their page structure. Let the model locate original
# spans, then check all spans in *one* document. Never grant a lead this role.
ISSUER_NAMES = {v[0]: v[1] for k, v in CASH_HOSTS.items() if k != "deals_meituan"}
ISSUER_NAMES.update({"www.mct.gov.cn": "文化和旅游部", "www.czbank.com": "浙商银行",
                     "m.unionpayintl.com": "银联国际"})
DATE = r"\d{4}年\d{1,2}月\d{1,2}日"
NEGATIVE = re.compile(r"名额已|仅受邀|限受邀|不含|除外|返现|需另|仅限新|核实|随机|抽|最高|有机会|至多|低至|分期|自动|借款|贷款|以实际|[<>@]|https?://|微信号|加群")


def verified_claim(row, pages, spans, now):
    """Admit only a fully cited unambiguous cash offer with an explicit date range."""
    if not isinstance(spans, dict):
        return
    parts = [spans.get(k) for k in ("region", "audience", "period", "benefit", "action")]
    if not all(isinstance(s, str) and 1 < len(s) <= 100 for s in parts):
        return
    region, audience, period, benefit, action = parts
    scope = cn_scope(region)
    dates = re.fullmatch(f"({DATE})[至到]({DATE})", period)
    amounts = CASH.findall(benefit)
    if not (scope and dates and len(amounts) == 1 and re.search("用户|持卡人|消费者|游客|市民|居民", audience)
            and re.search("领取|下单|支付|购买|使用|打开", action)):
        return
    threshold, reduction = amounts[0]
    if not 0 < Decimal(reduction) <= Decimal(threshold):
        return
    try:
        start, last = [datetime.strptime(v, "%Y年%m月%d日").replace(tzinfo=CN) for v in dates.groups()]
    except ValueError:
        return
    end = last + timedelta(days=1)
    if not start <= now < end:
        return
    for url, body in pages.items():
        issuer = ISSUER_NAMES.get(urlsplit(url).netloc)
        if not issuer or not allowed(url) or not all(p in body for p in parts):
            continue
        if row["sub_source_type"] in LEADS:
            if set(CASH.findall(row["content"])) != set(amounts):
                continue
        elif ISSUERS.get(row["sub_source_type"]) != urlsplit(url).netloc:
            continue
        a, b = min(body.index(s) for s in parts), max(body.index(s)+len(s) for s in parts)
        if b-a > 1400:
            continue
        context = body[max(0, a-100):b+650]
        if not re.search(r"(?:活动地区|适用地区|覆盖范围|面向|限|仅限|适用范围)[：: ]*" + re.escape(region), context):
            continue
        if set(CASH.findall(context)) != set(amounts) or any(p.search(context) for p in
                (CHANCE, TRIAL, OVERSEAS, UNAVAILABLE, NEGATIVE)):
            continue
        offer = approve(issuer+" · "+scope+"满减", f"满 {threshold} 元减 {reduction} 元",
                        scope+" · "+audience, action, issuer, url, url,
                        (end-timedelta(seconds=1)).isoformat(), "消费优惠")
        return guided(offer, "已有符合条件的订单时，可以在付款前对比满减后的价格。",
                      ["核对发行方公布的时间、地区和适用资格。", action],
                      "适用范围以活动细则为准，付款前请核对实际减免。",
                      "比较其他渠道的最终实付金额，避免额外凑单。", 24)
