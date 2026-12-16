"""Review an individual offer using its terms and verifiable mainland eligibility."""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlsplit

from stages.deal_devices import DEVICE_REASON, device_offer
from stages.deal_evidence import AZURE_REGION, AZURE_TERMS, CASH_HOSTS, app_id, issuer_terms, meituan_terms

CN = timezone(timedelta(hours=8))
AZURE_URL = "https://www.microsoft.com/zh-cn/education/products/azure-for-education"
OVERSEAS = re.compile(
    r"(?:仅(?:限|向|面向)?|只(?:限|向|面向)?|须为|必须(?:持有|使用)|需(?:要)?(?:提供|使用|持有))"
    r"(?:美国|美区|美国境内|海外|境外)(?:当地)?(?:用户|居民|地区|账号|账户|银行卡|信用卡|地址|手机号|发行)|"
    r"(?:仅限|限)美区|(?:仅限|只限|仅面向)(?:美国|美国境内|海外)(?:领取|申请|使用|参加|[，。\s]|$)|"
    r"(?:仅限|要求|必须|须|需要?)(?:绑定|提供|使用|持有)?(?:美国|美区|海外)(?:账单地址|手机号码|信用卡|银行卡|收货地址)|"
    r"(?:us|u\.s\.) (?:billing address|phone number|credit card) (?:is )?required|(?:不支持|不适用|不含|不包括|不面向)(?:中国(?:大陆|内地)?|大陆)|"
    r"\b(?:us|u\.s\.|united states)[ -]?(?:residents?|customers?|accounts?|only)\b.{0,20}(?:only|required)|"
    r"\b(?:us|u\.s\.|united states)[ -]only\b|only (?:available |open )?(?:in|to) (?:the )?(?:us\b|united states)|"
    r"not (?:available|valid) in (?:mainland )?china|(?:must|requires?).{0,24}(?:u\.?s\.?|united states)[ -](?:billing|address|resident|card)",
    re.I,
)
CHANCE = re.compile(r"抽奖|抽取幸运|有机会(?:获得|赢取)|随机(?:减|返|立减)|盲盒|赢取|sweepstakes|raffle", re.I)
UNAVAILABLE = re.compile(r"已过期|已失效|活动已结束|已售罄|已领完|已抢光|名额已满|giveaway (?:has )?ended", re.I)
TRIAL = re.compile(r"免费试用|免费体验.{0,8}天|试用\s*\d|(?:\d+|七|一周)\s*(?:天|日)?(?:的)?(?:免费)?试用|免费\s*(?:7|七)\s*天(?:后|到期)(?:收费|付费|续费)|free trial|trial period|免费周末|试玩版", re.I)
CASH = re.compile(r"满\s*(\d+(?:\.\d+)?)\s*元?\s*(?:立)?减\s*(\d+(?:\.\d+)?)\s*元?(?![\d.折%])")
REGIONS = re.compile(r"北京|上海|天津|重庆|杭州|广州|深圳|南京|成都|武汉|苏州|宁波|西安|厦门|青岛|山东|浙江|江苏|广东|福建|四川|湖北|湖南|河南|河北|陕西|安徽|辽宁|吉林|广西|海南|云南|江西|贵州|山西|甘肃|青海|黑龙江|内蒙古|新疆|宁夏|西藏")


