"""Collect first-party evidence without account credentials or model-generated facts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
import gzip
from io import BytesIO
import json
import zlib
from pathlib import Path
import re
from time import sleep
from unicodedata import normalize
from urllib.error import HTTPError
from urllib.parse import urlsplit, urljoin
from urllib.request import build_opener, HTTPRedirectHandler, Request

from stages.free_plans import PLANS
from stages.free_candidates import free_candidates
from stages.free_discovery import INDEX, OCR, POLICIES, SOURCES, WATCH, extract, metered_apis, scan, research
from functools import lru_cache

CN = timezone(timedelta(hours=8))
TTL = timedelta(hours=30)
SITES = {urlsplit(doc.url).netloc for p in PLANS for doc in (p.terms,p.identity,p.access)}
SITES.update(urlsplit(url).netloc for url in SOURCES | set(POLICIES.values()))
NEGATIVE = re.compile(
    r"(?:暂不支持|不支持|不面向|暂停|停止|已关闭)(?:向)?(?:中国)?(?:内地|大陆|个人用户|个人开发者)(?:地区|用户|开通|使用|注册|服务)|"
    r"(?:中国大陆|中国内地|个人用户|个人开发者)(?:地区|用户)?(?:暂不支持|无法|不可)(?:注册|申请|开通|使用)|"
    r"(?:中国大陆|中国内地)(?:地区|用户)?(?:不在服务范围|不可用|暂不开放|暂不提供|不受支持)|"
    r"(?:不再|暂停|停止)向(?:中国)?(?:内地|大陆)(?:地区|用户)?提供|仅支持企业实名|仅面向企业|"
    r"不再支持新用户|停止发放新的免费资源包|新用户无法开通|仅限(?:海外|境外|企业用户|企业账号)|(?:取消|停止提供|下线|不再提供)(?:每月|原有)?免费(?:额度|版|套餐)|"
    r"免费(?:版|额度|套餐)(?:已|即将)?(?:下线|取消|停止)|仅限新用户|仅限试用|强制自动续费|仅支持境外信用卡|"
    r"not\s*(?:available|supported|offered)\s*in\s*(?:mainland\s*)?china|"
    r"exclud(?:es?|ing)\s*(?:mainland\s*)?china|outside\s*(?:of\s*)?(?:mainland\s*)?china|"
    r"(?:us|eu|uk|eea)\s*residents?\s*only|us[.-]?only|"
    r"work\s*email\s*(?:only|required)|business\s*email\s*required|enterprise\s*customers?\s*only|"
    r"free\s*trial\s*only|auto-?renews?\s*automatically",
    re.I,
)


def compact(text):
    return re.sub(r"\s+", "", normalize("NFKC", text)).replace(",", "，")


class Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.words = []

    def handle_starttag(self, name, attrs):
        if name in ("script", "style", "template", "noscript", "svg", "nav", "footer"):
            self.skip += 1

    def handle_endtag(self, name):
        if name in ("script", "style", "template", "noscript", "svg", "nav", "footer"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.words.append(data)


def checked_url(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc not in SITES or parts.query or parts.fragment
            or not re.fullmatch(r"/[a-zA-Z0-9_./~-]*", parts.path or "/")
            or set(parts.path.split("/")) & {".",".."}):
        raise ValueError("非指定官方文档地址")
    return parts


class SameSite(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if checked_url(req.full_url).netloc != checked_url(newurl).netloc:
            raise ValueError("跨站跳转")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def decode(raw, encoding="", charset=None):
    if encoding == "gzip" or raw.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=BytesIO(raw)) as gz:
            raw = gz.read(4_000_001)
    elif encoding == "deflate":
        raw = zlib.decompressobj().decompress(raw, 4_000_001)
    elif encoding not in ("", "identity"):
        raise ValueError("不支持的压缩格式")
    if len(raw) > 4_000_000:
        raise ValueError("文档超限")
    return raw.decode("gb18030" if (charset or "").lower() in ("gbk", "gb2312", "gb18030") else "utf-8-sig")


@lru_cache(maxsize=120)
def download(url):
    checked_url(url)
    request = Request(url, headers={"User-Agent": "AmazingIndex/1.0 (+https://www.amazingindex.com/deals)",
                                    "Accept-Encoding": "gzip, deflate", "Accept-Language": "zh-CN,zh;q=0.9"})
    with build_opener(SameSite()).open(request, timeout=15) as page:
        ctype = page.headers.get_content_type()
        allowed = (
            ("text/plain",)
            if url == INDEX
            else ("text/html", "text/markdown", "text/plain")
            if url.endswith(".md")
            else ("text/html",)
        )
        if page.status != 200 or ctype not in allowed:
            raise ValueError("非正常文档")
        raw = page.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ValueError("文档超限")
        return decode(raw, page.headers.get("Content-Encoding", "").lower(),page.headers.get_content_charset())


def visible(html):
    parser = Article()
    parser.feed(html)
    parser.close()
    text = "\n".join(p for p in parser.words if p.strip())
    if not text or "访问过于频繁" in text or "请完成安全验证" in text:
        raise ValueError("文档不可读")
    return text


def fetch(url):
    raw = download(url)
    if url.endswith(".md"):
        text = raw.strip()
        if not text or "访问过于频繁" in text or "请完成安全验证" in text:
            raise ValueError("文档不可读")
        return compact(text)
    return compact(visible(raw))


def probe(url):
    if url not in SOURCES and url not in POLICIES.values():
        raise ValueError("未知来源")
    return read(url, lambda u: download(u) if u == INDEX else visible(download(u)))


def read(url, getter):
    for attempt in range(2):
        try:
            return getter(url), None
        except HTTPError as exc:
            if exc.code in (404, 410):
                return "", "已撤下"
            if exc.code == 403:
                return "", "HTTP 403 (反爬或访问受限)"
            error = "HTTP " + str(exc.code)
        except Exception as exc:
            error = type(exc).__name__ + (f" at {exc.start}" if isinstance(exc, UnicodeDecodeError) else "")
        if not attempt and getter is fetch:
            sleep(1)
    return "", error


class PolicyLinks(Article):
    def __init__(self, root):
        super().__init__()
        self.root = root
        self.links = []

    def handle_starttag(self, name, attrs):
        super().handle_starttag(name, attrs)
        if name != "a" or self.skip:
            return
        href = dict(attrs).get("href")
        if not href or len(href) > 240 or href.startswith("#"):
            return
        try:
            link = urljoin(self.root, href)
            part = checked_url(link)
        except (ValueError, TypeError):
            return
        if (part.netloc == checked_url(self.root).netloc and link != self.root and link not in self.links
                and re.search(r"/(?:pricing|terms|billing|limits|free-tier|free-plan|supported-countries|eligibility|rate-limits|regions)(?:[./-]|$)",part.path,re.I)
                and not re.search("login|signup|subscribe|account/|checkout|delete|activate|upgrade|purchase",part.path,re.I)):
            self.links.append(link)


def follow(root):
    """Only policy pages on the same preapproved host, never directory destinations."""
    if root not in {row[2] for row in WATCH.values()} and root not in POLICIES.values():
        return []
    html, error = read(root, download)
    if error:
        return []
    parser = PolicyLinks(root)
    parser.feed(html)
    pages = []
    for url in parser.links[:2]:
        body, error = read(url, lambda u: visible(download(u)))
        pages.append(dict(url=url, error=error, hints=extract(body),
                          sha256=sha256(body.encode()).hexdigest() if body else None))
    return pages


def record(plan, now):
    needs_realname = (
        ("实名" in plan.need or "个人认证" in plan.need)
        and "免实名" not in plan.need
        and "免强制实名" not in plan.need
    )
    return dict(id=plan.id, group=plan.group, name=plan.name, use=plan.use, amount=plan.amount,
                unit=plan.unit, cycle=plan.cycle, limit=plan.limit, need=plan.need,
                main=plan.main, risk=plan.risk, region=plan.region, steps=list(plan.steps),
                warning=plan.warning, url=plan.terms.url, evidence=plan.access.url,
                identity=plan.identity.url, access=("filing" if "备案" in plan.need else
                    "identity" if needs_realname else "account"), scope="CN-mainland", verification="official-terms",
                reviewedAt=now.isoformat(), validUntil=(now+TTL).isoformat())


def collect(now, getter=fetch, plans=PLANS):
    urls = list(dict.fromkeys(doc.url for p in plans for doc in (p.terms, p.access, p.identity)))
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = dict(zip(urls, pool.map(lambda u: read(u, getter), urls)))
    results, decisions = [], []
    for p in plans:
        errors, conflicts, proofs = [], [], []
        for label, doc in (("免费条款", p.terms), ("大陆服务", p.access), ("个人开户", p.identity)):
            body, error = pages[doc.url]
            if error:
                (conflicts if error == "已撤下" else errors).append(label + ":" + error)
                continue
            missing = [part for part in doc.anchors if compact(part) not in body]
            negative = NEGATIVE.search(body)
            if missing or negative:
                conflicts.append(label + ":" + (negative[0] if negative else "缺少 " + "、".join(missing)))
                continue
            proofs.append(dict(kind=label, url=doc.url, sha256=sha256(body.encode()).hexdigest(),
                               matched=list(doc.anchors)))
        status = "rejected" if conflicts else "unavailable" if errors else "verified"
        if status == "verified":
            results.append(record(p, now))
        decisions.append(dict(id=p.id, group=p.group, status=status, reasons=conflicts+errors, proofs=proofs))
    return {"version": 1, "checkedAt": now.isoformat(), "offers": results}, decisions


def merge(current, decisions, previous, now, plans=PLANS):
    """Retain unchanged, unexpired rows only on transport failure. Never extend a lease."""
    if current["version"] != 1 or previous["version"] != 1:
        raise ValueError("清单版本不匹配")
    stamp = datetime.fromisoformat(current["checkedAt"])
    if not timedelta() <= now-stamp <= timedelta(hours=1):
        raise ValueError("本轮核验已过期")
    if previous.get("checkedAt") and datetime.fromisoformat(previous["checkedAt"]) > stamp:
        raise ValueError("已有更新的核验")
    states = {d["id"]: d["status"] for d in decisions}
    if len(decisions) != len(plans) or len(states) != len(plans) or set(states) != {p.id for p in plans}:
        raise ValueError("核验范围不完整")
    fresh = [record(p, stamp) for p in plans if states[p.id] == "verified"]
    for decision in decisions:
        if decision["status"] not in {"verified", "rejected", "unavailable"}:
            raise ValueError("未知决策")
        if decision["status"] == "verified":
            p = next(plan for plan in plans if plan.id == decision["id"])
            expected = [(doc.url, list(doc.anchors)) for doc in (p.terms, p.access, p.identity)]
            if [(d["url"], d["matched"]) for d in decision["proofs"]] != expected:
                raise ValueError("核验依据不完整")
    if fresh != current["offers"]:
        raise ValueError("公开字段不一致")
    old = {o["id"]: o for o in previous["offers"]}
    for p in plans:
        if states[p.id] != "unavailable" or p.id not in old:
            continue
        row = old[p.id]
        checked = datetime.fromisoformat(row["reviewedAt"])
        expected = record(p, checked)
        if "access" not in row:
            expected.pop("access")  # pre-migration snapshot
        if checked <= stamp and checked+TTL > now and row == expected:
            fresh.append(row)
    return {**current, "offers": fresh}


def dump(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False)+"\n", encoding="utf8")


def verify_manifest(result, providers):
    names = {h:k for k,hosts in providers.items() for h in hosts}
    for offer in result["offers"]:
        keys = {names.get(checked_url(offer[k]).netloc) for k in ("url","evidence","identity")}
        if len(keys) != 1 or None in keys or any(not re.fullmatch(
                r"https://[a-z0-9.-]+/[a-zA-Z0-9_./~-]+",offer[k]) for k in ("url","evidence","identity")):
            raise ValueError("前端服务商与三项核验来源不一致：" + offer["id"])


def main():
    folder = Path("free-review")
    folder.mkdir(exist_ok=True)
    now = datetime.now(CN).replace(microsecond=0)
    discovery = scan(now, probe, Path(".free-index/seen.json"))
    research(now, discovery, Path(".free-index/research.json"), follow)
    print("Lead research",discovery["stats"])
    dump(folder/"discovery.json",discovery)
    print("Directories",discovery["sources"],discovery["change"],discovery["groups"],"watch",len(discovery["probes"]))
    html, error = read(OCR.terms.url, download)
    # A temporary outage may carry a previously checked row to its own expiry.
    # Recreate only the table structure from the last successful first-party
    # check. Cached data cannot serve as current evidence or bypass collect().
    table_cache = Path(".free-index/ocr-table.json")
    latest = metered_apis(html)
    if error and error != "已撤下" and table_cache.is_file():
        latest = metered_apis(json.loads(table_cache.read_text())["table"])
    elif not error:
        from stages.free_discovery import Tables
        from html import escape
        parser = Tables()
        parser.feed(html)
        tables = "".join("<table>" + "".join("<tr>"+"".join("<td>"+escape(v)+"</td>" for v in row)
                  +"</tr>" for row in table)+"</table>" for table in parser.tables)
        dump(table_cache, dict(table=tables[:180000]))
    plans = PLANS + tuple(latest)
    print("Auto-discovered product families:", len(latest), error or "")
    current, decisions = collect(now, plans=plans)
    dump(folder/"decisions.json", decisions)
    for d in decisions:
        print(d["group"], d["id"], d["status"], *d["reasons"])
    previous = Path("free-previous.json")
    snapshot = json.loads(previous.read_text()) if previous.exists() else {"version": 1, "offers": []}
    result = merge(current, decisions, snapshot, datetime.now(CN), plans)
    if Path("providers.json").is_file():
        verify_manifest(result, json.loads(Path("providers.json").read_text()))
    result["candidates"] = free_candidates(discovery, result, now)
    dump(folder/"catalog.json", result)
    print("Fresh:", len(current["offers"]), "public:", len(result["offers"]))
    if not previous.exists() and {o["group"] for o in current["offers"]} != {"api", "host", "saas"}:
        raise SystemExit("首次发布或 PR 验证需要覆盖三个分类")
    if not current["offers"] and all(d["status"] == "unavailable" for d in decisions):
        raise SystemExit("无新核验结果，请检查来源与文档变更")


if __name__ == "__main__":
    main()
