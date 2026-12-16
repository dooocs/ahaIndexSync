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
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from stages.free_plans import PLANS

CN = timezone(timedelta(hours=8))
TTL = timedelta(hours=30)
SITES = {"help.aliyun.com", "cloud.tencent.com", "edgeone.cloud.tencent.com"}
NEGATIVE = re.compile(
    r"(?:暂不支持|不支持|不面向|暂停|停止|已关闭)(?:向)?(?:中国)?(?:内地|大陆|个人用户|个人开发者)(?:地区|用户|开通|使用|注册|服务)|"
    r"(?:中国大陆|中国内地|个人用户|个人开发者)(?:地区|用户)?(?:暂不支持|无法|不可)(?:注册|申请|开通|使用)|"
    r"(?:中国大陆|中国内地)(?:地区|用户)?(?:不在服务范围|不可用|暂不开放|暂不提供|不受支持)|"
    r"(?:不再|暂停|停止)向(?:中国)?(?:内地|大陆)(?:地区|用户)?提供|仅支持企业实名|仅面向企业|"
    r"仅限(?:海外|境外|企业用户|企业账号)|(?:取消|停止提供|下线|不再提供)(?:每月|原有)?免费(?:额度|版|套餐)|"
    r"免费(?:版|额度|套餐)(?:已|即将)?(?:下线|取消|停止)|仅限新用户|仅限试用|强制自动续费|仅支持境外信用卡"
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
    if parts.scheme != "https" or parts.netloc not in SITES or parts.query or parts.fragment:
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


def fetch(url):
    checked_url(url)
    request = Request(url, headers={"User-Agent": "AmazingIndex/1.0 (+https://www.amazingindex.com/deals)",
                                    "Accept-Encoding": "gzip, deflate", "Accept-Language": "zh-CN,zh;q=0.9"})
    with build_opener(SameSite()).open(request, timeout=15) as page:
        if page.status != 200 or page.headers.get_content_type() != "text/html":
            raise ValueError("非正常文档")
        raw = page.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ValueError("文档超限")
        parser = Article()
        parser.feed(decode(raw, page.headers.get("Content-Encoding", "").lower(),
                           page.headers.get_content_charset()))
        parser.close()
        text = compact("".join(parser.words))
        if not text or "访问过于频繁" in text or "请完成安全验证" in text:
            raise ValueError("文档不可读")
        return text


def read(url, getter):
    for attempt in range(2):
        try:
            return getter(url), None
        except HTTPError as exc:
            if exc.code in (404, 410):
                return "", "已撤下"
            error = "HTTP " + str(exc.code)
        except Exception as exc:
            error = type(exc).__name__ + (f" at {exc.start}" if isinstance(exc, UnicodeDecodeError) else "")
        if not attempt and getter is fetch:
            sleep(1)
    return "", error


def record(plan, now):
    return dict(id=plan.id, group=plan.group, name=plan.name, use=plan.use, amount=plan.amount,
                unit=plan.unit, cycle=plan.cycle, limit=plan.limit, need=plan.need,
                main=plan.main, risk=plan.risk, region=plan.region, steps=list(plan.steps),
                warning=plan.warning, url=plan.terms.url, evidence=plan.access.url,
                identity=plan.identity.url, scope="CN-mainland", verification="official-terms",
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


def merge(current, decisions, previous, now):
    """Retain unchanged, unexpired rows only on transport failure. Never extend a lease."""
    if current["version"] != 1 or previous["version"] != 1:
        raise ValueError("清单版本不匹配")
    stamp = datetime.fromisoformat(current["checkedAt"])
    if not timedelta() <= now-stamp <= timedelta(hours=1):
        raise ValueError("本轮核验已过期")
    if previous.get("checkedAt") and datetime.fromisoformat(previous["checkedAt"]) > stamp:
        raise ValueError("已有更新的核验")
    states = {d["id"]: d["status"] for d in decisions}
    if len(states) != len(PLANS) or set(states) != {p.id for p in PLANS}:
        raise ValueError("核验范围不完整")
    fresh = [record(p, stamp) for p in PLANS if states[p.id] == "verified"]
    for decision in decisions:
        if decision["status"] not in {"verified", "rejected", "unavailable"}:
            raise ValueError("未知决策")
        if decision["status"] == "verified":
            p = next(plan for plan in PLANS if plan.id == decision["id"])
            expected = [(doc.url, list(doc.anchors)) for doc in (p.terms, p.access, p.identity)]
            if [(d["url"], d["matched"]) for d in decision["proofs"]] != expected:
                raise ValueError("核验依据不完整")
    if fresh != current["offers"]:
        raise ValueError("公开字段不一致")
    old = {o["id"]: o for o in previous["offers"]}
    for p in PLANS:
        if states[p.id] != "unavailable" or p.id not in old:
            continue
        row = old[p.id]
        checked = datetime.fromisoformat(row["reviewedAt"])
        if checked <= stamp and checked+TTL > now and row == record(p, checked):
            fresh.append(row)
    return {**current, "offers": fresh}


def dump(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False)+"\n", encoding="utf8")


def main():
    folder = Path("free-review")
    folder.mkdir(exist_ok=True)
    now = datetime.now(CN).replace(microsecond=0)
    current, decisions = collect(now)
    dump(folder/"decisions.json", decisions)
    for d in decisions:
        print(d["group"], d["id"], d["status"], *d["reasons"])
    previous = Path("free-previous.json")
    snapshot = json.loads(previous.read_text()) if previous.exists() else {"version": 1, "offers": []}
    result = merge(current, decisions, snapshot, datetime.now(CN))
    dump(folder/"catalog.json", result)
    print("Fresh:", len(current["offers"]), "public:", len(result["offers"]))
    if not previous.exists() and {o["group"] for o in current["offers"]} != {"api", "host", "saas"}:
        raise SystemExit("首次发布或 PR 验证需要覆盖三个分类")
    if not current["offers"] and all(d["status"] == "unavailable" for d in decisions):
        raise SystemExit("无新核验结果，请检查来源与文档变更")


if __name__ == "__main__":
    main()
