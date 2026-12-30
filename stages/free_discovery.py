"""Keep leads, probe diagnostics and public evidence in separate trust domains."""
from __future__ import annotations
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from stages.free_plans import PLANS, Evidence, Plan, ali

INDEX = "https://raw.githubusercontent.com/ripienaar/free-for-dev/master/README.md"
WATCH = json.loads(Path(__file__).with_name("free_leads.json").read_text())
OCR = next(p for p in PLANS if p.id == "ali-ocr")
# Web and API services have different registration/region evidence. Never
# make an arbitrary link from a directory into a network destination.
CATALOGS = {
    INDEX: "free-for-dev",
    "https://free.aliyun.com/": "阿里云免费中心",
    "https://cloud.tencent.com/act/free": "腾讯云免费中心",
}
# The directory may activate an adapter but cannot specify a destination.
# The base paths are reviewed here. No redirects to outside domains.
POLICIES = {
    "netlify.com": "https://www.netlify.com/pricing/",
    "vercel.com": "https://vercel.com/pricing",
    "aws.amazon.com": "https://aws.amazon.com/free/",
    "azure.microsoft.com": "https://azure.microsoft.com/en-us/pricing/free-services/",
    "koyeb.com": "https://www.koyeb.com/pricing",
    "upstash.com": "https://upstash.com/pricing",
    "newrelic.com": "https://newrelic.com/pricing",
    "postman.com": "https://www.postman.com/pricing/",
    "huggingface.co": "https://huggingface.co/pricing",
    "mailjet.com": "https://www.mailjet.com/pricing/",
    "mailtrap.io": "https://mailtrap.io/pricing/",
    "firecrawl.dev": "https://www.firecrawl.dev/pricing",
    "figma.com": "https://www.figma.com/pricing/",
    "airtable.com": "https://www.airtable.com/pricing",
    "grafana.com": "https://grafana.com/pricing/",
    "circleci.com": "https://circleci.com/pricing/",
    "datadoghq.com": "https://www.datadoghq.com/pricing/",
    "beeceptor.com": "https://beeceptor.com/pricing/",
    "onesignal.com": "https://onesignal.com/pricing",
    "buildkite.com": "https://buildkite.com/pricing",
}
CN_PROVIDER_DOMAINS = (
    "aliyun.com", "tencent.com", "qcloud.com", "myqcloud.com", "huaweicloud.com",
    "baidu.com", "amap.com", "qweather.com", "volcengine.com", "gitee.com",
    "deepseek.com", "siliconflow.cn", "bigmodel.cn", "modelscope.cn", "feishu.cn", "xfyun.cn",
    "bitiful.com", "qiniu.com", "cnb.cool", "sqlpub.com", "sendcloud.net", "authing.cn", "edgeone.ai",
)


def is_domestic_provider_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if not host:
        return False
    if host.endswith(".cn"):
        return True
    return any(host == d or host.endswith("." + d) for d in CN_PROVIDER_DOMAINS)


SOURCES = frozenset(CATALOGS) | {row[2] for row in WATCH.values()}


class Tables(HTMLParser):
    """Retain table boundaries. Empty or changed schemas can't borrow adjacent quotas."""
    def __init__(self):
        super().__init__()
        self.tables, self.rows, self.row, self.cell = [], None, None, None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'noscript', 'template', 'nav', 'footer', 'svg'):
            self.skip += 1
        elif not self.skip:
            if tag == 'table':
                self.rows = []
            if tag == 'tr' and self.rows is not None:
                self.row = []
            if tag in ('th','td') and self.row is not None:
                self.cell = []

    def handle_data(self, data):
        if not self.skip and self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript', 'template', 'nav', 'footer', 'svg'):
            self.skip = max(0, self.skip - 1)
        elif not self.skip:
            if tag in ('th','td') and self.cell is not None and self.row is not None:
                self.row.append(re.sub(r'\s+', '', ''.join(self.cell)))
                self.cell = None
            elif tag == 'tr' and self.row is not None and self.rows is not None:
                self.rows.append(self.row)
                self.row = None
            elif tag == 'table' and self.rows is not None:
                self.tables.append(self.rows)
                self.rows = None


