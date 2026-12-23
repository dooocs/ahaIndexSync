"""First-party checks shared by all observations in one review."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlsplit

try:
    import requests
except ImportError:  # pragma: no cover - allows offline unit/eval runs
    requests = None  # type: ignore[assignment]

AZURE_TERMS = "https://azure.microsoft.com/en-us/pricing/offers/ms-azr-0170p/"
AZURE_REGION = "https://learn.microsoft.com/en-us/answers/questions/2113393/i-cant-register-for-a-student-account-is-it-still"
APPLE_LOOKUP = "https://itunes.apple.com/lookup"

CASH_HOSTS = {
    "deals_meituan": ("source.meituan.com", "美团闪购"),
    "deals_abchina": ("www.abchina.com", "中国农业银行"),
    "deals_cib": ("creditcard.cib.com.cn", "兴业银行"),
    "deals_ccb_beijing": ("finance3.ccb.com", "中国建设银行"),
    "deals_psbc": ("www.psbc.com", "中国邮政储蓄银行"),
    "deals_unionpay_cn": ("www.cup.com.cn", "中国银联"),
    "deals_shanghai": ("www.shanghai.gov.cn", "上海市人民政府"),
    "deals_beijing": ("www.beijing.gov.cn", "北京市人民政府"),
    "deals_nanjing": ("www.nanjing.gov.cn", "南京市人民政府"),
}


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = False

    def handle_data(self, value):
        if not self.skip and value.strip():
            self.parts.append(value.strip())


def page_text(url):
    response = requests.get(url, timeout=(5, 12), allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        return ""
    parser = VisibleText()
    if response.encoding is None or response.encoding.lower() == "iso-8859-1":
        response.encoding = response.apparent_encoding
    parser.feed(response.text)
    return " ".join(" ".join(parser.parts).split())


def azure_terms_match(terms, region):
    normalized = terms.lower().replace("‑", "-")
    required = ("$100", "12 months", "18 or older", "full-time", "email address", "140 countries", "two-year or four-year", "credit card is not required")
    return all(word in normalized for word in required) and "china is included in the 140 countries" in region.lower()


def app_id(url):
    link = urlsplit(url or "")
    if link.scheme != "https" or link.netloc != "zw.applecompare.com":
        return None
    match = re.fullmatch(r"/free/app/(?:id)?(\d{6,12})/?", link.path)
    return match[1] if match else None


def issuer_terms(body):
    """Only explicitly labelled eligibility, geography and dates may qualify an issuer offer."""
    result = {}
    for key, label in (("region", "活动地区|适用地区|覆盖范围"),
                       ("conditions", "领取条件|适用人群|活动对象|参与条件")):
        match = re.search(rf"(?:{label})[：:]\s*([^；;。|\n]{{1,180}}?)(?=\s+(?:活动|领取|适用|使用|参与|覆盖|主办)|[；;。|\n]|$)", body)
        if match:
            result[key] = match[1].strip()
    dates = re.search(r"(?:活动时间|领取时间)[：:]\s*(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})日?\s*(?:至|到|~|—|–)\s*(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})日?", body)
    if dates:
        y, m, d, y2, m2, d2 = map(int, dates.groups())
        result.update(starts_on=date(y,m,d).isoformat(), ends_on=date(y2,m2,d2).isoformat())
    return result


def meituan_terms(body):
    # The activity page labels the actual claim steps and its stated coverage.
    entry = re.search(r"参与入口\s*[:：]?\s*(.{4,350}?)\s+覆盖范围", body)
    area = re.search(r"覆盖范围\s*[:：]?\s*(.{1,40}?)\s+(?:覆盖城市|热门亮点)", body)
    rules = re.search(r"活动规则\s+(.{1,1100}?)\s+权益说明", body)
    if not (entry and area and rules):
        return {}
    parts = [s.strip() for s in re.split(r"(?:^|\s)\d{1,2}\s+(?=\D)", rules[1]) if s.strip()]
    conditions = "。".join(dict.fromkeys([entry[1].strip(), *parts]))
    return {"region": area[1].strip(), "conditions": conditions}


def issuer_detail(url):
    try:
        body = page_text(url)
        # Retain the activity's own section. Site-wide navigation can mention
        # unrelated cities and cards, and is never proof of eligibility.
        if urlsplit(url).hostname == CASH_HOSTS["deals_meituan"][0]:
            start, end = body.find("参与入口"), body.find("操作步骤")
            if 0 <= start < end:
                return url, body[start:end + 850]
            return url, ""
        marks = list(re.finditer(r"(?:活动时间|领取时间|活动地区|适用地区|活动对象|适用人群)[：:]", body))
        if marks:
            return url, body[max(0, marks[0].start() - 100):marks[-1].end() + 1500]
    except (requests.RequestException, UnicodeError):
        pass
    return url, ""


def collect_evidence(rows):
    evidence = {"azure": False, "apps": {}}
    if any(r.get("sub_source_type") == "deals_azure_student" for r in rows):
        try:
            evidence["azure"] = azure_terms_match(page_text(AZURE_TERMS), page_text(AZURE_REGION))
        except requests.RequestException as exc:
            print(f"Azure terms unavailable ({type(exc).__name__})")
    ids = sorted({aid for row in rows if row.get("sub_source_type") == "deals_ios_cn"
                  and (aid := app_id(row.get("url", "")))})
    for start in range(0, len(ids), 40):
        group = ids[start:start + 40]
        try:
            res = requests.get(APPLE_LOOKUP, params={"id": ",".join(group), "country": "cn"}, timeout=(4, 12))
            res.raise_for_status()
            for app in res.json()["results"]:
                if str(app.get("trackId")) in group:
                    evidence["apps"][str(app["trackId"])] = app
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            print(f"App Store CN lookup unavailable ({type(exc).__name__})")
    issuer_urls = sorted({r["url"] for r in rows if r.get("sub_source_type") in CASH_HOSTS
                          and urlsplit(r.get("url", "")).scheme == "https"
                          and urlsplit(r["url"]).netloc == CASH_HOSTS[r["sub_source_type"]][0]})
    with ThreadPoolExecutor(max_workers=6) as pool:
        evidence["issuer"] = dict(pool.map(issuer_detail, issuer_urls))
    return evidence
