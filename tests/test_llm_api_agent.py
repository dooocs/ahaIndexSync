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
