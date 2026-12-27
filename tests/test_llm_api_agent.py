from datetime import datetime, timedelta
import unittest

from stages.agents import (
    CATEGORY_DOMAINS,
    DOMAIN_SUB_DIMENSIONS,
    L2_AGENT_SPECS,
    LlmApiQuotaCalculator,
    classify_demand_route,
    get_specialist_agent,
    should_trigger_weekly_review,
)
from stages.free_resources import CN


class TaxonomyAndLlmApiAgentTests(unittest.TestCase):
    def test_top_level_6x21_taxonomy_completeness(self):
        self.assertEqual(list(CATEGORY_DOMAINS.keys()), ["ai", "data", "compute", "storage", "reach", "ops"])
        total_subs = sum(len(v) for v in DOMAIN_SUB_DIMENSIONS.values())
        self.assertEqual(total_subs, 21)
        self.assertEqual(len(L2_AGENT_SPECS), 21)
        agent = get_specialist_agent("ai", "LLM API")
        self.assertIsNotNone(agent)
        self.assertEqual(agent.agent_id, "agent.ai.llm_api")

    def test_non_llm_items_do_not_leak_into_llm_api(self):
        self.assertEqual(
            classify_demand_route({"name": "阿里云 OpenAgent", "domain": "help.aliyun.com", "use": "运维智能体"}),
            ("ops", "报错与运维告警"),
        )
        self.assertEqual(
            classify_demand_route({"name": "Prismix", "domain": "prismix.dev", "use": "监控告警", "summary": "OpenAI status API"}),
            ("ops", "报错与运维告警"),
        )
        self.assertEqual(
            classify_demand_route({"name": "AlphaAI", "domain": "alphai.io", "use": "数据接口", "summary": "Financial news API per-ticker"}),
            ("data", "垂直基础数据"),
        )
        self.assertEqual(
            classify_demand_route({"name": "Azure Cognitive Services", "domain": "azure.microsoft.com", "use": "模型服务"}),
            ("ai", "其他 AI 能力"),
        )
        self.assertEqual(
            classify_demand_route({"name": "魔搭 ModelScope", "domain": "modelscope.cn", "use": "模型推理"}),
            ("ai", "LLM API"),
        )

    def test_deterministic_quota_conversions(self):
        # 1. Per-call points: ModelScope 250 Magicubes / 2 per call = 125 calls/day
        self.assertEqual(LlmApiQuotaCalculator.from_points(250, 2), 125)
        # 2. Token pack: 1,000,000 tokens / 5,000 standard call = 200 calls
        self.assertEqual(LlmApiQuotaCalculator.from_tokens(1_000_000), 200)
        # 3. Cash credit: ¥14 credit on DeepSeek-V4.1-Flash (¥2/M in, ¥8/M out -> ¥0.016/call) = 875 one-off calls
        self.assertEqual(LlmApiQuotaCalculator.from_cash_credit(14.0, 2.0, 8.0), 875)
        #    ¥14 credit on DeepSeek-V4-Pro (¥12/M in, ¥24/M out -> ¥0.072/call) = 194 one-off calls
        self.assertEqual(LlmApiQuotaCalculator.from_cash_credit(14.0, 12.0, 24.0), 194)
        # 4. Compute units: Cloudflare 10,000 Neurons on R1-Distill-Qwen-32B (45170 in, 443756 out -> 624.436/call) = 16 calls/day
        self.assertEqual(LlmApiQuotaCalculator.from_compute_units(10_000, 45170, 443756), 16)
        # 5. Rate limits: Groq 100 RPD & 200K TPD -> min(100, 40) = 40 standard full-context calls/day
        self.assertEqual(LlmApiQuotaCalculator.from_rate_limits(rpd=100, tpd=200_000), 40)

    def test_vendor_equivalent_and_small_model_only_modes(self):
        agent = get_specialist_agent("ai", "LLM API")
        now = datetime(2026, 12, 27, 20, 30, tzinfo=CN)
        zhipu = agent.evaluate(
            {
                "provider_id": "bigmodel",
                "provider_name": "智谱开放平台",
                "market": "cn",
                "flash_spec": {
                    "match_mode": "vendor_equivalent",
                    "actual_model": "GLM-4.7-Flash",
                    "billing_mode": "rate_limited_free_model",
                    "period": "per_day",
                },
                "pro_spec": {"match_mode": "not_offered", "period": "none"},
                "constraints": {
                    "headline_tags": ["免强制实名", "免每日签到", "V0 限并发"],
                    "kyc_gate": "cn_phone",
                    "claim_action": "auto_grant",
                    "expiry_policy": "never_expire",
                    "max_concurrency": 5,
                    "overage_risk": "hard_stop_429",
                    "network": "cn_direct",
                    "commercial_ok": True,
                },
                "proofs": [{"field": "pricing", "url": "https://docs.bigmodel.cn/cn/guide/start/pricing.md", "quote": "GLM-4.7-Flash 免费"}],
            },
            {"https://docs.bigmodel.cn/cn/guide/start/pricing.md": "文本模型 GLM-4.7-Flash 免费 200K 上下文"},
            now,
        )
        self.assertEqual(zhipu.barrel_level, "L1")
        self.assertEqual(zhipu.metering["flash_quota"]["free_calls"], "unlimited_rate_capped")
        self.assertEqual(zhipu.metering["pro_quota"]["free_calls"], 0)

        sf = agent.evaluate(
            {
                "provider_id": "siliconflow",
                "provider_name": "硅基流动",
                "market": "cn",
                "flash_spec": {"match_mode": "small_model_only", "actual_model": "GLM-Z1-9B-0414", "period": "none"},
                "pro_spec": {"match_mode": "not_offered", "period": "none"},
                "effective_daily_calls": 500,
                "constraints": {
                    "headline_tags": ["必须支付宝个人实名", "仅 9B 小模型免费"],
                    "kyc_gate": "platform_realname",
                    "claim_action": "auto_grant",
                    "expiry_policy": "never_expire",
                    "rpm": 1000,
                    "overage_risk": "hard_stop_429",
                    "network": "cn_direct",
                    "commercial_ok": True,
                },
                "proofs": [{"field": "pricing", "url": "https://www.siliconflow.cn/pricing", "quote": "GLM-Z1-9B-0414 免费"}],
            },
            {"https://www.siliconflow.cn/pricing": "GLM-Z1-9B-0414 免费；DeepSeek-V4.1-Flash 输入 2 元 输出 8 元"},
            now,
        )
        self.assertEqual(sf.barrel_level, "L0")
        self.assertEqual(sf.metering["flash_quota"]["free_calls"], 0)

    def test_weekly_cadence_trigger(self):
        now = datetime(2026, 12, 27, 19, 30, tzinfo=CN)
        self.assertEqual(
            should_trigger_weekly_review(now=now, last_reviewed_at=None, prior_fingerprint=None, current_fingerprint="a"),
            (True, "first_review"),
        )
        self.assertEqual(
            should_trigger_weekly_review(
                now=now,
                last_reviewed_at=now - timedelta(days=2),
                prior_fingerprint="a",
                current_fingerprint="b",
            ),
            (True, "evidence_fingerprint_changed"),
        )
        self.assertEqual(
            should_trigger_weekly_review(
                now=now,
                last_reviewed_at=now - timedelta(days=3),
                prior_fingerprint="a",
                current_fingerprint="a",
            ),
            (False, "fresh_within_weekly_window"),
        )
        self.assertEqual(
            should_trigger_weekly_review(
                now=now,
                last_reviewed_at=now - timedelta(days=7),
                prior_fingerprint="a",
                current_fingerprint="a",
            ),
            (True, "weekly_cadence_due"),
        )


if __name__ == "__main__":
    unittest.main()
