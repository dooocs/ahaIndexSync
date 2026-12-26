"""Stage 2 (L1 Fast Triage) and Stage 4 (L2 Deep Commercial Reasoning) LLM stages
for Proposition 01: GitHub Repo SaaS Commercialization Opportunities.

Uses ahaIndexSync's two-tier LLM router (`infra.llm.resolve_tier_endpoint` + `call_llm_raw`)
with automatic L2 -> L1 fallback on transient timeouts/errors.
"""

from __future__ import annotations

import json
import re

from infra.llm import call_llm_raw, resolve_tier_endpoint
from stages.topic_saas_rules import PLAYBOOK_LABELS, compute_playbook_scores

_META_PREFIX_RE = re.compile(
    r"^(?:基于\s*(?:tavily\s*)?搜索结果(?:与现行公开生态)?|搜索结果显示|据搜索结果|检索结果显示|官网探测(?:结果)?(?:显示|仅见)?|探测页面显示)[，,：:\s]*",
    re.IGNORECASE,
)


def clean_commercial_copy(text: object, *, max_chars: int = 0) -> str:
    """Strip LLM search/probe process meta-chatter and enforce concise scannable copy budgets."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return ""
    cleaned = _META_PREFIX_RE.sub("", cleaned).strip()
    if max_chars <= 0 or len(cleaned) <= max_chars:
        return cleaned

    window = cleaned[:max_chars]
    for sep in ("。", "；", ";", "！"):
        cut = window.rfind(sep)
        if cut >= int(max_chars * 0.6):
            return window[:cut].rstrip("，,；;：: ")
    for sep in ("，", ","):
        cut = window.rfind(sep)
        if cut >= int(max_chars * 0.82):
            return window[:cut].rstrip("，,；;：: ")
    return window.rstrip("，,；;：:、 ") + "…"

STAGE2_TRIAGE_SYSTEM_PROMPT = """你是一名资深开源商业化投资分析师。你的任务是对 GitHub 开源仓库做第一轮「SaaS 化形态快筛」。
仅输出合法 JSON，严禁输出任何 JSON 以外的解释文字。

直接淘汰（is_saas_candidate = false）的项目类型：
1. 纯桌面美化/壁纸/字体/终端配色、操作系统底层驱动补丁、特定单机游戏外挂或 Mod；
2. 纯学术论文算法复现（无实际业务输入输出场景）、刷题/教程/资料列表；
3. 纯前端基础 UI 动效小组件（如单个按钮动画库），完全不具备云端服务、托管 API 或 AI 操作层封装空间。

放行进入深度研判（is_saas_candidate = true）的项目类型：
1. Web 应用、企业/团队工具、垂直行业系统（营销/电商/客服/内容/设计/数据/运维/HR/财务等）；
2. 具备明确输入输出的服务端引擎、爬虫/解析/沙箱/自动化/音视频/AI Agent 工具（即使只有 CLI/SDK，只要能封装成云端托管 API / MCP Server 或套上 AI 对话操作界面）。"""

STAGE2_TRIAGE_USER_TEMPLATE = """请对以下 GitHub 仓库做 SaaS 化形态快筛，并提取外部商业探测关键词：

- 仓库名: {repo_full_name} (⭐ {stars_count}, 主要语言: {primary_language}, 协议: {license_spdx})
- 官网字段: {homepage_url}
- Topics: {topics_str}
- 简介: {description}
- 目录结构抽样 ({code_file_count} 个源码文件):
{tree_preview}
- README 摘要:
{readme_preview}

请严格按以下 JSON 结构输出：
{{
  "is_saas_candidate": true,
  "triage_reject_reason": "若淘汰请写明简短原因，放行填 ok",
  "product_form": "web_app | backend_engine | cli_or_sdk | ai_agent_tool | pure_local_toy",
  "official_website": "提取该项目真实的商业官网 HTTPS 链接（排除 github.com，若无填 空字符串）",
  "competitor_anchors": ["README 提及对标的商业软件，如 Typeform, Zapier，无则空数组"],
  "domain_tags": ["1到2个精准中文赛道短标签，如 AI客服、网页抓取MCP、跨境电商工具、BI数据分析"],
  "cn_search_queries": [
    "用于搜索中国大陆是否已有同类 SaaS 或飞书/企微大厂免费标配的中文搜索词 1",
    "中文搜索词 2"
  ]
}}"""

STAGE4_DEEP_SYSTEM_PROMPT = """你是一名顶级 SaaS 商业化架构师与独立项目操盘手，专注于寻找「把开源 GitHub 项目改造成高可用商业化 SaaS」的高确定性机会。
你必须严格依据提供的【GitHub 源码特征】与【外部探测真实证据】进行研判，严禁凭空捏造官方定价或国内竞品。仅输出合法 JSON。

