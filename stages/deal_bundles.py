"""Issuer-reported coupons are conditional benefits, never guaranteed cash savings."""
from datetime import datetime, timedelta
import re
from unicodedata import normalize

from stages.deal_proposals import guided
from stages.deal_review import CN, OVERSEAS, UNAVAILABLE, approve

NATIONAL = "https://creditcard.cib.com.cn/promotion/national/"
MEITUAN = NATIONAL + "20261116.html"
LABEL = "兴业银行信用卡银行渠道首绑美团支付享88元券包活动细则"
REQUIRED = ("卡片状态正常的兴业银行信用卡", "Visa外币单品牌卡除外", "主、附卡持卡用户",
            "兴业生活App、兴业银行App", "首次绑定任意一张兴业银行信用卡到美团支付",
            "直接获得88元美团优惠券礼包", "直接发放至银行预留手机号注册的美团账户中",
            "每日名额不设上限", "含6张5元外卖满减神券,7天有效期", "58元吃喝玩乐券包",
            "每张券7天有效期", "解除绑定后再重新绑定美团支付的用户不能参与本活动",
            "每单仅可用一张美团优惠券", "不与会员红包、其他活动通用红包同享")


def clean(text):
    return re.sub(r"\s+", "", normalize("NFKC",text))


def is_bundle(row):
    return row.get("sub_source_type") == "deals_cib" and row.get("url") == MEITUAN


def bundle(row, pages, now):
    if not is_bundle(row):
        return
    # Require the specific dated entry on the national index, not the navigation
    # label on an individual offer. Do not infer a guarantee from a face value.
    index = clean(pages.get(NATIONAL, ""))
    text = clean(pages.get(MEITUAN, ""))
    if ("全国优惠活动" not in index or "2026-11-15"+LABEL not in index or LABEL not in text or
        "2026年11月15至2026年12月31日" not in text or any(key not in text for key in REQUIRED) or
        OVERSEAS.search(text) or UNAVAILABLE.search(text) or
        re.search("已暂停|活动取消|名额已满|仅限受邀|仅限指定|仅限部分|已终止|提前结束|不再发放|额外支付",text)):
        return
    end = datetime(2027,1,1,tzinfo=CN)
    if not datetime(2026,11,15,tzinfo=CN) <= now < end:
        return
    offer = approve("兴业信用卡首绑美团支付", "88 元满减券包，含 6 张 5 元外卖满减券及 58 元其他品类券",
                    "兴业信用卡主附卡持卡人，首次绑定",
                    "每单限一张，券有效期 7 天。须通过银行指定渠道首次绑定，卡片状态正常，Visa 外币单品牌卡除外。"
                    "美团账号须用银行预留手机号注册，解绑重绑无效。各券有独立门槛，不能和会员红包或其他活动通用红包叠加。",
                    "兴业银行", MEITUAN, NATIONAL, (end-timedelta(seconds=1)).isoformat(), "消费优惠")
    return guided(offer,"适合已经持有符合条件的卡、准备在美团下单且从未绑定该行卡的人。",
                  ["先核对银行预留手机号与美团账号，再从兴业生活或兴业银行 App 的指定入口首次绑定美团支付。",
                   "自动到账后，在美团「我的」里的红包卡券核对每张券的品类和金额门槛。"],
                  "88 元为多张券的面额合计，实际优惠取决于订单和用券门槛。不要为领券新办卡或额外消费。",
                  "下单前和已有会员红包比较实付金额。", 24)