class Verdict(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def hold(reason):
    raise Verdict("待核实", reason)


def reject(reason):
    raise Verdict("不入选", reason)


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamp has no zone")
    return dt.astimezone(CN)


def window(info, now):
    if info.get("starts_on") and date.fromisoformat(info["starts_on"]) > now.date():
        reject("尚未开放领取")
    if info.get("starts_at") and instant(info["starts_at"]) > now:
        reject("尚未开放领取")
    limits = []
    if info.get("ends_on"):
        limits.append(datetime.combine(date.fromisoformat(info["ends_on"]) + timedelta(days=1), time.min, CN))
    if info.get("expires_at"):
        limits.append(instant(info["expires_at"]))
    end = min(limits) if limits else None
    if end and end <= now:
        reject("领取已截止")
    return end.isoformat() if end else None


def cn_scope(region):
    if not region or re.search(r"部分|指定城市|个别|以.*为准|境外|海外|港澳|台湾", region):
        return None
    if region in ("CN", "中国大陆", "中国内地", "全国", "全国通用", "中国大陆地区"):
        return "中国大陆"
    if REGIONS.fullmatch(region.removesuffix("市").removesuffix("省")):
        return region
    return None


def approve(title, benefit, eligibility, terms, source, url, evidence_url, ends, category):
    return dict(title=title, benefit=benefit, eligibility=eligibility, terms=terms,
                source=source, url=url, evidenceUrl=evidence_url, endsAt=ends, category=category)


def review(row, now, evidence):
    if device_offer(row):
        reject(DEVICE_REASON)
    title = row["title"].strip()
    url = row["url"]
    link = urlsplit(url)
    info = row["deal"]
    body = row["content"]
    source = row["sub_source_type"]
    if not title or len(title) > 180 or not body or not isinstance(info, dict):
        hold("缺少可核验的活动正文")
    if link.scheme != "https" or not link.hostname or link.netloc != link.hostname or re.search(r"[\s\\]", url):
        hold("领取网址不明确")
    text = " ".join([title, body, *(str(info.get(k, "")) for k in ("conditions", "region", "benefit"))])
    if source in CASH_HOSTS and link.hostname == CASH_HOSTS[source][0]:
        detail = evidence.get("issuer", {}).get(url)
        if detail:
            verified = meituan_terms(detail) if source == "deals_meituan" else issuer_terms(detail)
            info = {**info, **verified}
            text += " " + detail
    ends = window(info, now)
    if UNAVAILABLE.search(text):
        reject("活动已结束或领完")
    if OVERSEAS.search(text):
        reject("领取条件排除中国大陆普通账户")
    if CHANCE.search(text):
        reject("抽奖或随机返利，实际收益不确定")
    if info.get("kind") == "trial" or TRIAL.search(text):
        reject("到期失去使用权的产品试用")
    if re.search(r"自动续费|自动扣款|auto[- ]?renew", re.sub(r"(?:无(?:需)?|不(?:会)?|免)自动(?:续费|扣款)", "", text), re.I):
        reject("须承担自动续费或扣款条件")

    if source == "deals_azure_student" and url.rstrip("/") == AZURE_URL:
        if not evidence.get("azure") or not re.search(r"100\s*(?:USD|美元)|\$100", body, re.I) or "学校邮箱" not in body:
            hold("未同时确认该学生计划的额度、资格和中国大陆覆盖")
        return approve("Azure 学生云服务额度", "100 美元云服务额度，激活后 12 个月内可用", "中国大陆 · 符合资格的高校学生",
                       "年满 18 岁，在认可的两年制或四年制高校全日制就读。使用学校邮箱验证，申请无需信用卡。",
                       "Microsoft Azure", AZURE_TERMS, AZURE_REGION, ends, "长期权益")

    if source == "deals_epic_free" and link.hostname == "store.epicgames.com" and link.path.startswith("/zh-CN/p/"):
        if (cn_scope(info.get("region")) != "中国大陆" or info.get("kind") != "giveaway" or
                info.get("benefit") != "限时免费" or not ends or not positive_price(info.get("original_price_text"))):
            hold("缺少国区促销、原价或领取截止时间")
        return approve(title, f"国区限时 0 元领取，原价 {info['original_price_text']}", "中国大陆 · Epic 国区账户",
                       "在领取期内登录商城，将游戏加入自己的游戏库。", "Epic 游戏商城", url, url, ends, "限时领取")

    if source == "deals_ios_cn":
        if "内购" in title + str(info.get("benefit", "")):
            hold("应用售价无法证明特定内购项目限免")
        aid = app_id(url)
        app = evidence.get("apps", {}).get(aid, {})
        previous = str(info.get("original_price_text") or "").strip()
        if not positive_price(previous) or not re.fullmatch(r"(?:CN¥|CNY|RMB|[￥¥])\s*[\d,.]+|[\d,.]+\s*(?:元|人民币|CNY|RMB)", previous, re.I):
            hold("未核实同一应用在中国区的人民币历史付费价")
        if re.search(r"订阅后(?:方可|才能)|必须订阅|subscription (?:is )?required", app.get("description") or "", re.I):
            hold("下载免费，核心功能需要另行订阅")
        official = urlsplit(app.get("trackViewUrl", ""))
        if (cn_scope(info.get("region")) != "中国大陆"
                or not re.search(r"限免|限时免费", text) or app.get("price") != 0 or app.get("currency") != "CNY"
                or official.netloc != "apps.apple.com" or official.scheme != "https" or not official.path.startswith("/cn/")
                or not official.path.rstrip("/").endswith(f"/id{aid}")):
            hold("缺少历史付费价或国区 App Store 当前零元售价佐证")
        return approve(app["trackName"], f"国区应用本体当前 0 元，历史售价 {info['original_price_text']}", "中国大陆 · 国区 App Store",
                       "以领取时商店显示的价格为准，优惠仅覆盖应用本体。", "App Store 中国区",
                       f"https://apps.apple.com/cn/app/id{aid}", url, ends, "限免应用")

    if source in CASH_HOSTS and link.hostname == CASH_HOSTS[source][0]:
        scope = cn_scope(info.get("region"))
        if not scope:
            hold("活动未列明大陆可用地区或具体城市")
        if source == "deals_meituan":
            if not detail or not meituan_terms(detail):
                hold("缺少该场活动的详情、领取入口与使用规则")
            if re.search(r"(?:领取入口|资格|参与城市|覆盖范围).{0,15}(?:需|待).{0,12}(?:核实|确认)", detail, re.I):
                hold("活动页提示领取入口或适用资格仍需另行核实")
        amounts = set(CASH.findall(text))
        if len(amounts) != 1 or not ends or re.search(r"最高|至多|低至|随机|最多可|最高可|(?:减|返)\s*\d+\s*[-至~]\s*\d+", text):
            hold("未确认单一确定的满减金额、门槛和截止时间")
        minimum, saving = amounts.pop()
        if not 0 < Decimal(saving) <= Decimal(minimum):
            hold("优惠门槛与减免金额矛盾")
        if not info.get("conditions"):
            hold("缺少发行方的领用资格和渠道说明")
        terms = str(info.get("conditions") or body).replace("\n", " ").strip()
        if len(terms) > 320:
            hold("活动条款需要进一步核对")
        return approve(title, f"满 {minimum} 元减 {saving} 元", scope, terms,
                       CASH_HOSTS[source][1], url, url, ends, "消费优惠")
    if not cn_scope(info.get("region")):
        hold("缺少适用于该项权益的大陆资格证据")
    hold("缺少发行方对实际到手价格或领取条件的佐证")


def positive_price(raw):
    m = re.fullmatch(r"(?:[¥￥$]|CN¥|CNY|RMB|USD)?\s*(\d+(?:\.\d+)?)\s*(?:元|美元|CNY|RMB|USD)?",
                     str(raw or "").strip().replace(",", ""), re.I)
    return bool(m and Decimal(m[1]) > 0)


def evaluate(rows, now, evidence):
    offers, audit = {}, []
    for row in rows:
        try:
            offer = review(row, now, evidence)
            status, reason = "入选", offer["benefit"]
            key = offer["url"]
            if key not in offers:
                offers[key] = offer
            else:
                status, reason = "重复", "相同的官方领取地址"
        except Verdict as result:
            status, reason = result.status, result.reason
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            status, reason = "待核实", "活动字段或有效期格式有误"
        audit.append({"source": row.get("sub_source_type"), "title": row.get("title"),
                      "url": row.get("url"), "status": status, "reason": reason})
    return sorted(offers.values(), key=lambda o: (o["endsAt"] or "9999", o["source"], o["title"])), audit
