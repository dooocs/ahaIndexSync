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

        with patch("stages.enrich.today_str", return_value="2026-12-06"), patch.dict("os.environ", {"KIMI_API_KEY": ""}):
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

        with patch("stages.rank.today_str", return_value="2026-12-06"), patch.dict("os.environ", {"KIMI_API_KEY": ""}):
            result = run_rank(sb, config, table_suffix="", candidates=candidates)

        self.assertEqual(result["display_count"], 1)
        self.assertFalse(any("subject" in name for name in tables))
        inserted_rows = tables["display_items"].insert.call_args.args[0]
        enrichment = inserted_rows[0]["extra"]["enrichment"]
        self.assertEqual(enrichment["sentiment"], "positive")
        self.assertEqual(enrichment["maturity"], "beta")
        self.assertEqual(len(enrichment["related_articles"]), 1)


if __name__ == "__main__":
    unittest.main()
