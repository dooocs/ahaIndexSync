"""One exclusion policy for raw leads, generated offers and older catalogues."""
from __future__ import annotations

import re
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

DEVICE_REASON = "Mac、iPad 整机优惠一律不收录"
DEVICE = re.compile(
    r"(?<![a-z])(?:mac[ -]?book(?:[ -]?(?:air|pro|neo))?|i?mac(?:[ -]?(?:mini|studio|pro))?|"
    r"ipad(?:[ -]?(?:air|mini|pro))?)(?![a-z])|苹果(?:笔记本|平板|电脑|一体机)", re.I)
# Apple also files standalone displays under /buy-mac/. Match the family
# landing page and device slugs, not every product under the directory.
APPLE_PATH = re.compile(
    r"/shop/buy-(?:mac(?:/(?:macbook(?:-[-a-z0-9]+)?|mac-(?:mini|studio|pro)|imac)(?:/.*)?)?"
    r"|ipad(?:/ipad(?:-[-a-z0-9]+)?(?:/.*)?)?)/?$", re.I)
OTHER = re.compile(
    r"mac\s+cosmetics|魅可|口红|唇膏|粉底|保护壳|保护套|键盘|保护膜|钢化膜|支架|充电器|数据线|扩展坞|"
    r"鼠标|触控板|显示器|显示屏|手写笔|pencil|applecare|配件|适用于|软件|应用|客户端|订阅|限免|"
    r"\b(?:app|case|keyboard|stand|sleeve|for mac|for ipad)\b", re.I)


def mentions_device(value, *, require_purchase=False):
    if not isinstance(value, str):
        return False
    text = normalize("NFKC", value)
    for match in DEVICE.finditer(text):
        before, after = text[max(0, match.start()-12):match.start()], text[match.end():match.end()+24]
        purchase = re.search(r"(?:购买|选购|买|入手|购入|下单)(?:苹果|Apple)?\s*$", before, re.I)
        if require_purchase and not purchase:
            continue
        if not OTHER.search(before+match[0]+after) or re.search(r"整机|购机|赠送|加赠", after) or (purchase and "送" in after):
            return True
    return False


def device_offer(item):
    if item.get("sub_source_type") in ("deals_ios_cn", "deals_epic_free", "deals_github_education"):
        return False
    if item.get("category") in ("限免应用", "开发工具", "限时领取"):
        return False
    for field in ("url", "evidenceUrl"):
        try:
            link = urlsplit(item.get(field) or "")
            if link.hostname in ("www.apple.com.cn", "www.apple.com") and APPLE_PATH.search(unquote(link.path)):
                return True
        except (ValueError, TypeError, AttributeError):
            continue  # Malformed links go through the regular validation path.
    deal = item.get("deal")
    benefit = deal.get("benefit") if isinstance(deal, dict) else item.get("benefit")
    return (mentions_device(item.get("title")) or mentions_device(benefit)
            or mentions_device(item.get("content"), require_purchase=True)
            or mentions_device(item.get("terms"), require_purchase=True))