核心评估准则（先列事实证据，再给 1-5 整数分）：
1. 中国大陆本土化套利 (china_arbitrage, 1-5分)：
   - 若原作者已在海外推出付费 Cloud SaaS（PMF 已验证），但在中国大陆存在访问困难、仅收美元/Stripe、无增值税开票、缺少微信/飞书/企微/钉钉及国内大模型适配，且国内尚未被大厂免费功能卷死 -> 给 4-5 高分！
   - 若国内飞书/钉钉/WPS/云厂商已免费原生标配且毫无差异化空间 -> 给 1 分，并将 china_giant_free_monopoly 设为 true。
2. AI 化操作与重构潜力：
   - 路径 A 人机交互 AI 化 (ai_operation_human_copilot, 1-5分)：原工具内核很强但配置极复杂（需写 SQL/正则/复杂节点/命令行），能否加一层 AI Copilot/Agent 对话自动操作层，降维卖给不懂技术的运营/业务小白？
   - 路径 B 机器调用 AI 化 (ai_operation_agent_infra, 1-5分)：原工具是否是高价值原子能力（网页抓取/文档解析/浏览器沙箱/渲染/代码执行），适合做成高可用云端 MCP Server / REST API 按调用量卖给 AI Agent 开发者？
3. 部署与运维摩擦力 (ops_friction, 1-5分)：多容器/GPU/向量库/代理池/多密钥配置越痛苦、越需要 7x24 在线（Webhook/定时监控/对外分享页），用户付“托管省心税”意愿越高（4-5分）；单文件本地用完即关给 1 分。
4. 用户画像与付费错配 (buyer_wtp, 1-5分)：程序员写的工具但最终受益者是非技术业务团队/企业预算，且帮客户赚钱获客或省人力 -> 4-5分；纯极客自嗨玩具 -> 1分。
5. 云端增值壁垒 (cloud_moat, 1-5分)：加上账号体系后能否自然长出多租户协作（Workspace/RBAC）、数据沉淀、外部生态一键 OAuth 授权、外链水印分享？
6. 单位经济与冷启动 (unit_economics, 1-5分)：计费锚点（席位/AI Credits/API用量）清晰、算力成本可控防薅羊毛、自带 PLG 传播或精准 SEO 平替词。

底座排雷门槛：
- engineering_maturity (1-5分)：源码完备可做二开底座（4-5分）；空壳 Demo 或架构耦合极难改多租户（1-2分）。
- china_compliance_and_delivery (1-5分)：国内合规干净且支持 PLG 线上自助注册付费轻交付（4-5分）；若触碰国内强监管牌照红线（跨境代理/灰产爬虫/金融牌照/医疗诊断）或必须靠线下关系招投标+驻场定制的“伪 SaaS 真外包” -> 必须给 1-2 分！

前台文案铁律（结论先行 · 电报级精炼 · 零过程废话）：
- 前台立项卡面向每天 3 秒扫读日报的创业者，所有展示字段必须直给最终商业判断，严禁写“搜索结果显示”“基于 tavily 搜索”“官网探测仅返回”“据搜索结果”等推理过程套话；
- 严禁长破折号排比与“第一步/第二步/第三步/第四步”流水账凑字数，严格遵守 JSON 模板中每个字段的字数上限！"""

STAGE4_DEEP_USER_TEMPLATE = """请对以下候选开源项目执行深度 SaaS 商业化立项研判：

