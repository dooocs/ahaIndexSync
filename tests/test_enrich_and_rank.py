import unittest
from unittest.mock import MagicMock, patch

from enrichers.registry import list_enrichers
from pipeline.config_loader import PipelineConfig, RankGroupConfig
from stages.enrich import run_enrich
from stages.rank import _format_enrichment_hint, run_rank


class EnrichAndRankTests(unittest.TestCase):
    def test_registry_keeps_only_active_enrichers(self):
        names = [cls.name for cls in list_enrichers()]
        self.assertEqual(
            names,
            ["hn_comments", "v2ex_discussion", "content_digest", "github_ecosystem", "web_search"],
        )

    def test_run_enrich_writes_item_enrichments_without_subject_tables(self):
        sb = MagicMock()
        tables: dict[str, MagicMock] = {}
        sb.table.side_effect = lambda name: tables.setdefault(name, MagicMock())

        config = PipelineConfig(params={"enrich_enabled": True, "enrich_max_workers": 1})
        items = [
            {
                "item_id": "hn-1",
                "source_name": "HackerNews",
                "content_type": "news",
                "raw_title": "HN Story",
                "processed_title": "HN Story",
                "summary": "Summary",
                "aha_index": 0.8,
                "raw_metrics": {"hn_id": 12345},
                "extra": {"top_comments": [{"points": 50, "author": "alice", "text": "Great tool"}]},
            },
            {
                "item_id": "gh-1",
                "source_name": "GitHub Trending",
                "content_type": "repo",
                "original_url": "https://github.com/acme/demo",
                "raw_title": "acme/demo",
                "processed_title": "acme/demo",
                "summary": "Demo repo",
                "aha_index": 0.9,
                "raw_metrics": {"stars": 1200},
                "extra": {
                    "repo_full_name": "acme/demo",
                    "topics": ["ai"],
                    "related_repositories": [{"full_name": "other/tool", "stargazers_count": 300}],
                },
            },
            {
                "item_id": "web-1",
                "source_name": "TechBlog",
                "content_type": "article",
                "raw_title": "Deep Dive",
                "processed_title": "Deep Dive",
                "summary": "Article summary",
                "aha_index": 0.7,
                "extra": {
                    "web_search": {
                        "query": "Deep Dive",
                        "results": [{"title": "Related", "url": "https://example.com/r", "content": "Snippet"}],
                    }
                },
            },
        ]

        with patch("stages.enrich.today_str", return_value="2026-12-06"), patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""}):
            stats = run_enrich(sb, config, items, table_suffix="_test")

        self.assertEqual(stats["enrichments_written"], 3)
        self.assertEqual(set(tables.keys()), {"item_enrichments_test"})
        upsert_rows = tables["item_enrichments_test"].upsert.call_args.args[0]
        by_type = {row["enrichment_type"]: row for row in upsert_rows}
        self.assertEqual(set(by_type.keys()), {"comments", "ecosystem", "web_context"})
        self.assertEqual(by_type["comments"]["enricher_name"], "hn_comments")
        self.assertEqual(by_type["ecosystem"]["enricher_name"], "github_ecosystem")
        self.assertEqual(by_type["web_context"]["enricher_name"], "web_search")

    def test_rank_formats_hints_and_injects_enrichment_without_subject_tables(self):
        hints = _format_enrichment_hint(
            {
                "comments": {
                    "sentiment": "mixed",
                    "core_debate": "轻量但生态尚不成熟",
                    "alternatives": ["ToolA", "ToolB"],
                },
                "ecosystem": {
                    "competitors": [{"name": "other/tool", "stars": 300}],
                    "ecosystem_position": "轻量代理框架",
                    "unique_value": "零依赖部署",
                    "maturity": "beta",
                },
                "cross_reference": {"subject_known": True, "first_seen_at": "2026-01-01"},
            }
        )
        self.assertTrue(any(line.startswith("社区反馈:") for line in hints))
        self.assertTrue(any(line.startswith("生态:") for line in hints))
        self.assertFalse(any(line.startswith("历史:") for line in hints))

        sb = MagicMock()
        tables: dict[str, MagicMock] = {}
        sb.table.side_effect = lambda name: tables.setdefault(name, MagicMock())
        tables["item_enrichments"] = MagicMock()
        tables["item_enrichments"].select.return_value.eq.return_value.in_.return_value.execute.return_value.data = [
            {
                "item_id": "item-1",
                "enrichment_type": "comments",
                "data": {"sentiment": "positive", "comment_count": 12, "core_debate": "好评较多"},
            },
            {
                "item_id": "item-1",
                "enrichment_type": "ecosystem",
                "data": {"maturity": "beta", "ecosystem_position": "核心工具", "competitors": []},
            },
            {
                "item_id": "item-1",
                "enrichment_type": "web_context",
                "data": {"related_articles": [{"title": "Ref", "url": "https://example.com"}], "key_discussions": []},
            },
        ]

        config = PipelineConfig(
            rank_groups=[
                RankGroupConfig(group_name="综合", source_names=["HackerNews"], limit=5, must_include=True, sort_order=1)
            ]
        )
        candidates = [
            {
                "item_id": "item-1",
                "source_name": "HackerNews",
                "content_type": "news",
                "original_url": "https://example.com/1",
                "processed_title": "Item 1",
                "summary": "Summary 1",
                "aha_index": 0.85,
                "extra": {},
            }
        ]

        with patch("stages.rank.today_str", return_value="2026-12-06"), patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""}):
            result = run_rank(sb, config, table_suffix="", candidates=candidates)

        self.assertEqual(result["display_count"], 1)
        self.assertFalse(any("subject" in name for name in tables))
        inserted_rows = tables["display_items"].insert.call_args.args[0]
        enrichment = inserted_rows[0]["extra"]["enrichment"]
        self.assertEqual(enrichment["sentiment"], "positive")
        self.assertEqual(enrichment["maturity"], "beta")
        self.assertEqual(len(enrichment["related_articles"]), 1)
        # Verify processed_items audit update scopes by both item_id and snapshot_date
        eq_calls = [
            call.args
            for call in tables["processed_items"].update.return_value.eq.call_args_list
        ]
        nested_eq_calls = [
            call.args
            for call in tables["processed_items"].update.return_value.eq.return_value.eq.call_args_list
        ]
        self.assertIn(("item_id", "item-1"), eq_calls)
        self.assertIn(("snapshot_date", "2026-12-06"), nested_eq_calls)

    def test_apply_tag_slots_replaces_distinct_non_protected_slots_and_attaches_enrichment(self):
        from pipeline.config_loader import TagSlotConfig
        from stages.rank import _apply_tag_slots, _build_display_row

        def make_item(iid: str, title: str):
            return {
                "item_id": iid,
                "source_name": "HN",
                "content_type": "news",
                "original_url": f"https://example.com/{iid}",
                "processed_title": title,
                "summary": title,
                "aha_index": 0.7,
                "extra": {},
            }

        display_rows = [
            _build_display_row(make_item("keep-1", "Protected"), 1, "2026-12-06"),
            _build_display_row(make_item("drop-1", "Drop 1"), 2, "2026-12-06"),
            _build_display_row(make_item("drop-2", "Drop 2"), 3, "2026-12-06"),
        ]
        all_records = [
            {"item": make_item("keep-1", "Protected"), "ai_score": 95, "tags": []},
            {"item": make_item("drop-1", "Drop 1"), "ai_score": 60, "tags": []},
            {"item": make_item("drop-2", "Drop 2"), "ai_score": 55, "tags": []},
            {"item": make_item("promo-1", "Promo 1"), "ai_score": 80, "tags": ["AI"]},
            {"item": make_item("promo-2", "Promo 2"), "ai_score": 78, "tags": ["AI"]},
        ]
        enrichment_map = {
            "promo-1": {"comments": {"sentiment": "positive", "comment_count": 5}},
        }
        updated = _apply_tag_slots(
            display_rows,
            all_records,
            [TagSlotConfig(tag_name="AI", max_slots=2, min_score=70)],
            "2026-12-06",
            enrichment_map=enrichment_map,
            protected_ids={"keep-1"},
        )
        ids = [r["processed_item_id"] for r in updated]
        self.assertEqual(ids[0], "keep-1")
        self.assertIn("promo-1", ids)
        self.assertIn("promo-2", ids)
        self.assertEqual(len(set(ids)), 3)
        promo1_row = next(r for r in updated if r["processed_item_id"] == "promo-1")
        self.assertEqual(promo1_row["extra"]["enrichment"]["sentiment"], "positive")

    def test_table_names_explicit_empty_suffix_ignores_env(self):
        from infra.db import item_enrichments_table, table_names

        with patch.dict("os.environ", {"TABLE_SUFFIX": "_test"}):
            self.assertEqual(table_names("")[0], "raw_items")
            self.assertEqual(item_enrichments_table(""), "item_enrichments")
            self.assertEqual(table_names()[0], "raw_items_test")
            self.assertEqual(item_enrichments_table(), "item_enrichments_test")

    def test_v2ex_discussion_enricher_preloads_body_filters_noise_and_summarizes_with_llm(self):
        from enrichers.v2ex_discussion import V2EXDiscussionEnricher
        from pipeline.config_loader import PromptConfig

        sb = MagicMock()
        content_table = MagicMock()
        content_table.select.return_value.in_.return_value.execute.return_value.data = [
            {
                "item_id": "v2ex-1",
                "raw_body": "【原帖】开源了基于 Rust 和 GPUI 的 B 站桌面客户端，4K 播放仅占 282MB 内存。\n\n【附言 1】补充 macOS DMG 下载包。\n\n【热门讨论】\n@u1: 分母+1",
            }
        ]
        sb.table.side_effect = lambda name: content_table if name == "items_content_test" else MagicMock()

        prompt_cfg = PromptConfig(
            name="enrich_v2ex_discussion",
            stage="enrich",
            template="{original_title}\n{processed_title}\n{node}\n{author}\n{reply_count}\n{post_content}\n{replies_text}",
            model="deepseek-flash",
            model_base_url="https://api.deepseek.com",
            temperature=0.4,
            max_retries=2,
            request_interval=0.0,
            version=1,
        )
        config = PipelineConfig(prompts={"enrich_v2ex_discussion": prompt_cfg})
        item = {
            "item_id": "v2ex-1",
            "source_name": "V2EX",
            "content_type": "v2ex_hot",
            "original_url": "https://www.v2ex.com/t/1265458",
            "raw_title": "用 Rust、GPUI 写了一个 B 站桌面客户端",
            "processed_title": "Rust+GPUI 打造轻量 B 站客户端",
            "author": "wenmou",
            "raw_metrics": {"replies": 54, "clicks": 5861},
            "extra": {
                "node": "程序员",
                "top_comments": [
                    {"author": "spam1", "text": "分母+1", "thanked": 0},
                    {"author": "spam2", "text": "参与一下", "thanked": 0},
                    {"author": "dev1", "text": "4K 播放 CPU 只有 15%，比官方客户端省很多内存，建议试试 gpui-kit。", "thanked": 3},
                ],
            },
        }

        enricher = V2EXDiscussionEnricher(sb, config, api_key="test-key", table_suffix="_test")
        self.assertTrue(enricher.applies_to(item))
        enricher.preload([item], "2026-12-20")

        fake_llm_resp = {
            "post_summary": "楼主开源了基于 Rust 和 GPUI 的第三方 B 站桌面客户端，支持 4K 播放且仅占 282MB 内存，附言补充了 macOS 安装包。",
            "post_highlights": ["Rust + GPUI 构建，4K 播放内存 282MB", "附言补充 macOS DMG 下载包"],
            "discussion_summary": "评论区整体认可客户端的轻量化性能，并有开发者建议结合 gpui-kit 完善组件。",
            "reply_highlights": [{"author": "@dev1", "point": "实测 4K CPU 占用仅 15%，推荐关注 gpui-kit。"}],
            "sentiment": "positive",
            "core_debate": "社区认可轻量化体验，关注移动端和生态完善。",
            "key_resources": [
                {"name": "GiliGili", "url": "https://github.com/demo/giligili", "note": "开源项目主页"},
                {"name": "V2EX原帖", "url": "https://www.v2ex.com/t/1265458", "note": "应过滤站内链接"},
            ],
        }
        with patch("enrichers.v2ex_discussion.call_llm", return_value=fake_llm_resp) as mock_llm:
            result = enricher.run(item)

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.enrichment_type, "v2ex_digest")
        prompt_sent = mock_llm.call_args.args[0]
        self.assertIn("282MB 内存", prompt_sent)
        self.assertIn("【附言 1】补充 macOS DMG 下载包。", prompt_sent)
        self.assertNotIn("分母+1", prompt_sent)
        self.assertEqual(result.data["post_content"], "开源了基于 Rust 和 GPUI 的 B 站桌面客户端，4K 播放仅占 282MB 内存。")
        self.assertEqual(result.data["subtles"], ["补充 macOS DMG 下载包。"])
        self.assertEqual(result.data["reply_highlights"][0]["author"], "dev1")
        self.assertEqual(result.data["key_resources"][0]["url"], "https://github.com/demo/giligili")
        self.assertEqual(result.data["key_resources"][1]["url"], "")

    def test_rank_attaches_v2ex_digest_and_formats_hint(self):
        from stages.rank import _attach_enrichment

        hints = _format_enrichment_hint(
            {
                "v2ex_digest": {
                    "post_summary": "楼主分享 64G Mac 本地部署 35B 模型经验",
                    "core_debate": "讨论集中在内存带宽和电费权衡",
                }
            }
        )
        self.assertTrue(any(line.startswith("V2EX 讨论:") for line in hints))

        row = {"processed_item_id": "v2ex-1", "extra": {}}
        _attach_enrichment(
            row,
            {
                "v2ex-1": {
                    "v2ex_digest": {
                        "original_title": "大家跑本地模型吗？",
                        "post_summary": "原帖总结",
                        "discussion_summary": "讨论总结",
                        "reply_highlights": [{"author": "ahdw", "point": "M1 Max 实测 50-60t/s"}],
                    }
                }
            },
        )
        self.assertEqual(row["extra"]["enrichment"]["v2ex_digest"]["post_summary"], "原帖总结")
        self.assertEqual(row["extra"]["enrichment"]["v2ex_digest"]["reply_highlights"][0]["author"], "ahdw")

    def test_community_boost_rewards_relevant_v2ex_and_skips_watercooler(self):
        from stages.rank import _calibrate_record_score

        config = PipelineConfig()
        enrichment_map = {
            "v2ex-tech": {
                "v2ex_digest": {
                    "node": "OpenAI",
                    "reply_count": 42,
                    "analyzed_reply_count": 12,
                    "core_debate": "API 中转站偷换模型的检测手段",
                }
            },
            "v2ex-emotion": {
                "v2ex_digest": {
                    "node": "情感问题",
                    "reply_count": 276,
                    "analyzed_reply_count": 14,
                    "core_debate": "感情纠纷讨论",
                }
            },
            "reddit-llm": {
                "comments": {
                    "comment_count": 38,
                    "core_debate": "量化后吞吐翻倍且精度损失可控",
                }
            },
        }

        tech_rec = {
            "item": {
                "item_id": "v2ex-tech",
                "source_name": "V2EX",
                "content_type": "v2ex_hot",
                "original_url": "https://www.v2ex.com/t/1267722",
                "raw_metrics": {"replies": 42},
            },
            "ai_score": 55,
            "ai_detail": {"actionability": 22, "tech_depth": 10, "impact": 6, "scarcity": 9, "audience_fit": 8},
        }
        _calibrate_record_score(tech_rec, enrichment_map, config)
        self.assertEqual(tech_rec["ai_score"], 70.0)
        self.assertEqual(tech_rec["ai_detail"]["base_score"], 55.0)
        self.assertEqual(tech_rec["ai_detail"]["community_boost"], 15.0)

        watercooler_rec = {
            "item": {
                "item_id": "v2ex-emotion",
                "source_name": "V2EX",
                "content_type": "v2ex_hot",
                "original_url": "https://www.v2ex.com/t/1267000",
                "raw_metrics": {"replies": 276},
            },
            "ai_score": 32,
            "ai_detail": {"actionability": 10, "tech_depth": 4, "impact": 3, "scarcity": 5, "audience_fit": 5},
        }
        _calibrate_record_score(watercooler_rec, enrichment_map, config)
        self.assertEqual(watercooler_rec["ai_score"], 32)
        self.assertNotIn("community_boost", watercooler_rec["ai_detail"])

        low_fit_rec = {
            "item": {
                "item_id": "v2ex-life",
                "source_name": "V2EX",
                "content_type": "v2ex_hot",
                "original_url": "https://www.v2ex.com/t/1267752",
                "raw_metrics": {"replies": 34},
            },
            "ai_score": 16,
            "ai_detail": {"actionability": 8, "tech_depth": 0, "impact": 2, "scarcity": 3, "audience_fit": 1},
        }
        _calibrate_record_score(low_fit_rec, enrichment_map, config)
        self.assertEqual(low_fit_rec["ai_score"], 16)
        self.assertNotIn("community_boost", low_fit_rec["ai_detail"])

        reddit_rec = {
            "item": {
                "item_id": "reddit-llm",
                "source_name": "Reddit r/LocalLLaMA",
                "content_type": "reddit",
                "original_url": "https://www.reddit.com/r/LocalLLaMA/comments/abc",
                "raw_metrics": {"comments": 38},
            },
            "ai_score": 58,
            "ai_detail": {"actionability": 20, "tech_depth": 16, "impact": 7, "scarcity": 7, "audience_fit": 8},
        }
        _calibrate_record_score(reddit_rec, enrichment_map, config)
        self.assertEqual(reddit_rec["ai_score"], 65.0)
        self.assertEqual(reddit_rec["ai_detail"]["community_boost"], 7.0)

    def test_saas_repo_boost_rewards_high_score_commercializable_repos_only(self):
        from stages.rank import _calibrate_record_score

        config = PipelineConfig()
        enrichment_map = {
            "repo-saas": {
                "ecosystem": {
                    "repo_full_name": "acme/mcp-cloud-gateway",
                    "ecosystem_position": "自托管多租户 MCP 网关与 Agent 可观测平台",
                    "unique_value": "集成权限审批、计费限流与追踪护栏",
                    "maturity": "production",
                }
            },
            "repo-toy": {
                "ecosystem": {
                    "repo_full_name": "demo/microgpt-blood",
                    "ecosystem_position": "教学级微型 GPT 训练示例",
                    "maturity": "experimental",
                }
            },
            "repo-ui": {
                "ecosystem": {
                    "repo_full_name": "meta/astryx",
                    "ecosystem_position": "React/StyleX 设计系统组件库",
                    "maturity": "beta",
                }
            },
        }

        saas_rec = {
            "item": {
                "item_id": "repo-saas",
                "source_name": "GitHub Trending",
                "content_type": "repo",
                "original_url": "https://github.com/acme/mcp-cloud-gateway",
                "processed_title": "开源自托管 MCP 网关与 Agent 可观测平台",
                "summary": "支持多租户权限审批、调用追踪与护栏控制",
                "raw_metrics": {"stars": 6200, "forks": 410},
                "extra": {"topics": ["self-hosted", "mcp-gateway", "ai-observability", "guardrails"]},
            },
            "ai_score": 66,
            "ai_detail": {"actionability": 24, "tech_depth": 18, "impact": 10, "scarcity": 5, "audience_fit": 9},
        }
        _calibrate_record_score(saas_rec, enrichment_map, config)
        self.assertEqual(saas_rec["ai_score"], 78.0)
        self.assertEqual(saas_rec["ai_detail"]["saas_repo_boost"], 12.0)
        self.assertIn("api_gateway_sandbox_infra", saas_rec["ai_detail"]["saas_signals"])

        toy_rec = {
            "item": {
                "item_id": "repo-toy",
                "source_name": "GitHub Search",
                "content_type": "repo",
                "original_url": "https://github.com/demo/microgpt-blood",
                "processed_title": "纯血版微型GPT训练框架开源",
                "summary": "单文件零依赖实现教学级 GPT",
                "raw_metrics": {"stars": 120, "forks": 12},
                "extra": {"topics": ["microgpt", "llm"]},
            },
            "ai_score": 60,
            "ai_detail": {"actionability": 20, "tech_depth": 20, "impact": 6, "scarcity": 6, "audience_fit": 8},
        }
        _calibrate_record_score(toy_rec, enrichment_map, config)
        self.assertEqual(toy_rec["ai_score"], 60)
        self.assertNotIn("saas_repo_boost", toy_rec["ai_detail"])

        ui_rec = {
            "item": {
                "item_id": "repo-ui",
                "source_name": "GitHub Trending",
                "content_type": "repo",
                "original_url": "https://github.com/meta/astryx",
                "processed_title": "Meta开源设计系统Astryx",
                "summary": "基于 StyleX 的设计系统",
                "raw_metrics": {"stars": 37000, "forks": 1200},
                "extra": {"topics": ["design-system", "stylex"]},
            },
            "ai_score": 66,
            "ai_detail": {"actionability": 21, "tech_depth": 16, "impact": 12, "scarcity": 9, "audience_fit": 8},
        }
        _calibrate_record_score(ui_rec, enrichment_map, config)
        self.assertEqual(ui_rec["ai_score"], 66)

        clone_rec = {
            "item": {
                "item_id": "repo-clone",
                "source_name": "GitHub Search",
                "content_type": "repo",
                "original_url": "https://github.com/fakeuser/portkey-ai",
                "processed_title": "Portkey AI 开源 LLM 网关 Windows 版",
                "summary": "自托管多模型网关",
                "raw_metrics": {"stars": 360, "forks": 0},
                "extra": {"topics": ["self-hosted", "ai-gateway"]},
            },
            "ai_score": 62,
            "ai_detail": {"actionability": 18, "tech_depth": 14, "impact": 10, "scarcity": 10, "audience_fit": 10},
        }
        _calibrate_record_score(clone_rec, enrichment_map, config)
        self.assertEqual(clone_rec["ai_score"], 62)

        low_score_repo = {
            "item": {
                "item_id": "repo-low",
                "source_name": "GitHub Search",
                "content_type": "repo",
                "original_url": "https://github.com/acme/low-gateway",
                "processed_title": "简易网关脚本",
                "summary": "自托管网关",
                "raw_metrics": {"stars": 110, "forks": 8},
                "extra": {"topics": ["self-hosted", "ai-gateway"]},
            },
            "ai_score": 48,
            "ai_detail": {"actionability": 16, "tech_depth": 12, "impact": 6, "scarcity": 6, "audience_fit": 8},
        }
        _calibrate_record_score(low_score_repo, enrichment_map, config)
        self.assertEqual(low_score_repo["ai_score"], 48)

    @patch("stages.rank.today_str", return_value="2026-12-27")
    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "fixture"})
    def test_run_rank_orders_globally_by_calibrated_score_across_groups(self, *_):
        from pipeline.config_loader import PromptConfig, TagSlotConfig

        sb = MagicMock()
        tables: dict[str, MagicMock] = {}
        sb.table.side_effect = lambda name: tables.setdefault(name, MagicMock())
        tables["item_enrichments"] = MagicMock()
        tables["item_enrichments"].select.return_value.eq.return_value.in_.return_value.execute.return_value.data = [
            {
                "item_id": "gh-saas",
                "enrichment_type": "ecosystem",
                "data": {
                    "ecosystem_position": "文档解析与OCR基础设施",
                    "unique_value": "将PDF转为RAG可用JSON",
                    "maturity": "production",
                },
            },
            {
                "item_id": "v2-hot",
                "enrichment_type": "v2ex_digest",
                "data": {"node": "程序员", "reply_count": 52, "analyzed_reply_count": 15, "core_debate": "实测对比"},
            },
        ]

        cfg = PipelineConfig(
            prompts={
                "rank_candidate": PromptConfig("rank_candidate", "rank", "{candidate_text}", "deepseek-flash", "https://api.deepseek.com", 0.1, 1, 0.0, 1)
            },
            rank_groups=[
                RankGroupConfig("开源项目", ["GitHub Trending"], 2, False, 20),
                RankGroupConfig("技术社区", ["HackerNews"], 1, False, 30),
                RankGroupConfig("国内社区", ["V2EX"], 2, False, 90),
            ],
            tag_slots=[TagSlotConfig("macro", 1, 45)],
        )
        candidates = [
            {
                "item_id": "gh-plain",
                "source_name": "GitHub Trending",
                "content_type": "repo",
                "original_url": "https://github.com/acme/plain-lib",
                "processed_title": "普通本地推理小工具",
                "summary": "无云端形态",
                "aha_index": 0.7,
                "raw_metrics": {"stars": 500, "forks": 40},
                "extra": {},
            },
            {
                "item_id": "gh-saas",
                "source_name": "GitHub Trending",
                "content_type": "repo",
                "original_url": "https://github.com/opendatalab/MinerU",
                "processed_title": "MinerU：把复杂文档转成AI可读格式",
                "summary": "自托管 PDF OCR 与文档解析服务",
                "aha_index": 0.75,
                "raw_metrics": {"stars": 86000, "forks": 5200},
                "extra": {"topics": ["ocr", "pdf-parser", "self-hosted"]},
            },
            {
                "item_id": "hn-low",
                "source_name": "HackerNews",
                "content_type": "article",
                "original_url": "https://example.com/hn-low",
                "processed_title": "普通 HN 文章",
                "summary": "一般动态",
                "aha_index": 0.5,
                "extra": {},
            },
            {
                "item_id": "hn-macro",
                "source_name": "HackerNews",
                "content_type": "article",
                "original_url": "https://example.com/hn-macro",
                "processed_title": "机器流量激增八倍",
                "summary": "宏观观察",
                "aha_index": 0.55,
                "extra": {},
            },
            {
                "item_id": "v2-hot",
                "source_name": "V2EX",
                "content_type": "v2ex_hot",
                "original_url": "https://www.v2ex.com/t/1267722",
                "processed_title": "中转站偷换模型，如何自保？",
                "summary": "开发者实测验证方案",
                "aha_index": 0.55,
                "raw_metrics": {"replies": 52},
                "extra": {"node": "程序员"},
            },
            {
                "item_id": "v2-noise",
                "source_name": "V2EX",
                "content_type": "v2ex_hot",
                "original_url": "https://www.v2ex.com/t/1267752",
                "processed_title": "少儿保险配置方案",
                "summary": "生活讨论",
                "aha_index": 0.45,
                "raw_metrics": {"replies": 34},
                "extra": {"node": "生活"},
            },
        ]

        llm_scores = {
            "gh-plain": (69, {"actionability": 22, "tech_depth": 20, "impact": 10, "scarcity": 9, "audience_fit": 8}, []),
            "gh-saas": (68, {"actionability": 24, "tech_depth": 19, "impact": 11, "scarcity": 5, "audience_fit": 9}, []),
            "hn-low": (48, {"actionability": 14, "tech_depth": 10, "impact": 8, "scarcity": 8, "audience_fit": 8}, []),
            "hn-macro": (46, {"actionability": 12, "tech_depth": 8, "impact": 10, "scarcity": 8, "audience_fit": 8}, ["macro"]),
            "v2-hot": (56, {"actionability": 22, "tech_depth": 11, "impact": 6, "scarcity": 9, "audience_fit": 8}, []),
            "v2-noise": (18, {"actionability": 8, "tech_depth": 0, "impact": 2, "scarcity": 3, "audience_fit": 1}, []),
        }

        def fake_batch_score(batch, *_args, **_kwargs):
            out = []
            for item in batch:
                sc, det, tgs = llm_scores[item["item_id"]]
                out.append({"item": item, "ai_score": sc, "ai_detail": dict(det), "tags": list(tgs), "comment": "", "selected": False})
            return out

        with patch("stages.rank._score_batch_with_llm", side_effect=fake_batch_score):
            stats = run_rank(sb, cfg, candidates=candidates)

        # v2-noise (18 < 38) is filtered by min_ai_score; macro slot replaces hn-low (48), NOT v2-hot (71)!
        self.assertEqual(stats["display_count"], 4)
        rows = tables["display_items"].insert.call_args.args[0]
        ordered_ids = [r["processed_item_id"] for r in rows]
        # Expected calibrated scores: gh-saas=77 (68+9), v2-hot=71 (56+15), gh-plain=69, hn-macro=46
        self.assertEqual(ordered_ids, ["gh-saas", "v2-hot", "gh-plain", "hn-macro"])
        self.assertEqual([r["rank"] for r in rows], [1, 2, 3, 4])


if __name__ == "__main__":
    unittest.main()
