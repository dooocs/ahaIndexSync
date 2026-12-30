"""Canonical 6x21 Top-Level Demand Taxonomy Router & Multi-Agent Registry.

Aligned strictly 1:1 with dooocs/ahaIndex2 `src/lib/deal-taxonomy.ts`.
Every verification task is routed by `(group, sub_dimension)` to its dedicated
L2 Specialist Agent, so each sub-category enforces its own metering unit and
constraint checklist on a weekly verification cadence.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import re
from typing import Any

WEEKLY_CADENCE = timedelta(days=7)

CATEGORY_DOMAINS: dict[str, tuple[str, str]] = {
    "ai": ("AI 模型", "AI 模型与多模态能力"),
    "data": ("抓取与搜索", "联网搜索与外部数据抓取"),
    "compute": ("托管与服务器", "前端托管、后端计算与服务器"),
    "storage": ("Supabase 与存储", "Supabase、数据库与图床存储"),
    "reach": ("短信·邮件·登录", "手机短信、邮件发送与身份鉴权"),
    "ops": ("监控与构建", "监控告警、流量分析与 CI 构建"),
}

DOMAIN_SUB_DIMENSIONS: dict[str, tuple[str, ...]] = {
    "ai": ("LLM API", "语音识别与合成", "机器翻译", "其他 AI 能力"),
    "data": ("网页抓取", "AI 联网搜索", "垂直基础数据"),
    "compute": ("前端与边缘托管", "Serverless 函数", "常驻容器 PaaS", "独立云服务器 ECS"),
    "storage": ("Supabase / BaaS", "云数据库", "Redis / KV 缓存", "对象存储与图床"),
    "reach": ("手机短信验证码", "邮件发送", "用户登录 Auth"),
    "ops": ("报错与运维告警", "流量与行为分析", "代码与 CI 构建"),
}

# Canonical 21 L2 specialist agent descriptors
L2_AGENT_SPECS: dict[tuple[str, str], str] = {
    ("ai", "LLM API"): "agent.ai.llm_api",
    ("ai", "语音识别与合成"): "agent.ai.speech",
    ("ai", "机器翻译"): "agent.ai.mt",
    ("ai", "其他 AI 能力"): "agent.ai.other",
    ("data", "网页抓取"): "agent.data.scrape",
    ("data", "AI 联网搜索"): "agent.data.search",
    ("data", "垂直基础数据"): "agent.data.vertical",
    ("compute", "前端与边缘托管"): "agent.compute.pages",
    ("compute", "Serverless 函数"): "agent.compute.fn",
    ("compute", "常驻容器 PaaS"): "agent.compute.paas",
    ("compute", "独立云服务器 ECS"): "agent.compute.ecs",
    ("storage", "Supabase / BaaS"): "agent.storage.baas",
    ("storage", "云数据库"): "agent.storage.db",
    ("storage", "Redis / KV 缓存"): "agent.storage.kv",
    ("storage", "对象存储与图床"): "agent.storage.oss",
    ("reach", "手机短信验证码"): "agent.reach.sms",
    ("reach", "邮件发送"): "agent.reach.email",
    ("reach", "用户登录 Auth"): "agent.reach.auth",
    ("ops", "报错与运维告警"): "agent.ops.alert",
    ("ops", "流量与行为分析"): "agent.ops.analytics",
    ("ops", "代码与 CI 构建"): "agent.ops.ci",
}


@dataclass(frozen=True)
class EvidenceProof:
    field: str
    url: str
    quote: str = ""
    api_assertion: str = ""


@dataclass(frozen=True)
class CommonDealEnvelope:
    group: str
    sub_dimension: str
    agent_id: str
    agent_version: str
    market: str
    provider_id: str
    provider_name: str
    checked_at: str
    barrel_level: str  # "L3" | "L2" | "L1" | "L0" | "rejected"
    metering: dict[str, Any]
    constraints: dict[str, Any]
    proofs: tuple[EvidenceProof, ...] = field(default_factory=tuple)


class BaseL2DealAgent(ABC):
    """Base contract implemented by every L2 sub-dimension specialist agent."""

    group: str
    sub_dimension: str
    agent_id: str
    agent_version: str = "1.0.0"

    @abstractmethod
    def evaluate(self, payload: dict[str, Any], docs: dict[str, str], now: datetime) -> CommonDealEnvelope:
        """Deterministically verify metering units, constraints, proofs, and barrel level."""


AGENT_REGISTRY: dict[tuple[str, str], BaseL2DealAgent] = {}


def register_specialist_agent(agent: BaseL2DealAgent) -> BaseL2DealAgent:
    key = (agent.group, agent.sub_dimension)
    if key not in L2_AGENT_SPECS:
        raise ValueError(f"Unknown taxonomy route {key!r}")
    if agent.agent_id != L2_AGENT_SPECS[key]:
        raise ValueError(f"Agent ID mismatch: expected {L2_AGENT_SPECS[key]}, got {agent.agent_id}")
    AGENT_REGISTRY[key] = agent
    return agent


def get_specialist_agent(group: str, sub_dimension: str) -> BaseL2DealAgent | None:
    return AGENT_REGISTRY.get((group, sub_dimension))


def should_trigger_weekly_review(
    *,
    now: datetime,
    last_reviewed_at: datetime | None,
    prior_fingerprint: str | None,
    current_fingerprint: str | None,
    cadence: timedelta = WEEKLY_CADENCE,
) -> tuple[bool, str]:
    """Determine whether a candidate/offer needs specialist agent re-verification."""
    if last_reviewed_at is None:
        return True, "first_review"
    if prior_fingerprint and current_fingerprint and prior_fingerprint != current_fingerprint:
        return True, "evidence_fingerprint_changed"
    if now - last_reviewed_at >= cadence:
        return True, "weekly_cadence_due"
    return False, "fresh_within_weekly_window"


def classify_demand_route(item: dict[str, Any]) -> tuple[str, str]:
    """Route a candidate or offer strictly to one of the 21 L2 sub-dimensions."""
    name = str(item.get("name") or item.get("title") or "")
    domain = str(item.get("domain") or "")
    use = str(item.get("use") or item.get("category") or "")
    summary = str(item.get("summary") or item.get("benefit") or "")
    group_hint = str(item.get("group") or "")
    text = f"{name} {domain} {use} {summary}"
    head = f"{name} {domain} {use}"

    # 4.1 Supabase & all-in-one BaaS
    if re.search(
        r"\bsupabase\b|\bappwrite\b|\bfirebase\b|\bpocketbase\b|\bconvex\b|\bnhost\b|\bmemfire\b|back4app|backendless|leancloud|\bparaio\b|\bparse\b|\bcloudbase\b|云开发",
        text,
        re.I,
    ):
        return ("storage", "Supabase / BaaS")

    # Cloud/ops monitoring & status pages (must precede broad AI keyword matches so status APIs like Prismix don't leak into LLM API)
    if use in ("监控告警", "网站监控", "前端监控", "日志分析", "短信告警", "运维智能体", "可观测监控") or re.search(
        r"\bsentry\b|datadog|new relic|grafana|uptimerobot|cloudwatch|pagerduty|openagent|prismix|\barms\b|可观测",
        head,
        re.I,
    ):
        return ("ops", "报错与运维告警")

    # Financial / market / vertical data APIs (e.g. AlphaAI financial news API)
    if re.search(r"financial news api|per-ticker|stock|forex|exchange rate", text, re.I) or use in (
        "天气数据",
        "天气预报",
        "地图定位",
        "地图服务",
        "汇率数据",
        "IP 查询",
        "图片检索",
        "空气质量",
        "科学数据",
        "图书数据",
        "代码数据",
    ):
        return ("data", "垂直基础数据")

    # 1. AI 模型能力
    if use == "文本翻译" or re.search(r"翻译|\btranslate\b|\bdeepl\b", text, re.I):
        return ("ai", "机器翻译")
    if (
        use in ("语音识别", "短语音转写")
        or re.search(r"\bwhisper\b|\bspeech\b|\bvoice\b|\btts\b|\basr\b|\belevenlabs\b|\bdeepgram\b|\bassemblyai\b", head, re.I)
    ) and not re.search(r"groqcloud|\bgroq\b.*llm", head, re.I):
        return ("ai", "语音识别与合成")
    if re.search(r"azure cognitive services", head, re.I):
        return ("ai", "其他 AI 能力")
    if re.search(r"\bcomposio\b|appaigateway|app ai gateway|\bcopilot\b", head, re.I):
        return ("ops", "代码与 CI 构建")
    if use == "模型推理" or re.search(
        r"modelscope|魔搭|智谱|bigmodel|siliconflow|硅基流动|workers ai|openrouter|openai|anthropic|gemini|ai studio|huggingface|hugging face|\bcohere\b|\bmistral\b|\bgroq\b",
        head,
        re.I,
    ):
        return ("ai", "LLM API")
    if (
        use in ("文字识别", "印刷体识别", "文档解析", "人像动漫化", "图像视频", "模型服务")
        or (use == "文档处理" and group_hint == "api")
        or re.search(r"\bocr\b|embedding|rerank", text, re.I)
    ):
        return ("ai", "其他 AI 能力")

    # 2. 抓取与搜索
    if use == "联网搜索" or re.search(r"tavily|serper|\bexa\b|algolia|cognitive search|typesense|meilisearch|百度搜索|web search|千帆.*搜索", text, re.I):
        return ("data", "AI 联网搜索")
    if use == "网页检索" or re.search(
        r"firecrawl|apify|scraping|scraper|\bcrawl\b|\bzyte\b|scrapinghub|browserless|microlink|browse ai|\bjina\b",
        text,
        re.I,
    ):
        return ("data", "网页抓取")
    if use == "数据接口":
        return ("data", "垂直基础数据")

    # Container registries & domestic CI/CD must route to ops / 代码与 CI 构建 before generic hosting checks
    if use in ("容器镜像", "镜像托管", "研发协作", "持续集成", "代码托管") or re.search(
        r"\bcnb\b|云原生构建|codearts|容器镜像|\bacr\b|\btcr\b|云效",
        head,
        re.I,
    ):
        return ("ops", "代码与 CI 构建")

    # KV storage (must precede EdgeOne Pages check)
    if use == "KV 存储" or re.search(r"edgeone\s*kv|kv\s*存储", head, re.I):
        return ("storage", "Redis / KV 缓存")

    # 3. 托管与服务器
    if (
        use in ("静态托管", "网站托管", "网络服务", "域名服务")
        or re.search(
            r"\bvercel\b|\bnetlify\b|cloudflare pages|esa pages|edgeone pages|4everland|cloudfront|namecheap|\.tech\b|name\.com",
            text,
            re.I,
        )
    ) and not re.search(r"\bkoyeb\b", text, re.I):
        return ("compute", "前端与边缘托管")
    if (
        use == "函数计算"
        or re.search(r"cloudflare workers|\blambda\b|azure functions|cloud functions|functiongraph", text, re.I)
    ) and not re.search(r"tinybird", text, re.I):
        return ("compute", "Serverless 函数")
    if use in ("应用托管", "容器托管") or re.search(
        r"\brender\b|\bkoyeb\b|\bheroku\b|fly\.io|\brailway\b|cloud run|kubernetes|app engine|app service",
        text,
        re.I,
    ):
        return ("compute", "常驻容器 PaaS")
    if (
        use in ("云主机", "云平台")
        or (use == "云服务" and not re.search(r"codespaces", text, re.I))
        or re.search(r"oracle cloud|\bec2\b|\becs\b|\bvps\b|digitalocean|linode|vultr|hetzner|upstash box", text, re.I)
    ):
        return ("compute", "独立云服务器 ECS")

    # 4. 存储与数据库
    if use in ("云存储", "对象存储", "图片处理") or re.search(
        r"cloudflare r2|backblaze|\bs3\b|\bs4\b|azure storage|cloud storage|数据万象|cloudinary|imagekit|uploadcare|bitiful|缤纷云|qiniu|七牛|\bkodo\b|dogecloud|多吉云",
        text,
        re.I,
    ):
        return ("storage", "对象存储与图床")
    if re.search(r"\bupstash\b|\bredis\b|memcached|\bsqs\b|rabbitmq|\bkafka\b|\bpusher\b|\bpubnub\b|getstream|simperium", text, re.I):
        return ("storage", "Redis / KV 缓存")
    if use == "数据库" or re.search(
        r"\bneon\b|planetscale|mongodb|dynamodb|cosmos db|cockroach|turso|\bd1\b|tidb|airtable|tinybird|firestore|\bsqlpub\b|\bmysql\b",
        text,
        re.I,
    ):
        return ("storage", "云数据库")

    # 5. 短信·邮件·登录
    if re.search(r"\bsms\b|短信|twilio|vonage|nexmo|plivo|textbelt|sinch|infobip|telnyx|messagebird", text, re.I):
        return ("reach", "手机短信验证码")
    if use in ("邮件服务", "邮件发送", "消息服务") or re.search(
        r"\bresend\b|\bbrevo\b|sendcloud|mailjet|mailtrap|sendgrid|postmark|mailgun|aws ses|onesignal",
        text,
        re.I,
    ):
        return ("reach", "邮件发送")
    if use == "身份管理" or re.search(
        r"\bclerk\b|\bauth0\b|\bokta\b|active directory|\blogto\b|workos|stytch|kinde|1password|\bvault\b|\bauthing\b|\bidaas\b|\beiam\b",
        text,
        re.I,
    ):
        return ("reach", "用户登录 Auth")

    # 6. 监控与构建
    if use == "数据分析" or re.search(r"posthog|mixpanel|amplitude|plausible|umami|clarity|aptabase", text, re.I):
        return ("ops", "流量与行为分析")
    return ("ops", "代码与 CI 构建")
