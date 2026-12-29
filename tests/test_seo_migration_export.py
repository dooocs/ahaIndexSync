import json
import tempfile
import unittest
from pathlib import Path

from pipeline import seo_migration_export as mod


class SeoMigrationExportTest(unittest.TestCase):
    def test_normalize_non_article_path(self):
        self.assertEqual(mod.normalize_non_article_path("https://www.amazingindex.com/daily/2026-12-01/"), "/daily/2026-12-01")
        self.assertEqual(mod.normalize_non_article_path("https://amazingindex.com/daily/index.html"), "/daily")
        self.assertEqual(mod.normalize_non_article_path("https://www.amazingindex.com/"), "/")
        self.assertIsNone(mod.normalize_non_article_path("https://other.example.com/daily/2026-12-01"))

    def test_fetch_page_window_merges_article_aliases_and_tracks_daily(self):
        def fake_query(body):
            return {
                "rows": [
                    {"keys": ["https://www.amazingindex.com/article/abc123"], "clicks": 10, "impressions": 100, "position": 3.0},
                    {"keys": ["https://amazingindex.com/article/abc123/index.html"], "clicks": 5, "impressions": 100, "position": 5.0},
                    {"keys": ["https://www.amazingindex.com/daily/2026-12-01/"], "clicks": 4, "impressions": 80, "position": 6.0},
                    {"keys": ["https://www.amazingindex.com/deals"], "clicks": 12, "impressions": 200, "position": 2.0},
                ]
            }

        res = mod.fetch_page_window(fake_query, "2026-09-01", "2026-12-01")
        self.assertEqual(res["articles"]["abc123"]["clicks"], 15)
        self.assertEqual(res["articles"]["abc123"]["impressions"], 200)
        self.assertEqual(res["articles"]["abc123"]["position"], 4.0)
        self.assertEqual(res["daily_totals"]["clicks"], 4)
        self.assertEqual(res["non_articles"]["/deals"]["clicks"], 12)

    def test_select_candidates_unions_90d_long_and_high_impressions(self):
        w30 = {"a": {"clicks": 20, "impressions": 100, "ctr": 0.2, "position": 2.0}}
        w90 = {
            "a": {"clicks": 50, "impressions": 500, "ctr": 0.1, "position": 2.0},
            "c": {"clicks": 0, "impressions": 400, "ctr": 0.0, "position": 12.0},
        }
        wlong = {
            "a": {"clicks": 60, "impressions": 600, "ctr": 0.1, "position": 2.0},
            "b": {"clicks": 80, "impressions": 900, "ctr": 0.08, "position": 4.0},
            "c": {"clicks": 0, "impressions": 400, "ctr": 0.0, "position": 12.0},
        }
        selected, reasons = mod.select_candidates(w30, w90, wlong, top_n=1, top_long_n=2, high_impr_n=2)
        self.assertEqual(selected, ["a", "b", "c"])
        self.assertIn("top_1_clicks_90d", reasons["a"])
        self.assertIn(f"top_2_clicks_{mod.LONG_WINDOW_DAYS}d", reasons["b"])
        self.assertIn("top_2_impressions_90d", reasons["c"])

    def test_assemble_and_write_outputs(self):
        windows = {
            "30d": {"articles": {"p1": {"clicks": 10, "impressions": 100, "ctr": 0.1, "position": 3.0}}, "non_articles": {}, "daily_totals": {"clicks": 1, "impressions": 10, "ctr": 0.1, "position": 5.0}},
            "90d": {"articles": {"p1": {"clicks": 30, "impressions": 300, "ctr": 0.1, "position": 3.0}}, "non_articles": {"/deals": {"clicks": 5, "impressions": 50, "ctr": 0.1, "position": 4.0}}, "daily_totals": {"clicks": 3, "impressions": 30, "ctr": 0.1, "position": 5.0}},
            f"{mod.LONG_WINDOW_DAYS}d": {"articles": {"p1": {"clicks": 40, "impressions": 400, "ctr": 0.1, "position": 3.0}}, "non_articles": {}, "daily_totals": {"clicks": 5, "impressions": 50, "ctr": 0.1, "position": 5.0}},
        }
        site_totals = {k: {"days": 30, "clicks": 100, "impressions": 1000, "ctr": 0.1, "position": 4.0} for k in windows}
        report = mod.assemble_report(
            windows=windows,
            site_totals=site_totals,
            candidates=["p1"],
            reasons={"p1": ["top_200_clicks_90d"]},
            queries_90d={"p1": [{"query": "test query", "clicks": 12, "impressions": 80, "ctr": 0.15, "position": 2.1}]},
            queries_long={},
            ga4_map={"p1": {"views_90d": 55, "engaged_sessions_90d": 40}},
            ga4_meta={"enabled": True, "row_count": 1},
            sitemaps={"article_ids": {"p1"}, "daily_paths": {"/daily/2026-12-01"}, "blog_paths": set(), "counts": {"live_articles": 1, "live_dailies": 1, "live_blogs": 0}},
            db_ctx={
                "display": {"p1": [{"processed_item_id": "p1", "snapshot_date": "2026-12-01", "processed_title": "测试文章", "summary": "摘要", "category": "AI", "tags": ["t1"], "keywords": ["k1"], "source_name": "HN", "original_url": "https://example.com"}]},
                "processed": {"p1": [{"item_id": "p1", "snapshot_date": "2026-12-01", "raw_title": "Test Article"}]},
                "content": {"p1": {"enriched_source": "jina", "raw_body": "raw", "enriched_body": "body"}},
                "enrichments": {"p1": []},
                "events": {"p1": {"site_clicks_90d": 7, "original_clicks_90d": 2}},
            },
            date_ranges={"30d": ["2026-11-22", "2026-12-21"], "90d": ["2026-09-23", "2026-12-21"], f"{mod.LONG_WINDOW_DAYS}d": ["2025-09-28", "2026-12-21"]},
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            mod.write_outputs(report, out)
            parsed = json.loads((out / "gsc-top-articles.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed["candidate_count"], 1)
            self.assertEqual(parsed["candidates"][0]["article"]["processed_title"], "测试文章")
            self.assertIn("测试文章", (out / "gsc-top-articles.csv").read_text(encoding="utf-8-sig"))
            self.assertIn("Top 100", (out / "summary.md").read_text(encoding="utf-8"))

    def test_fetch_live_sitemaps_supports_flat_urlset(self):
        class FakeResp:
            def __init__(self, body: str):
                self.status_code = 200
                self.content = body.encode("utf-8")

        class FakeSession:
            def get(self, url, timeout=35, allow_redirects=False):
                xml = """<?xml version="1.0" encoding="UTF-8"?>
                <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
                  <url><loc>https://www.amazingindex.com/</loc></url>
                  <url><loc>https://www.amazingindex.com/article/p123</loc></url>
                  <url><loc>https://www.amazingindex.com/blog</loc></url>
                  <url><loc>https://www.amazingindex.com/blog/2026/us-apple-gift-card-guide</loc></url>
                  <url><loc>https://www.amazingindex.com/deals</loc></url>
                </urlset>"""
                return FakeResp(xml)

        res = mod.fetch_live_sitemaps(FakeSession())
        self.assertEqual(res["article_ids"], {"p123"})
        self.assertEqual(res["counts"], {"live_articles": 1, "live_dailies": 0, "live_blogs": 2})

    def test_aggregate_ga4_engagement_and_first_party_daily(self):
        ga = mod.aggregate_ga4_engagement(
            site_rows=[
                {
                    "dimensionValues": [{"value": "20261225"}],
                    "metricValues": [
                        {"value": "100"},
                        {"value": "95"},
                        {"value": "60"},
                        {"value": "120"},
                        {"value": "66"},
                        {"value": "180"},
                        {"value": "2850.5"},
                    ],
                }
            ],
            event_rows=[
                {
                    "dimensionValues": [{"value": "20261225"}, {"value": "ai_visible_15s"}],
                    "metricValues": [{"value": "40"}, {"value": "42"}],
                }
            ],
            event_path_rows=[
                {
                    "dimensionValues": [{"value": "20261225"}, {"value": "ai_visible_15s"}, {"value": "/"}],
                    "metricValues": [{"value": "18"}, {"value": "19"}],
                },
                {
                    "dimensionValues": [
                        {"value": "20261225"},
                        {"value": "ai_visible_15s"},
                        {"value": "/blog/2026/us-apple-gift-card-guide"},
                    ],
                    "metricValues": [{"value": "15"}, {"value": "15"}],
                },
            ],
            channel_rows=[
                {
                    "dimensionValues": [{"value": "20261225"}, {"value": "Organic Search"}],
                    "metricValues": [
                        {"value": "50"},
                        {"value": "60"},
                        {"value": "45"},
                        {"value": "80"},
                        {"value": "1800"},
                    ],
                }
            ],
            time_zone="Asia/Shanghai",
        )
        self.assertTrue(ga["enabled"])
        self.assertEqual(ga["daily_timeline"][0]["visible_15s_user_rate"], 0.4)
        self.assertEqual(ga["exact_routes_daily"]["/"]["20261225"]["ai_visible_15s"]["users"], 18)
        self.assertEqual(ga["sections"]["blog"] if "sections" in ga else ga["daily_timeline"][0]["sections"]["blog"]["ai_visible_15s"]["events"], 15)

        fp = mod.aggregate_first_party_daily(
            site_event_rows=[
                {
                    "created_at": "2026-12-25T02:00:00Z",
                    "event_type": "page_view",
                    "uid": "u1",
                    "session_id": "s1",
                    "path": "/",
                    "referrer": "https://www.google.com/",
                    "utm_source": None,
                },
                {
                    "created_at": "2026-12-25T02:00:25Z",
                    "event_type": "page_view",
                    "uid": "u1",
                    "session_id": "s1",
                    "path": "/deals",
                    "referrer": "https://www.amazingindex.com/",
                    "utm_source": None,
                },
            ],
            user_event_rows=[
                {
                    "created_at": "2026-12-25T02:00:08Z",
                    "event_type": "impression",
                    "user_id": "u1",
                    "item_id": "p1",
                },
                {
                    "created_at": "2026-12-25T02:00:10Z",
                    "event_type": "click_original",
                    "user_id": "u1",
                    "item_id": "p1",
                },
            ],
        )
        self.assertEqual(len(fp["daily"]), 1)
        day0 = fp["daily"][0]
        self.assertEqual(day0["date"], "2026-12-25")
        self.assertEqual(day0["unique_visitors"], 1)
        self.assertEqual(day0["multi_page_sessions"], 1)
        self.assertEqual(day0["multi_event_span_15s_visitors"], 1)
        self.assertEqual(day0["home_visitors_with_5s_card_impression"], 1)
        self.assertEqual(day0["home_visitors_with_click_original"], 1)
        self.assertEqual(day0["by_referrer"]["google"], 1)


if __name__ == "__main__":
    unittest.main()
