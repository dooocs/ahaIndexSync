import unittest
from unittest.mock import MagicMock, patch

from enrichers.registry import list_enrichers
from pipeline.config_loader import PipelineConfig, RankGroupConfig
from stages.enrich import run_enrich
from stages.rank import _format_enrichment_hint, run_rank


class EnrichAndRankTests(unittest.TestCase):
    def test_registry_keeps_only_active_enrichers(self):
        names = [cls.name for cls in list_enrichers()]
        self.assertEqual(names, ["hn_comments", "v2ex_discussion", "github_ecosystem", "web_search"])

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


if __name__ == "__main__":
    unittest.main()