def metered_apis(html):
    """One offer per independently metered product family, not one per document type."""
    source = Tables()
    source.feed(html)
    plans, seen = [], set()
    for table in source.tables:
        if not table or table[0] != ['商品名称','API功能','免费额度','具体说明']:
            continue
        for cells in table[1:]:
            if len(cells) != 4:
                continue  # remaining rows of an existing rowspan, or a different schema
            family, example, quota, rule = cells
            if family in ('通用文字识别','OCR统一识别','医疗场景识别','个人证照识别') or family in seen:
                continue
            if not (re.fullmatch('[一-龥]{2,8}识别',family) and re.fullmatch('[一-龥]{2,14}',example)
                    and re.fullmatch('[1-9][0-9]{0,5}次/月',quota)
                    and rule == '以单个API为统计维度，当月生效，过期作废。'):
                continue
            if re.search('仅限|停用|企业专享|试用|测试|领券|限时',family+example):
                continue
            seen.add(family)
            ident = 'ali-ocr-'+sha256(family.encode()).hexdigest()[:10]
            plans.append(Plan(ident, "api", "阿里云"+family, example.removesuffix("识别"),
                quota[:-3], "次 / 月", "按月", "按单个接口计算", "实名开通对应服务",
                "可能扣费", "pay", OCR.region,
                ("在阿里云中国站完成个人实名，选择"+family+"。", "核对"+example+"的免费额度，再使用杭州接入点。"),
                "额度只指"+example+"接口，使用已获授权的资料。超出部分按量计费或抵扣资源包，未用额度不结转。",
                Evidence(OCR.terms.url, (family+example+quota+rule, "按量后付费")), OCR.access, ali))
    return plans


def directory(text):
    """Only keep public names/domain labels. No URL in this feed is ever fetched."""
    category = None
    for lineno,line in enumerate(text.splitlines(),1):
        if line.startswith('## '):
            heading = line[3:].strip().lower()
            category = None
            if heading.startswith(('apis, data','apis and data','data visualization on maps')):
                category = 'api'
            elif heading.startswith(('web hosting','paas','iaas','serverless','major cloud providers')):
                category = 'host'
            elif heading.startswith(('baas','ci and cd','design and ui','monitoring','analytics,','email','project management','managed data')):
                category = 'saas'
        if not category:
            continue
        match = re.match(r'^\s*[-*]\s+\[([^\]]{2,65})\]\(https://([a-zA-Z0-9.-]{3,100})(?:[/?#][^\s)]*)?\)',line)
        if match:
            name, domain = match.groups()
            domain = domain.lower().removeprefix('www.')
            if re.fullmatch(r'[\w .+&/-]{2,65}', name) and re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,20}',domain):
                yield category, name.strip(), domain, sha256(line.strip().encode()).hexdigest(), line[match.end():].strip(" -–—")[:600], lineno, heading


def official_index(text):
    # A product tile on a free-trial portal is a lead only.
    for label in dict.fromkeys(text.splitlines()):
        label = label.strip()
        if not re.fullmatch(r'[\w .+\-（）()]{2,34}',label) or not re.search(r'云服务器|云函数|应用托管|数据库|语音|文字识别|云监控|日志服务|大模型|API|翻译|对象存储|邮件推送|云开发',label):
            continue
        if re.search('免费|开通|立即|试用|体验|购买|价格|教程|文档|更多|即可|常见问题',label):
            continue
        group = 'host' if re.search('云服务器|云函数|应用托管',label) else 'api' if re.search('API|识别|模型|翻译|语音',label) else 'saas'
        yield group, label, '', sha256(label.encode()).hexdigest(), label, None, ""


