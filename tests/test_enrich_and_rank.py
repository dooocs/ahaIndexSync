import unittest
from unittest.mock import MagicMock, patch

from enrichers.registry import list_enrichers
from pipeline.config_loader import PipelineConfig, RankGroupConfig
from stages.enrich import run_enrich
from stages.rank import _format_enrichment_hint, run_rank


class EnrichAndRankTests(unittest.TestCase):
    def test_registry_keeps_only_active_enrichers(self):
        names = [cls.name for cls in list_enrichers()]
        self.assertEqual(names, ["hn_comments", "github_ecosystem", "web_search"])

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


if __name__ == "__main__":
    unittest.main()
