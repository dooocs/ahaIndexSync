"""Unit and end-to-end mocked pipeline tests for Proposition 01: SaaS Commercialization Opportunities."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline.topic_engine import SaasOpportunityProcessor, render_saas_topic_markdown, run_all_topics
from stages.topic_saas_intel import (
    extract_pricing_snippets,
    extract_visible_html_text,
    is_safe_public_https_url,
)
from stages.topic_saas_prompts import clean_commercial_copy
from stages.topic_saas_rules import (
    classify_license_tier,
    compute_playbook_scores,
    detect_rolling_clusters,
    evaluate_stage1_hard_rules,
    parse_github_repo,
    should_skip_dedup,
    validate_daily_topic_report_contract,
)


class TopicSaasRulesTest(unittest.TestCase):
    def test_parse_github_repo_rejects_subpages_and_accepts_canonical_urls(self):
        self.assertEqual(parse_github_repo("https://github.com/calcom/cal.com"), ("calcom", "cal.com"))
        self.assertEqual(parse_github_repo("https://github.com/firecrawl/firecrawl.git"), ("firecrawl", "firecrawl"))
        self.assertEqual(parse_github_repo("langgenius/dify"), ("langgenius", "dify"))
        self.assertIsNone(parse_github_repo("https://github.com/calcom/cal.com/issues/12"))
        self.assertIsNone(parse_github_repo("https://github.com/trending"))
        self.assertIsNone(parse_github_repo("https://gitlab.com/foo/bar"))

    def test_license_classification_respects_spdx_and_readme_clauses(self):
        self.assertEqual(classify_license_tier("MIT"), "GREEN")
        self.assertEqual(classify_license_tier("Apache-2.0"), "GREEN")
        self.assertEqual(classify_license_tier("AGPL-3.0-only"), "YELLOW_STRICT")
        self.assertEqual(classify_license_tier("SSPL-1.0"), "RED_RESTRICTED")
        self.assertEqual(classify_license_tier("BUSL-1.1"), "RED_RESTRICTED")
        self.assertEqual(classify_license_tier("NOASSERTION"), "RED_RESTRICTED")
        self.assertEqual(
            classify_license_tier("MIT", "This project uses MIT with Commons Clause restriction."),
            "RED_RESTRICTED",
        )

    def test_dedup_gate_skips_recent_and_wakes_on_star_surge_or_new_homepage(self):
        existing = {
            "snapshot_date": "2026-12-10",
            "stars_at_eval": 1500,
            "homepage_at_eval": "",
        }
        skip, reason = should_skip_dedup(
            existing,
            current_stars=1800,
            current_homepage="",
            reference_date="2026-12-25",
        )
        self.assertTrue(skip)
        self.assertEqual(reason, "recent_evaluated_skip")

        # 2x+ stars and >=2000 delta triggers re-evaluation
        skip_surge, reason_surge = should_skip_dedup(
            existing,
            current_stars=4200,
            current_homepage="",
            reference_date="2026-12-25",
        )
        self.assertFalse(skip_surge)
        self.assertEqual(reason_surge, "star_surge_recheck")

        # Newly launched commercial website triggers re-evaluation
        skip_home, reason_home = should_skip_dedup(
            existing,
            current_stars=1700,
            current_homepage="https://acme-cloud.io",
            reference_date="2026-12-25",
        )
        self.assertFalse(skip_home)
        self.assertEqual(reason_home, "new_homepage_recheck")

        # >60 days old expires TTL
        skip_ttl, reason_ttl = should_skip_dedup(
            existing,
            current_stars=1600,
            current_homepage="",
            reference_date="2027-02-20",
        )
        self.assertFalse(skip_ttl)
        self.assertEqual(reason_ttl, "ttl_expired")

    def test_ssrf_guard_blocks_loopback_private_and_http(self):
        self.assertTrue(is_safe_public_https_url("https://cal.com/pricing"))
        self.assertFalse(is_safe_public_https_url("http://cal.com/pricing"))
        self.assertFalse(is_safe_public_https_url("https://localhost:8080/pricing"))
        self.assertFalse(is_safe_public_https_url("https://127.0.0.1/admin"))
        self.assertFalse(is_safe_public_https_url("https://10.0.0.8/secret"))
        self.assertFalse(is_safe_public_https_url("https://user:pass@cal.com/pricing"))

    def test_html_extractor_strips_scripts_and_finds_pricing_links(self):
        html = """
        <html>
          <head><style>.x{color:red}</style><script>window.secret=1;</script></head>
          <body>
            <nav><a href="/pricing">Pricing</a><a href="http://insecure.example.com">Old</a></nav>
            <main><h1>Open Source Form Builder</h1><p>Cloud Pro starts at $29/mo with Slack & Stripe OAuth.</p></main>
          </body>
        </html>
        """
        text, links = extract_visible_html_text(html, "https://forms.example.com")
        self.assertNotIn("window.secret", text)
        self.assertIn("$29/mo", text)
        self.assertIn("https://forms.example.com/pricing", links)
        snippet = extract_pricing_snippets(text)
        self.assertIn("$29/mo", snippet)

    def test_clean_commercial_copy_strips_meta_prefixes_and_clamps_cleanly(self):
        raw = "基于 tavily 搜索结果：国内仅阿里云 FC 沙箱属 IaaS 组件，缺开箱即用 MCP 沙箱 SaaS；社区仍以本地 Docker 拼装为主。"
        cleaned = clean_commercial_copy(raw, max_chars=42)
        self.assertFalse(cleaned.startswith("基于"))
        self.assertLessEqual(len(cleaned), 42)
        self.assertEqual(cleaned, "国内仅阿里云 FC 沙箱属 IaaS 组件，缺开箱即用 MCP 沙箱 SaaS")

    def test_rolling_cluster_detection_requires_three_repos(self):
        rows = [
            {
                "repo_full_name": "org1/browser-mcp",
                "final_score": 86,
                "grade": "S",
                "primary_playbook": "AGENT_INFRA",
                "domain_tags": ["浏览器自动化MCP"],
                "evaluation_payload": {"one_line_commercial_pitch": "云端无头浏览器 MCP"},
            },
            {
                "repo_full_name": "org2/web-agent-sandbox",
                "final_score": 78,
                "grade": "A",
                "primary_playbook": "AGENT_INFRA",
                "domain_tags": ["浏览器自动化MCP"],
                "evaluation_payload": {"one_line_commercial_pitch": "Agent 网页交互沙箱"},
            },
            {
                "repo_full_name": "org3/dom-crawler-api",
                "final_score": 68,
                "grade": "B",
                "primary_playbook": "AGENT_INFRA",
                "domain_tags": ["浏览器自动化MCP"],
                "evaluation_payload": {"one_line_commercial_pitch": "高并发 DOM 提取 API"},
            },
        ]
        clusters = detect_rolling_clusters(rows)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]["track_name"], "浏览器自动化MCP")
        self.assertEqual(clusters[0]["repo_count"], 3)


class TopicSaasPipelineTest(unittest.TestCase):
    def test_end_to_end_offline_processor_filters_noise_and_validates_contract(self):
        observations = [
            {
                "observation_id": "1",
                "sub_source_type": "github_trending",
                "title": "sindresorhus/awesome-ai",
                "url": "https://github.com/sindresorhus/awesome-ai",
                "content": "A curated list of awesome AI tools",
                "metrics": {"stars": 9000},
                "extra": {"license_spdx": "MIT", "topics": ["awesome"], "size_kb": 300, "code_file_count": 0, "tree_checked": True},
                "readme": "# Awesome AI",
            },
            {
                "observation_id": "2",
                "sub_source_type": "github_trending",
                "title": "documenso/documenso",
                "url": "https://github.com/documenso/documenso",
                "content": "The Open Source DocuSign Alternative",
                "metrics": {"stars": 8800, "stars_today": 320},
                "extra": {
                    "license_spdx": "MIT",
                    "homepage": "https://documenso.com",
                    "language": "TypeScript",
                    "topics": ["esignature", "saas"],
                    "size_kb": 14500,
                    "code_file_count": 210,
                    "tree_checked": True,
                },
                "readme": "Open source DocuSign alternative built with Next.js and Prisma.",
            },
        ]

        mock_triage = {
            "is_saas_candidate": True,
            "triage_reject_reason": "ok",
            "product_form": "web_app",
            "official_website": "https://documenso.com",
            "competitor_anchors": ["DocuSign"],
            "domain_tags": ["电子签章SaaS"],
            "cn_search_queries": ["Documenso 国内 电子签"],
        }

        mock_l2_json = {
            "one_line_commercial_pitch": "面向出海与跨境外贸团队的 AI 合同审查与轻量化电子签章 SaaS",
            "domain_tags": ["跨境电子签章"],
            "external_facts_verified": {
                "has_official_saas": True,
                "official_pricing_anchor": "Individual $24/mo, Teams $49/mo",
                "china_giant_free_monopoly": False,
                "china_market_status": "国内传统电子签（法大大/e签宝）偏重国内实名CA且重商务销售，跨境轻量美元/人民币双轨外贸签署存在空白",
                "compliance_risk_notes": "主打跨境贸易合同归档与 AI 风险审阅，若涉及境内法律效力需对接持牌 CA 接口",
            },
            "base_gates": {
                "engineering_maturity": {"reason": "Next.js + Prisma 现代多租户结构完备", "score": 5},
                "china_compliance_and_delivery": {"reason": "跨境外贸场景支持纯线上 PLG 自助订阅", "score": 4},
            },
            "dimension_scores": {
                "china_arbitrage": {"evidence": "官方仅收美元且国内访问慢，无企微/飞书审批打通", "score": 5},
                "ai_operation_human_copilot": {"evidence": "可内置双语外贸合同条款风险 AI 自动标红与一键起草", "score": 4},
                "ai_operation_agent_infra": {"evidence": "可提供自动发约签署 Webhook API", "score": 3},
                "ops_friction": {"evidence": "证书管理、邮件送达率与 PDF 存证高可用要求高", "score": 4},
                "buyer_wtp": {"evidence": "外贸老板与法务高频刚需，对标 DocuSign 价格敏感", "score": 5},
                "cloud_moat": {"evidence": "历史合同存证沉淀与飞书/企微审批流绑定带来极高留存", "score": 5},
                "unit_economics": {"evidence": "边际成本极低，外部签署链接自带品牌传播", "score": 5},
            },
            "saas_mvp_blueprint": {
                "target_buyer_persona": "中小型跨境电商、外贸 SOHO 与出海 SaaS 商务团队",
                "why_they_pay": "无需折腾证书与海外邮件网关，支持微信/支付宝付款开票且内置外贸合同双语 AI 审阅。",
                "must_build_cloud_features": [
                    "国内高速节点 + 微信/支付宝订阅与增值税开票体系",
                    "基于 DeepSeek 的中英外贸合同风险条款一键审查 Copilot",
                    "飞书 / 企业微信审批通过后自动触发外发签署闭环",
                ],
                "pricing_strategy": "免费版每月 3 份带水印；专业版 99 元/月；AI 合同审查按点数包叠加。",
                "gtm_cold_start": "外贸/跨境社群投放『免费中英合同 AI 避坑体检』工具引流转化。",
                "fatal_risks_and_pitfalls": "注意核实上游仓库最新协议分支，境内电子签名法律效力需清晰界定适用跨境场景。",
            },
            "watchlist_summary": {
                "highlight": "海外已验证 $49/月定价，叠加跨境双语 AI 审合同切口极准",
                "blocker": "纯境内合同场景需对接持牌 CA 通道",
            },
        }

        with tempfile.TemporaryDirectory() as tmpdir, \
             patch("pipeline.topic_engine.run_stage2_fast_triage", return_value=mock_triage), \
             patch("stages.topic_saas_prompts.resolve_tier_endpoint", return_value=("deepseek-reasoner", "https://api.deepseek.com", "test-key")), \
             patch("stages.topic_saas_prompts.call_llm_raw", return_value=mock_l2_json):
            out_path = Path(tmpdir)
            reports = run_all_topics(
                report_date="2026-12-25",
                observations=observations,
                dry_run=True,
                enable_network_probes=False,
                output_dir=out_path,
            )

            self.assertEqual(len(reports), 1)
            rep = reports[0]
            ok, reason = validate_daily_topic_report_contract(rep)
            self.assertTrue(ok, reason)
            self.assertEqual(rep["stats_summary"]["total_scanned"], 2)
            self.assertEqual(rep["stats_summary"]["rule_filtered"], 1)
            self.assertEqual(rep["stats_summary"]["deep_evaluated"], 1)
            self.assertEqual(len(rep["featured_blueprints"]), 1)
            bp = rep["featured_blueprints"][0]
            self.assertEqual(bp["grade"], "S")
            self.assertEqual(bp["primary_playbook"], "CHINA_ARBITRAGE")
            self.assertTrue((out_path / "2026-12-25_saas_opportunity.json").exists())
            md_text = (out_path / "2026-12-25_saas_opportunity.md").read_text(encoding="utf-8")
            self.assertIn("documenso/documenso", md_text)
            self.assertIn("出海反哺 · 国内版 SaaS", md_text)

    def test_empty_sa_day_renders_clean_banner_without_forced_padding(self):
        report = {
            "report_date": "2026-12-25",
            "topic_id": "saas_opportunity",
            "topic_order": 1,
            "topic_title": "命题一 · GitHub 开源项目 SaaS 化机会",
            "topic_subtitle": "副标题",
            "stats_summary": {
                "total_scanned": 40,
                "dedup_skipped": 10,
                "rule_filtered": 22,
                "triage_filtered": 5,
                "deep_evaluated": 3,
            },
            "featured_blueprints": [],
            "watchlist_items": [],
            "cluster_signals": [],
        }
        ok, reason = validate_daily_topic_report_contract(report)
        self.assertTrue(ok, reason)
        md = render_saas_topic_markdown(report)
        self.assertIn("宁缺毋滥", md)


if __name__ == "__main__":
    unittest.main()