def scan(now, getter, cache):
    """Track discovery separately from verified offers. Only project public candidate fields."""
    prev = json.loads(cache.read_text()) if cache.exists() else {}
    probes, leads, sources = [], {}, []
    with ThreadPoolExecutor(max_workers=5) as pool:
        urls = sorted(SOURCES)
        fetched = dict(zip(urls, pool.map(getter, urls)))
    for url, origin in CATALOGS.items():
        text, error = fetched[url]
        found = list(directory(text) if url == INDEX else official_index(text))
        sources.append(dict(origin=origin, count=len(found), error=error or (None if found else '未识别目录')))
        for group, name, domain, fingerprint, description, line, section in found[:1600]:
            ident = sha256((origin+'|'+group+'|'+domain+'|'+name.lower()).encode()).hexdigest()[:24]
            prior = prev.get(ident,{})
            hints = prior["hints"] if prior.get("hash")==fingerprint and "hints" in prior else extract(description)
            leads.setdefault(ident,dict(group=group,name=name,domain=domain,origin=origin,hash=fingerprint,hints=hints,description=description,line=line,section=section))
    # Resolve only exact domain matches to pinned documentation. One request
    # per provider even when the directory lists several products or tiers.
    matched = {r['domain']: r['group'] for r in leads.values() if r['domain'] in POLICIES}
    auto = {'policy-'+domain:(group,domain,POLICIES[domain]) for domain,group in matched.items()}
    with ThreadPoolExecutor(max_workers=5) as pool:
        urls = sorted({POLICIES[k] for k in matched})
        fetched.update(zip(urls,pool.map(getter,urls)))
    for key, (group,name,url) in {**WATCH,**auto}.items():
        text, error = fetched[url]
        domestic = is_domestic_provider_url(url)
        state = '待核：缺大陆开户和适用条款' if domestic else '待核：缺全球免费开户与无排除条款确认'
        if error and '403' in error:
            state = '待换源：触发反爬拦截，需改绑同厂商公开定价或开发者文档页'
        elif error or len(text.strip()) < 100:
            state = '待核：未读到完整正文'
        elif re.search(
            r'不再支持新用户|已停止新用户|停止发放新的免费资源包|不支持中国大陆用户|'
            r'not\s+(?:available|supported)\s+in\s+(?:mainland\s+)?china|exclud(?:es?|ing)\s+(?:mainland\s+)?china|'
            r'(?:us|eu|uk)\s+residents?\s+only',
            text,
            re.I,
        ):
            state = '排除：服务或免费档已受限'
        elif not re.search(r'免费|free tier|free plan|forever free|no cost|free quota|free usage|per day|emails/day',text,re.I):
            state = '待核：未确认持续免费额度'
        probes.append(dict(id=key,group=group,name=name,url=url,reason=state,error=error,hints=extract(text),
                           sha256=sha256(text.encode()).hexdigest() if text else None))
    for key,r in leads.items():
        before = prev.get(key, {})
        r['change'] = 'new' if not before else 'same' if before.get('hash')==r['hash'] else 'changed'
        r['lastSeen'] = now.isoformat()
        r['firstSeen'] = before.get('firstSeen') or r['lastSeen']
    # Retain missing keys briefly for dedup after temporary directory failures.
    keep = {k:v for k,v in prev.items() if datetime.fromisoformat(v['lastSeen']) > now-timedelta(days=14)}
    if leads:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({**keep,**leads},ensure_ascii=False))
    return dict(sources=sources, probes=probes, candidates=list(leads.values()),
                change=dict(Counter(d['change'] for d in leads.values())),
                groups=dict(Counter(d['group'] for d in leads.values())))


