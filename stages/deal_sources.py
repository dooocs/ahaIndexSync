"""Read public evidence. A scraped link or a model answer is never a fetch permission."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from time import monotonic
from urllib.parse import urljoin, urlsplit

import requests

from stages.deal_evidence import VisibleText, AZURE_TERMS, AZURE_REGION, CASH_HOSTS

PACK = "https://education.github.com/pack"
JB_APPLY = "https://sales.jetbrains.com/hc/zh-cn/articles/207154369-学生和教师授权申请方式"
JB_TERMS = "https://sales.jetbrains.com/hc/zh-cn/articles/207241195-您们为学生和教师提供免费的教育授权许可证吗"
JB_PRODUCT = "https://www.jetbrains.com.cn/academy/student-pack/"
APPLE = "https://www.apple.com.cn"
EDU = APPLE + "/cn-edu/store"
AZURE = "https://azure.microsoft.com/zh-cn/free/students/"
DEV = {
    "jetbrains": (JB_APPLY, JB_TERMS, JB_PRODUCT),
    "microsoft": (AZURE, AZURE_TERMS, AZURE_REGION),
    "student-vscode": ("https://code.visualstudio.com/docs/supporting/faq",),
    "github-pages": ("https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages",),
    "stripe": ("https://stripe.com/global",),
    "notion": ("https://www.notion.com/help/notion-for-education",),
    "github-copilot": ("https://docs.github.com/en/copilot/how-tos/manage-your-account/get-free-access-to-copilot-pro",),
    "mongodb": ("https://www.mongodb.com/students",),
    "1password": ("https://1password.com/students",),
    "namecheap": ("https://nc.me/",),
    "github-codespaces": ("https://docs.github.com/en/billing/concepts/product-billing/github-codespaces",),
    "heroku": ("https://www.heroku.com/github-students/",),
    "datadog": ("https://www.datadoghq.com/github-students/",),
}
# These are the only hosts to which candidate-derived requests can go. Do
# not forward auth, parameters, cookies, or redirects to third parties.
ISSUERS = {**{k: v[0] for k, v in CASH_HOSTS.items()},
           "deals_czbank": "www.czbank.com", "deals_mct": "www.mct.gov.cn",
           "deals_unionpayintl": "m.unionpayintl.com", "deals_hilton": "www.hilton.com",
           "deals_ihg": "www.ihg.com", "deals_apple_edu": "www.apple.com.cn",
           "deals_epic_free": "store.epicgames.com"}
LEADS = {"deals_mergeek": "mergeek.com", "deals_smzdm": "www.smzdm.com",
         "deals_isunfox": "isunfox.cn", "deals_manmanbuy": "cu.manmanbuy.com",
         "deals_wool_payments": "bank.vooqqqm.com", "deals_v2ex": "www.v2ex.com",
         "deals_gamerpower": "www.gamerpower.com", "deals_ios_cn": "zw.applecompare.com",
         "deals_appinn": "www.appinn.com"}
# Follow-up sources only. Never publish from a community post or news report alone.
FOLLOW_UP = {
    "千岛湖": ("https://hznews.hangzhou.com.cn/chengshi/content/2026-10/27/content_9356490.htm",
             "https://www.qdhnews.com.cn/news/content/2026-11/26/content_9947549.html"),
    "兴文石海": ("https://www.gswbj.gov.cn/a/2026/12/08/30510.html",),
    "连云港": ("https://www.jiangsu.gov.cn/art/2025/11/25/art_92714_11691764.html",),
}
HOSTS = ({urlsplit(url).netloc for targets in FOLLOW_UP.values() for url in targets} | set(ISSUERS.values()) | set(LEADS.values()) | {"apps.apple.com", "education.github.com", "www.microsoft.com"}
         | {urlsplit(url).netloc for urls in DEV.values() for url in urls})


def allowed(url, host=None):
    try:
        p = urlsplit(url)
        return (url.startswith("https://") and p.netloc in HOSTS and
                (host is None or p.netloc == host) and not p.query and not p.fragment
                and not re.search(r"[\\\s\x00-\x1f]|%0[ad]", url, re.I))
    except (TypeError, ValueError, AttributeError):
        return False


def source_link(row):
    host = {**ISSUERS, **LEADS}.get(row["sub_source_type"])
    url = row.get("url", "")
    return url if host and allowed(url, host) else ""


@lru_cache(maxsize=160)
def read(url):
    """Return normalized text and a bounded list of safe official follow-ups."""
    if not allowed(url):
        return "", ()
    host = urlsplit(url).netloc
    try:
        for _ in range(3):
            with requests.get(url, stream=True, timeout=(4, 8), allow_redirects=False) as result:
                if result.is_redirect:
                    url = urljoin(url, result.headers["Location"])
                    if not allowed(url, host):
                        break
                    continue
                if result.status_code != 200 or "html" not in result.headers.get("Content-Type", "").lower():
                    break
                content = bytearray()
                stop = monotonic() + 15
                for block in result.iter_content(32768):
                    content.extend(block)
                    if len(content) > 3_000_000 or monotonic() > stop:
                        return "", ()
                charset = result.encoding or "utf-8"
                if charset.lower() == "iso-8859-1":
                    charset = "utf-8"
                try:
                    html = content.decode(charset)
                except UnicodeDecodeError:
                    html = content.decode("gb18030", "replace")
                parser = VisibleText()
                parser.feed(html)
                text = " ".join(" ".join(parser.parts).split())
                links = []
                for link in re.findall(r'''href=["'](https://[^"']{1,300})["']''', html):
                    if allowed(link) and urlsplit(link).netloc in {*ISSUERS.values(), "apps.apple.com"}:
                        if link not in links and link != url:
                            links.append(link)
                return text[:160000], tuple(links[:12])
    except (requests.RequestException, LookupError, ValueError, UnicodeError, AssertionError):
        pass
    return "", ()


def fetch(urls):
    urls = sorted(set(filter(None, urls)))
    with ThreadPoolExecutor(max_workers=5) as pool:
        return dict(zip(urls, pool.map(read, urls)))


def shop(kind, edu):
    return APPLE + ("/cn-edu" if edu else "") + "/shop/buy-" + kind


def apple_prices(text):
    # Compare model families at their advertised starting prices, never
    # describe the difference as a guaranteed same-configuration saving.
    pairs = re.findall(r"(MacBook Air|MacBook Neo|Mac mini|Mac Studio|iMac|iPad(?: Air| Pro| mini)?)\s*"
                       r"(?:深入探索\s*)?RMB\s*([\d,]{4,8})\s*起", text)
    unique = {}
    for name, raw in pairs:
        if re.fullmatch(r"\d{4,6}|\d{1,3},\d{3}", raw):
            unique.setdefault(name, set()).add(int(raw.replace(",", "")))
    return {name: min(prices) for name, prices in unique.items() if len(prices) == 1}


def pack_slug(row):
    url = row.get("url", "")
    if row.get("sub_source_type") == "deals_github_education" and url.startswith(PACK + "#"):
        return url.split("#", 1)[1]
    return ""
