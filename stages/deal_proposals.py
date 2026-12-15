"""Turn matched, live first-party facts into public guides. No free-form model HTML or links."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal

from stages.deal_review import CN, CASH, CHANCE, approve, instant
from stages.deal_sources import (AZURE, JB_APPLY, JB_TERMS,
                                 source_link, apple_prices, shop, pack_slug)


def guided(offer, why, steps, caution, alternative, hours):
    return {**offer, "research": dict(why=why, steps=steps, caution=caution, alternative=alternative),
            "_hours": hours}


def standard(base):
    source = base["source"]
    if source == "Microsoft Azure":
        return guided({**base, "url": AZURE},
                      "适合用学校项目练习部署服务和数据库，已有免费用量就够时不用急着激活。",
                      ["在官方学生页选择免费开始，登录微软账户。", "使用学校邮箱验证在读资格，激活后在门户查看剩余额度。"],
                      "额度不能转给其他订阅。用完后订阅停用，继续付费使用需主动升级。",
                      "只做静态页面可先用 GitHub Pages 等免费托管，留出额度给后端实验。", 168)
    if source == "App Store 中国区":
        return guided(base, "适合本来就需要这款工具的人，可免去应用本体的购买费用。",
                      ["打开国区商店核对应用名和开发者。", "确认按钮显示获取且没有购买金额，再下载。"],
                      "价格可能随时恢复，订阅或内购另计。", "如果需要的功能仍在付费墙后，保留原有工具即可。", 24)
    if source == "Epic 游戏商城":
        return guided(base, "活动期内可把原本收费的游戏加入国区账户。",
                      ["登录 Epic 国区账户。", "核对游戏版本，确认订单金额为零后领取并检查游戏库。"],
                      "不包含没有标注的扩展包或内购。", "若已在其他平台拥有同一版本，无需重复领取。", 24)
    return guided(base, "原本就准备消费且满足门槛时，按活动规则可抵扣订单金额。",
                  ["打开官方活动页核对适用范围、商户和支付渠道。", "按活动说明操作，付款前核对实际减免。"],
                  "名额和叠加规则以支付页面为准。", "比较其他支付渠道的到手价，不要为凑单额外消费。", 24)


def jetbrains(row, pages):
    if pack_slug(row) != "jetbrains":
        return
    apply, terms = pages.get(JB_APPLY, ""), pages.get(JB_TERMS, "")
    if (all(s in apply for s in ("中国大陆高校", "学信网", "学籍验证报告", "大学电子邮件地址", "续期"))
            and all(s in terms for s in ("IntelliJ IDEA Ultimate", "免费获取", "不能用于商业工作"))):
        offer = approve("JetBrains 学生开发工具包", "在读学生可免费使用 IntelliJ IDEA Ultimate 等开发工具",
                        "中国大陆 · 符合资格的高校在校学生", "需验证在读身份，授权到期后需重新核验资格。",
                        "JetBrains", JB_APPLY, JB_TERMS, None, "开发工具")
        return guided(offer, "适合课程开发或毕业设计需要专业版功能的同学。",
                      ["从申请说明进入新申请表，优先使用学校邮箱。", "若改走官方文件审核，提交有效的学信网学籍验证报告。",
                       "收到确认邮件后绑定 JetBrains 账号，在 IDE 中登录激活。"],
                      "仅限教育用途，不能用来接商业项目或完成公司的工作。",
                      "只需基础编辑和调试时，可先用免费的 VS Code。", 168)


def family(row):
    url = source_link(row)
    if row["sub_source_type"] == "deals_apple_edu":
        for kind in ("ipad", "mac"):
            if url.startswith(shop(kind, True) + "/"):
                return kind
    return ""


def apple(kind, members, pages):
    regular, student = shop(kind, False), shop(kind, True)
    edu = pages.get(student, "")
    if not all(s in edu for s in ("中国大陆", "高校学生", "教职员工", "教育选购")):
        return
    normal, reduced = apple_prices(pages.get(regular, "")), apple_prices(edu)
    matches = [(m, normal[m], reduced[m]) for m in sorted(set(members) & normal.keys() & reduced.keys())
               if 0 < reduced[m] < normal[m] and m.startswith("iPad") == (kind == "ipad")]
    if not matches:
        return
    summary = "；".join(f"{model} 普通价 ¥{a:,} 起，教育价 ¥{b:,} 起" for model, a, b in matches)
    name = "Mac" if kind == "mac" else "iPad"
    offer = approve(f"{name} 教育优惠", summary, "中国大陆 · 符合条件的高校学生、教职员工等",
                    "通过 Apple 教育商店核验资格后购买，适用机型以商店为准。",
                    "Apple 中国", student, regular, None, "教育优惠")
    return guided(offer, f"近期计划购买 {name} 时，可以先用教育商店的报价作比较。",
                  ["进入教育商店，选择需要的机型并确认教育资格。", "对齐芯片、容量、屏幕等配置后比较普通商店与教育商店的结算价。"],
                  "这里只比较同系列的起售价，不同配置的实际差价可能不同。",
                  "也可对比授权渠道同期活动，按相同配置和保修条件比较。", 72)


# Separate one low-friction payment discount from unrelated previous-month
# spend requirements on the same page. Never infer eligibility from a headline.
def psbc(row, text, now):
    url = source_link(row)
    if not (row["sub_source_type"] == "deals_psbc" and "/qgthhd/" in url and
            "肯德基" in row["title"] and "邮储信用卡持卡人" in text and "指定肯德基门店" in text):
        return
    dates = re.search(r"活动时间\s*(\d{4}年\d{1,2}月\d{1,2}日00:00:00)至(\d{4}年\d{1,2}月\d{1,2}日23:59:59)", text)
    first = re.search(r"天天减.{0,12}活动1[：:](.{20,600}?)活动2[：:]", text)
    if not dates or not first or not all(x in first[1] for x in
        ("肯德基APP", "支付宝", "已绑定的邮储信用卡", "每月限享1次", "每月1日")):
        return
    if "月初一次性投放" not in text or "无剩余名额" not in text or CHANCE.search(first[1]):
        return
    amounts = CASH.findall(first[1])
    if len(amounts) != 1:
        return
    threshold, saving = amounts[0]
    if not 0 < Decimal(saving) <= Decimal(threshold):
        return
    start, end = (datetime.strptime(v, "%Y年%m月%d日%H:%M:%S").replace(tzinfo=CN) for v in dates.groups())
    if not start <= now < end:
        return
    offer = approve("肯德基 App 支付优惠", f"指定门店满 {threshold} 元有机会减 {saving} 元，每月限一次",
                    "中国大陆 · 已在支付宝绑定邮储信用卡的持卡人", "限指定门店，每月初一次性投放名额，用完即止。",
                    "中国邮政储蓄银行", url, url, end.isoformat(), "支付优惠")
    return guided(offer, "已有这张卡且准备点餐时，付款前可以查看是否还有优惠。",
                  ["通过肯德基 App 点单，选择支付宝。", "切换到已绑定的邮储信用卡，确认收银台显示减免再付款。"],
                  "无法实时确认剩余名额。页面中的周六代金券另有消费门槛，不能当作同一档优惠。",
                  "未显示优惠时，比较已有套餐或会员券，无需为此办卡或凑单。", 24)


def live(offer, now):
    try:
        reviewed, until = instant(offer["reviewedAt"]), instant(offer["validUntil"])
        return (reviewed <= now < until <= reviewed + timedelta(days=7)
                and (offer["endsAt"] is None or now < instant(offer["endsAt"])))
    except (AttributeError, TypeError, ValueError, KeyError, OverflowError):
        return False


def admission(row, pages, now):
    """Require the operator-attributed announcement AND matching local reporting."""
    from stages.deal_sources import FOLLOW_UP
    if "千岛湖" not in row["title"] or "门票" not in row["title"]:
        return
    notice, corroboration = FOLLOW_UP["千岛湖"]
    data = [pages.get(k, "") for k in (notice, corroboration)]
    if not all(word in data[0] for word in ("杭州发布", "淳安发布", "千旅集团")):
        return
    dates = []
    for page in data:
        match = re.search(r"(\d{4}年\d{1,2}月\d{1,2}日)起?至(\d{4}年\d{1,2}月\d{1,2}日)[，, ]{0,2}"
                          r"千岛湖景区.{0,15}中心湖区、东南湖区.{0,5}大门票(?:实行)?全免.{0,22}7折", page)
        if not match or re.search(r"(?:免票|活动|优惠)(?:提前)?(?:暂停|取消|终止|结束)", page):
            return
        dates.append(match.groups())
    if dates[0] != dates[1]:
        return
    start, last = [datetime.strptime(v, "%Y年%m月%d日").replace(tzinfo=CN) for v in dates[0]]
    end = last + timedelta(days=1)
    if not start <= now < end:
        return
    offer = approve("杭州千岛湖景区免大门票", "中心湖区、东南湖区免大门票，参与活动的游船艇交通费打七折",
                    "前往浙江淳安千岛湖景区这两个湖区的游客",
                    f"游览日期需在{dates[0][0]}至{dates[0][1]}之间。具体班次和适用船型以景区当日安排为准。",
                    "杭州发布 · 千旅集团", notice, corroboration, (end-timedelta(seconds=1)).isoformat(), "出行优惠")
    return guided(offer, "适合本就打算上岛游玩的人，计算预算时仍要计入乘船费用。",
                  ["在活动说明中选择湖区，查看对应线路与班次。", "通过景区售票渠道核对当天船票、项目和套餐费用后再决定是否购买。"],
                  "免票仅覆盖大门票，游船和岛上收费项目另计。", "只想沿湖看风景，可以先比较湖畔步行路线和上岛行程的总成本。", 24)