SIGNALS = {
    "recurring": r"每天|每月|每年|每小时|每周|每日|按月|永久免费|always free|forever free|(?:/|per |\ba )\s*(?:day|month|hour|year)|monthly|daily",
    "quota": r"\d[\d, .]{0,14}(?:万|亿|[kmgt])?\s*(?:字符|次|人|页|封|分钟|份|个|条|积分|[kmgt]?b\b|users?|requests?|calls?|emails?|minutes?|credits?|projects?|builds?|hours?)",
    "account": r"实名|个人认证|个人开发者|无需注册|sign[ -]?up(?:\s+for)?\s+free|create\s+(?:your\s+|a\s+)?free\s+account|no\s+credit\s+card(?:\s+needed|\s+required)?|personal\s+account|user\s+account\s+creation|register\s+for",
    "mainland": r"中国大陆|中国内地|中国境内|大陆地区|内地用户|cn-hangzhou|ap-guangzhou|mainland china|china mainland",
    "payment": r"绑卡|信用卡|按量付费|超出|自动续费|(?<!no )credit card(?! needed| required)|overage|billing account|pay.as.you.go",
    "trial": r"限时试用|新用户专享|到期失效|free trial|trial period|first \d+ (?:days|months)",
    "restriction": r"仅限境外|仅限企业|不支持中国大陆|不再支持新用户|停止发放新的免费资源包|(?:us|eu|uk) residents? only|us[.-]?only\b|not (?:available|supported) in (?:mainland )?china|exclud(?:es?|ing) (?:mainland )?china",
    "deliverability": r"垃圾邮件|垃圾箱|spam folder|shared ip|sent with brevo|branding|watermark",
}


def extract(text):
    """Short verbatim hints for the private worklist only, never publication proofs."""
    result = {}
    text = " ".join(text.split())
    for name, pattern in SIGNALS.items():
        hit = re.search(pattern, text, re.I)
        if hit:
            result[name] = text[max(0,hit.start()-24):hit.end()+34]
    return result


def research(now, discovery, cache, follow):
    try:
        history = json.loads(cache.read_text())
    except (ValueError, OSError):
        history = {}
    work, saved = [], {}
    for r in discovery['probes']:
        before = history.get(r['id'])
        # Re-check secondary pages when the listing or its terms change.
        domain = r["id"].removeprefix("policy-")
        changed = any(d["domain"]==domain and d["change"]!="same" for d in discovery["candidates"])
        if (before and not changed and before["sha256"] and before["sha256"] == r["sha256"] and
                datetime.fromisoformat(before["at"]) > now-timedelta(days=1) and not before["retry"]):
            r.update(research="reused", pages=before["pages"])
            saved[r["id"]] = before
        else:
            work.append(r)
    with ThreadPoolExecutor(max_workers=5) as pool:
        for r, pages in zip(work, pool.map(lambda item: follow(item['url']), work)):
            r.update(research="checked", pages=pages)
            saved[r["id"]] = dict(sha256=r["sha256"],at=now.isoformat(),pages=pages,
                                  retry=bool(r["error"] or any(p["error"] for p in pages)))
    for r in discovery["probes"]:
        hints = set(r["hints"])
        for page in r["pages"]:
            hints.update(page["hints"])
        required_signals = {"mainland", "account", "quota", "recurring"} if is_domestic_provider_url(r["url"]) else {"account", "quota", "recurring"}
        r["missing"] = sorted(required_signals - hints)
        if "restriction" in hints and not r["error"]:
            r["reason"] = "待核：官方资料包含限制，需确认适用范围"
        elif not r["error"] and r["hints"]:
            caveat = "（含投递或品牌尾标短板，通过后须作为使用限制披露）" if "deliverability" in hints else ""
            r["reason"] = "待核：" + ("缺少 " + "、".join(r["missing"]) if r["missing"] else "已满足基础信号，需固定三份同源官方条款" + caveat)
    for lead in discovery["candidates"]:
        lead["researchIds"] = []
        for item in discovery["probes"]:
            host = urlsplit(item["url"]).hostname
            if (lead["domain"] and lead["domain"] != "github.com" and
                    (host == lead["domain"] or host.endswith("."+lead["domain"]))):
                lead["researchIds"].append(item["id"])
        lead["next"] = ("review" if lead["researchIds"] else "restricted" if "restriction" in lead["hints"]
                        else "checkTrial" if "trial" in lead["hints"] else "needOfficialSource")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(saved,ensure_ascii=False))
    discovery["stats"] = dict(deep=len(work), reused=len(saved)-len(work),
                              pages=sum(len(r["pages"]) for r in discovery["probes"]),
                              reasons=dict(Counter(r["next"] for r in discovery["candidates"])))