【一、GitHub 仓库客观特征】
- 仓库: {repo_full_name} ({html_url})
- Star 数: {stars_count} (今日增量: {stars_delta_24h}) | Forks: {forks_count} | Issues: {open_issues_count}
- 开源协议: {license_spdx} (合规分级: {license_tier})
- 主要语言: {primary_language} | 仓库体积: {repo_size_kb} KB | 源码文件数: {code_file_count}
- 官网链接: {homepage_url}
- Topics: {topics_str}
- 对标锚点: {competitor_anchors_str}
- 相关生态仓库:
{related_repos_text}
- 目录结构抽样:
{tree_preview}
- README 核心内容:
{readme_preview}

【二、Stage 3 外部真实探测情报（严禁编造未出现的事实）】
1. 官网与海外定价页探测结果:
{official_probe_text}

2. 中国大陆市场与大厂竞品搜索结果 (来源: {china_search_provider}):
{china_search_text}

请严格输出以下 JSON 结构（所有 score 字段必须是 1 到 5 的整数，先写 evidence/reason 再给分；前台文案字段严格控制在字数上限内，直给结论）：
{{
  "one_line_commercial_pitch": "28字以内的商业产品短标题：直指『给谁 + 做什么托管/AI SaaS』，禁用破折号长句排比",
  "domain_tags": ["1到2个精准中文赛道短标签（每项8字内），用于跨日赛道趋势聚类"],
  "external_facts_verified": {{
    "has_official_saas": false,
    "official_pricing_anchor": "26字以内直写海外商业化与定价事实（如 'Pro $14/席/月'、'Logfire托管按量计费' 或 '仅开源CLI，暂无官方云'），禁写探测过程",
    "china_giant_free_monopoly": false,
    "china_market_status": "36字以内直写国内竞争与空缺结论（如 '国内仅云厂商IaaS组件，缺开箱即用MCP沙箱SaaS'），严禁写『搜索结果显示』",
    "compliance_risk_notes": "45字以内点明境内备案、数据或协议核心约束"
  }},
  "base_gates": {{
    "engineering_maturity": {{ "reason": "代码完整度与多租户二开改造难度评估", "score": 4 }},
    "china_compliance_and_delivery": {{ "reason": "国内合规干净度及是否适合 PLG 线上自助轻交付（排斥重度驻场外包）", "score": 4 }}
  }},
  "dimension_scores": {{
    "china_arbitrage": {{ "evidence": "海外验证度与国内网络/支付/开票/企微飞书生态断层证据", "score": 3 }},
    "ai_operation_human_copilot": {{ "evidence": "用 AI 对话/Agent 简化复杂操作、向小白扩盘的具体切入点", "score": 3 }},
    "ai_operation_agent_infra": {{ "evidence": "封装为高可用云端 MCP Server / API 卖给 Agent 的可行性", "score": 3 }},
    "ops_friction": {{ "evidence": "自部署运维痛点与 7x24 在线刚需程度", "score": 4 }},
    "buyer_wtp": {{ "evidence": "目标付费人群画像与帮赚钱/省人力的付费意愿", "score": 4 }},
    "cloud_moat": {{ "evidence": "账号多租户协作、数据沉淀与外部 OAuth 集成壁垒", "score": 4 }},
    "unit_economics": {{ "evidence": "计费指标设计、算力/Token 毛利安全性与 PLG 获客杠杆", "score": 4 }}
  }},
  "saas_mvp_blueprint": {{
    "target_buyer_persona": "28字以内精准点名买单角色与团队规模（不写长括弧背景解释）",
    "why_they_pay": "42字以内只写最痛的一刀：省去什么自建运维/门槛 + 换来什么合规/效率确定性",
    "must_build_cloud_features": [
      "38字以内『模块名：核心交付点』1（如 '本土计费与节点：多租户API配额 + 微信支付宝专票 + 国内20ms双线节点'）",
      "38字以内『模块名：核心交付点』2（AI Copilot 或云端 MCP/API 核心增值层）",
      "38字以内『模块名：核心交付点』3（可观测性/协作沉淀或本土生态模板闭环）"
    ],
    "pricing_strategy": "55字以内：核心梯度报价锚点 + 1条关键防薅毛利防线",
    "gtm_cold_start": "55字以内：拿下前100个付费种子客户最锋利的1-2个切口，禁写第一步第二步流水账",
    "fatal_risks_and_pitfalls": "55字以内：最致命的1-2条协议/官方或大厂竞争/二开红线与应对"
  }},
  "watchlist_summary": {{
    "highlight": "浓缩在 32 字以内的核心商业化亮点（供观察池表格展示）",
    "blocker": "浓缩在 28 字以内的最主要卡点或风险（供观察池表格展示）"
  }}
}}"""


def run_stage2_fast_triage(snapshot: dict) -> dict:
    """Run L1 Fast Tier LLM triage on a Stage-1 surviving repository."""
    model, base_url, api_key = resolve_tier_endpoint("fast")
    repo_name = str(snapshot.get("repo_full_name") or "")
    short_name = repo_name.split("/")[-1]

    if not api_key:
        # Offline / keyless deterministic fallback for dry-run tests
        return {
            "is_saas_candidate": True,
            "triage_reject_reason": "ok_offline_fallback",
            "product_form": "web_app",
            "official_website": str(snapshot.get("homepage_url") or ""),
            "competitor_anchors": [],
            "domain_tags": [str((snapshot.get("topics") or ["开源工具"])[0])[:16]],
            "cn_search_queries": [f"{short_name} 国内平替 SaaS"],
            "llm_skipped": True,
        }

    prompt = STAGE2_TRIAGE_USER_TEMPLATE.format(
        repo_full_name=repo_name,
        stars_count=snapshot.get("stars_count", 0),
        primary_language=snapshot.get("primary_language") or "未知",
        license_spdx=snapshot.get("license_spdx") or "未声明",
        homepage_url=snapshot.get("homepage_url") or "（无）",
        topics_str=", ".join(snapshot.get("topics") or []) or "（无）",
        description=snapshot.get("description") or "（无）",
        code_file_count=snapshot.get("code_file_count", 0),
        tree_preview="\n".join(f"  - {p}" for p in (snapshot.get("file_tree_summary") or [])[:25]) or "  （未获取目录树）",
        readme_preview=(snapshot.get("readme_excerpt") or "")[:2800] or "（无 README）",
    )

    result = call_llm_raw(
        prompt=prompt,
        model=model,
        base_url=base_url,
        api_key=api_key,
        system_prompt=STAGE2_TRIAGE_SYSTEM_PROMPT,
        temperature=0.1,
        timeout=45,
    )
    if not isinstance(result, dict):
        # Fail-open on transient L1 glitch so Stage 4 doesn't silently lose a good repo
        return {
            "is_saas_candidate": True,
            "triage_reject_reason": "l1_fallback_pass",
            "product_form": "unknown",
            "official_website": str(snapshot.get("homepage_url") or ""),
            "competitor_anchors": [],
            "domain_tags": [],
            "cn_search_queries": [f"{short_name} 国内平替 SaaS"],
        }

    return {
        "is_saas_candidate": bool(result.get("is_saas_candidate", True)),
        "triage_reject_reason": str(result.get("triage_reject_reason") or "triage_rejected")[:120],
        "product_form": str(result.get("product_form") or "unknown"),
        "official_website": str(result.get("official_website") or snapshot.get("homepage_url") or "").strip(),
        "competitor_anchors": [str(x) for x in (result.get("competitor_anchors") or []) if str(x).strip()][:5],
        "domain_tags": [str(x).strip() for x in (result.get("domain_tags") or []) if str(x).strip()][:3],
        "cn_search_queries": [str(x).strip() for x in (result.get("cn_search_queries") or []) if str(x).strip()][:2],
    }


def _format_related_repos(related: list[dict]) -> str:
    if not related:
        return "  （无相关仓库记录）"
    lines = []
    for item in related[:5]:
        if not isinstance(item, dict):
            continue
        lines.append(
            f"  - {item.get('full_name', '')} (⭐ {item.get('stargazers_count', 0)}): "
            f"{str(item.get('description') or '')[:100]}"
        )
    return "\n".join(lines) or "  （无相关仓库记录）"


def _format_china_search(results: list[dict]) -> str:
    if not results:
        return "  （未检索到外部中文网页摘要，请勿编造具体国内初创公司名称，仅基于飞书/钉钉/企微等已知大厂通用能力客观评估）"
    return "\n".join(
        f"  [{idx + 1}] {r.get('title', '')} ({r.get('url', '')})\n      {r.get('snippet', '')}"
        for idx, r in enumerate(results[:5])
    )


def run_stage4_deep_evaluation(
    snapshot: dict,
    triage_hints: dict,
    external_intel: dict,
    *,
    license_tier: str,
) -> dict | None:
    """Run L2 Reasoning Tier LLM commercial evaluation (falling back to L1 Fast Tier on transient error)
    and attach deterministic playbook scores & grade.
    """
    l2_model, l2_base, l2_key = resolve_tier_endpoint("reasoning")
    l1_model, l1_base, l1_key = resolve_tier_endpoint("fast")

    official_probe = external_intel.get("official_probe") or {}
    if official_probe.get("reachable") and official_probe.get("excerpt"):
        official_probe_text = official_probe["excerpt"]
    elif official_probe.get("probed_url"):
        official_probe_text = f"官网 ({official_probe['probed_url']}) 无法直连或未提取到公开定价文本。"
    else:
        official_probe_text = "该仓库未绑定独立商业官网。"

    prompt = STAGE4_DEEP_USER_TEMPLATE.format(
        repo_full_name=snapshot.get("repo_full_name", ""),
        html_url=snapshot.get("html_url", ""),
        stars_count=snapshot.get("stars_count", 0),
        stars_delta_24h=snapshot.get("stars_delta_24h", 0),
        forks_count=snapshot.get("forks_count", 0),
        open_issues_count=snapshot.get("open_issues_count", 0),
        license_spdx=snapshot.get("license_spdx") or "未声明",
        license_tier=license_tier,
        primary_language=snapshot.get("primary_language") or "未知",
        repo_size_kb=snapshot.get("repo_size_kb", 0),
        code_file_count=snapshot.get("code_file_count", 0),
        homepage_url=official_probe.get("probed_url") or snapshot.get("homepage_url") or "（无）",
        topics_str=", ".join(snapshot.get("topics") or []) or "（无）",
        competitor_anchors_str=", ".join(triage_hints.get("competitor_anchors") or []) or "（未显式声明）",
        related_repos_text=_format_related_repos(snapshot.get("related_repositories") or []),
        tree_preview="\n".join(f"  - {p}" for p in (snapshot.get("file_tree_summary") or [])[:35]) or "  （无目录抽样）",
        readme_preview=(snapshot.get("readme_excerpt") or "")[:4500] or "（无 README）",
        official_probe_text=official_probe_text,
        china_search_provider=external_intel.get("china_search_provider") or "unavailable",
        china_search_text=_format_china_search(external_intel.get("china_search_results") or []),
    )

    raw_ai: dict | None = None
    used_model = ""

    if l2_key:
        raw_ai = call_llm_raw(
            prompt=prompt,
            model=l2_model,
            base_url=l2_base,
            api_key=l2_key,
            system_prompt=STAGE4_DEEP_SYSTEM_PROMPT,
            temperature=0.1,
            timeout=105,
        )
        if isinstance(raw_ai, dict):
            used_model = l2_model

    if not isinstance(raw_ai, dict) and l1_key and (l1_model != l2_model or l1_base != l2_base):
        print(f"  ↪️ L2 推理降级回退至 L1 ({l1_model}) [{snapshot.get('repo_full_name')}]")
        raw_ai = call_llm_raw(
            prompt=prompt,
            model=l1_model,
            base_url=l1_base,
            api_key=l1_key,
            system_prompt=STAGE4_DEEP_SYSTEM_PROMPT,
            temperature=0.1,
            timeout=60,
        )
        if isinstance(raw_ai, dict):
            used_model = l1_model

    if not isinstance(raw_ai, dict):
        return None

    scoring = compute_playbook_scores(raw_ai, license_tier=license_tier)
    blueprint = raw_ai.get("saas_mvp_blueprint") if isinstance(raw_ai.get("saas_mvp_blueprint"), dict) else {}
    facts = raw_ai.get("external_facts_verified") if isinstance(raw_ai.get("external_facts_verified"), dict) else {}
    watch = raw_ai.get("watchlist_summary") if isinstance(raw_ai.get("watchlist_summary"), dict) else {}

    domain_tags = [
        str(t).strip()
        for t in (raw_ai.get("domain_tags") or triage_hints.get("domain_tags") or [])
        if str(t).strip()
    ][:3]

    must_features = [
        clean_commercial_copy(f, max_chars=52)
        for f in (blueprint.get("must_build_cloud_features") or [])
        if clean_commercial_copy(f)
    ][:3]
    if not must_features:
        must_features = ["多租户账号与团队权限隔离 + 云端托管一键开通"]

    pitch = clean_commercial_copy(
        raw_ai.get("one_line_commercial_pitch") or snapshot.get("description") or snapshot["repo_full_name"],
        max_chars=38,
    )
    why_pay = clean_commercial_copy(
        blueprint.get("why_they_pay") or "省去复杂部署运维成本，获得开箱即用的云端协作与本土化支持。",
        max_chars=56,
    )
    pricing = clean_commercial_copy(
        blueprint.get("pricing_strategy") or "基础免费试用 + 团队席位或按量 Credits 阶梯订阅。",
        max_chars=75,
    )
    gtm = clean_commercial_copy(
        blueprint.get("gtm_cold_start") or "围绕开源平替关键词与垂直社群切入首批种子客户。",
        max_chars=75,
    )
    risks = clean_commercial_copy(
        blueprint.get("fatal_risks_and_pitfalls") or "关注原项目迭代节奏与云端多租户隔离改造成本。",
        max_chars=80,
    )
    if license_tier == "RED_RESTRICTED" and "重写" not in risks and "代理" not in risks:
        risks = clean_commercial_copy(
            f"【协议限制：{snapshot.get('license_spdx') or '非商用'}】禁直接托管售卖，仅可独立重写或谈官方授权。{risks}",
            max_chars=96,
        )

    return {
        "repo_key": snapshot["repo_key"],
        "repo_full_name": snapshot["repo_full_name"],
        "html_url": snapshot["html_url"],
        "homepage_url": official_probe.get("probed_url") or snapshot.get("homepage_url") or "",
        "stars_count": snapshot.get("stars_count", 0),
        "stars_delta_24h": snapshot.get("stars_delta_24h", 0),
        "primary_language": snapshot.get("primary_language") or "",
        "license_spdx": snapshot.get("license_spdx") or "NOASSERTION",
        "license_tier": license_tier,
        "grade": scoring["grade"],
        "final_score": scoring["final_score"],
        "primary_playbook": scoring["primary_playbook"],
        "primary_playbook_label": scoring["primary_playbook_label"],
        "secondary_playbooks": scoring["secondary_playbooks"],
        "secondary_playbook_labels": [PLAYBOOK_LABELS[p] for p in scoring["secondary_playbooks"] if p in PLAYBOOK_LABELS],
        "playbook_scores": scoring["playbook_scores"],
        "compound_bonus": scoring["compound_bonus"],
        "veto_reasons": scoring["veto_reasons"],
        "domain_tags": domain_tags,
        "one_line_commercial_pitch": pitch,
        "external_facts_verified": {
            "has_official_saas": bool(facts.get("has_official_saas")),
            "official_pricing_anchor": clean_commercial_copy(
                facts.get("official_pricing_anchor") or "暂无官方付费云",
                max_chars=38,
            ),
            "pricing_probe_url": official_probe.get("pricing_url") or official_probe.get("probed_url") or "",
            "china_giant_free_monopoly": bool(facts.get("china_giant_free_monopoly")),
            "china_market_status": clean_commercial_copy(facts.get("china_market_status") or "", max_chars=48),
            "compliance_risk_notes": clean_commercial_copy(facts.get("compliance_risk_notes") or "", max_chars=60),
        },
        "base_gates": raw_ai.get("base_gates") or {},
        "dimension_scores": raw_ai.get("dimension_scores") or {},
        "target_buyer_persona": clean_commercial_copy(
            blueprint.get("target_buyer_persona") or "业务团队与中小企业技术负责人",
            max_chars=38,
        ),
        "why_they_pay": why_pay,
        "must_build_cloud_features": must_features,
        "pricing_strategy": pricing,
        "gtm_cold_start": gtm,
        "fatal_risks_and_pitfalls": risks,
        "watchlist_highlight": clean_commercial_copy(watch.get("highlight") or pitch, max_chars=42),
        "watchlist_blocker": clean_commercial_copy(watch.get("blocker") or risks, max_chars=38),
        "evaluated_by_model": used_model,
    }
