from datetime import datetime
import unittest

from stages.agents import (
    AGENT_REGISTRY,
    classify_demand_route,
    get_specialist_agent,
    verify_domestic_offer_payload,
)
from stages.free_plans import PLANS
from stages.free_resources import CN


class DomesticSpecialistAgentsTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 23, 55, tzinfo=CN)

    def test_all_11_implemented_specialist_agents_are_registered(self):
        expected_routes = {
            ("ai", "LLM API"): "agent.ai.llm_api",
            ("ai", "机器翻译"): "agent.ai.mt",
            ("data", "AI 联网搜索"): "agent.data.search",
            ("storage", "Supabase / BaaS"): "agent.storage.baas",
            ("storage", "云数据库"): "agent.storage.db",
            ("storage", "Redis / KV 缓存"): "agent.storage.kv",
            ("storage", "对象存储与图床"): "agent.storage.oss",
            ("reach", "邮件发送"): "agent.reach.email",
            ("reach", "用户登录 Auth"): "agent.reach.auth",
            ("ops", "报错与运维告警"): "agent.ops.alert",
            ("ops", "代码与 CI 构建"): "agent.ops.ci",
        }
        for route, agent_id in expected_routes.items():
            self.assertIn(route, AGENT_REGISTRY)
            self.assertEqual(get_specialist_agent(*route).agent_id, agent_id)

    def test_domestic_plans_route_to_exact_sub_dimensions(self):
        expected = {
            "ali-supabase": ("storage", "Supabase / BaaS"),
            "tc-cloudbase": ("storage", "Supabase / BaaS"),
            "sqlpub-mysql": ("storage", "云数据库"),
            "tc-edgeone-kv": ("storage", "Redis / KV 缓存"),
            "bitiful-s4": ("storage", "对象存储与图床"),
            "qiniu-kodo": ("storage", "对象存储与图床"),
            "authing-auth": ("reach", "用户登录 Auth"),
            "ali-idaas": ("reach", "用户登录 Auth"),
            "sendcloud-email": ("reach", "邮件发送"),
            "baidu-search": ("data", "AI 联网搜索"),
            "baidu-mt": ("ai", "机器翻译"),
            "tc-cnb": ("ops", "代码与 CI 构建"),
            "hw-codearts": ("ops", "代码与 CI 构建"),
            "ali-acr": ("ops", "代码与 CI 构建"),
            "tc-tcr": ("ops", "代码与 CI 构建"),
            "ali-arms": ("ops", "报错与运维告警"),
        }
        by_id = {p.id: p for p in PLANS}
        for pid, route in expected.items():
            self.assertIn(pid, by_id, f"Missing domestic plan {pid}")
            p = by_id[pid]
            actual = classify_demand_route({"name": p.name, "use": p.use, "domain": p.terms.url})
            self.assertEqual(actual, route, f"{pid} routed to {actual}, expected {route}")

    def test_domestic_agents_enforce_verbatim_quotes_and_barrel_caps(self):
        # 1. Aliyun Supabase 1C2G -> L1
        env = verify_domestic_offer_payload(
            {"name": "阿里云 Supabase", "use": "Supabase BaaS"},
            {
                "provider_id": "ali-supabase",
                "provider_name": "阿里云 Supabase",
                "metering": {"spec_summary": "1C2G", "storage_gb": 1.0, "cycle": "长期免费"},
                "constraints": {"headline_tags": ["1C2G", "仅限开发测试"], "dev_test_only": True, "has_sla": False},
                "proofs": [{"field": "terms", "url": "https://help.aliyun.com/supa", "quote": "1C2G"}],
            },
            {"https://help.aliyun.com/supa": "免费版 1C2G 存储在云盘（免费版 1 GB 大小）"},
            self.now,
        )
        self.assertEqual(env.barrel_level, "L1")

        # 2. Aliyun IDaaS 10 accounts -> L0
        idaas = verify_domestic_offer_payload(
            {"name": "阿里云 IDaaS EIAM", "use": "身份管理"},
            {
                "provider_id": "ali-idaas",
                "provider_name": "阿里云 IDaaS EIAM",
                "metering": {"free_mau_or_accounts": 10},
                "constraints": {"headline_tags": ["10 账户", "3 应用"]},
                "proofs": [{"field": "terms", "url": "https://help.aliyun.com/idaas", "quote": "实例最大账户数 10"}],
            },
            {"https://help.aliyun.com/idaas": "免费版 实例最大账户数 10 实例最大应用数 3"},
            self.now,
        )
        self.assertEqual(idaas.barrel_level, "L0")

        # 3. EdgeOne KV 1M reads + 1GB -> L2
        kv = verify_domestic_offer_payload(
            {"name": "腾讯云 EdgeOne KV", "use": "KV 存储"},
            {
                "provider_id": "tc-edgeone-kv",
                "provider_name": "腾讯云 EdgeOne KV",
                "metering": {"reads_per_month": 1_000_000, "writes_per_month": 10_000, "storage_gb": 1.0},
                "constraints": {"headline_tags": ["100万读/月", "超额不扣费"]},
                "proofs": [{"field": "terms", "url": "https://edgeone.ai/kv", "quote": "不产生后付费账单"}],
            },
            {"https://edgeone.ai/kv": "免费版 100 万 1 万 1 GB 不产生后付费账单"},
            self.now,
        )
        self.assertEqual(kv.barrel_level, "L2")

        # 4. Baidu Search 1500/mo daily drip -> L1
        search = verify_domestic_offer_payload(
            {"name": "百度千帆 Web Search", "use": "联网搜索"},
            {
                "provider_id": "baidu-search",
                "provider_name": "百度千帆 Web Search",
                "metering": {"monthly_calls": 1500, "cycle": "按天"},
                "constraints": {"headline_tags": ["1500次/月", "按天发放"], "daily_drip_cap": 50},
                "proofs": [{"field": "terms", "url": "https://cloud.baidu.com/s", "quote": "每月免费额度为 1500 次"}],
            },
            {"https://cloud.baidu.com/s": "每月免费额度为 1500 次（按天发放约每天 50 次）"},
            self.now,
        )
        self.assertEqual(search.barrel_level, "L1")

        # 5. Paraphrased / mismatched quote must reject
        bad = verify_domestic_offer_payload(
            {"name": "七牛云 Kodo", "use": "云存储"},
            {
                "provider_id": "qiniu-kodo",
                "provider_name": "七牛云 Kodo",
                "metering": {"storage_gb": 10, "egress_gb_per_month": 10},
                "constraints": {"headline_tags": ["10GB 存储"]},
                "proofs": [{"field": "terms", "url": "https://developer-doc.qiniu.com/free", "quote": "永久送100GB"}],
            },
            {"https://developer-doc.qiniu.com/free": "标准存储空间：10GB/月"},
            self.now,
        )
        self.assertEqual(bad.barrel_level, "rejected")
        self.assertEqual(bad.metering["rejected_reason"], "verbatim_quote_mismatch:terms")

        # 6. Negative withdrawal clause must reject
        withdrawn = verify_domestic_offer_payload(
            {"name": "阿里云 ARMS 可观测", "use": "可观测监控"},
            {
                "provider_id": "ali-arms",
                "provider_name": "阿里云 ARMS 可观测",
                "metering": {"monthly_free_gb": 50},
                "constraints": {"headline_tags": ["25GB指标+25GB链路"]},
                "proofs": [{"field": "terms", "url": "https://help.aliyun.com/arms", "quote": "指标 25GB"}],
            },
            {"https://help.aliyun.com/arms": "指标 25GB，但免费额度已取消"},
            self.now,
        )
        self.assertEqual(withdrawn.barrel_level, "rejected")
        self.assertTrue(withdrawn.metering["rejected_reason"].startswith("negative_policy_detected:"))


if __name__ == "__main__":
    unittest.main()
