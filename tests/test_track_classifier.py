import unittest

from stages.track_classifier import (
    classify_item,
    classify_observations,
    heuristic_classify_item,
    load_taxonomy,
    recall_candidate_tracks,
    validate_classification,
    validate_taxonomy,
)


class TrackClassifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.taxonomy = load_taxonomy()

    def test_canonical_taxonomy_is_valid_and_within_30_to_50_range(self):
        ok, detail = validate_taxonomy(self.taxonomy)
        self.assertTrue(ok, detail)
        tracks = self.taxonomy["tracks"]
        self.assertGreaterEqual(len(tracks), 30)
        self.assertLessEqual(len(tracks), 50)
        ids = {t["id"] for t in tracks}
        self.assertIn("notes-pkm", ids)
        self.assertIn("daily-digest-newsletter", ids)
        self.assertIn("personal-finance-billing", ids)

    def test_keyword_recall_ranks_notes_and_daily_digest(self):
        note_item = {
            "title": "Blinko — open-source self-hosted AI note-taking app",
            "content": "Capture fleeting thoughts with markdown notes and RAG search.",
            "sub_source_type": "github",
        }
        hits = recall_candidate_tracks(note_item, self.taxonomy)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["track_id"], "notes-pkm")

        digest_item = {
            "title": "TrendRadar — 多平台热榜聚合与 AI 简报日报推送",
            "content": "支持 RSS 订阅、每日早报自动推送微信飞书。",
            "sub_source_type": "github",
        }
        digest_hits = recall_candidate_tracks(digest_item, self.taxonomy)
        self.assertTrue(digest_hits)
        self.assertEqual(digest_hits[0]["track_id"], "daily-digest-newsletter")

    def test_validate_classification_enforces_strict_contracts(self):
        item = {
            "title": "Folo — AI RSS Reader and Daily Digest",
            "content": "Follow blogs, newsletters, and get a daily digest.",
        }
        valid_payload = {
            "is_product_or_idea": True,
            "in_taxonomy": True,
            "primary_track": "daily-digest-newsletter",
            "secondary_tracks": ["read-later-bookmarks", "daily-digest-newsletter"],
            "confidence": 0.91,
            "market_scope": "both",
            "product_name": "Folo",
            "evidence_quote": "AI RSS Reader and Daily Digest",
            "reason": "RSS 阅读器与每日 AI 摘要。",
        }
        ok, err, norm = validate_classification(valid_payload, item, self.taxonomy)
        self.assertTrue(ok, err)
        self.assertEqual(norm["primary_track"], "daily-digest-newsletter")
        self.assertEqual(norm["secondary_tracks"], ["read-later-bookmarks"])

        # Non-product marked in_taxonomy must fail
        bad1 = {**valid_payload, "is_product_or_idea": False}
        ok1, err1, _ = validate_classification(bad1, item, self.taxonomy)
        self.assertFalse(ok1)
        self.assertEqual(err1, "non_product_marked_in_taxonomy")

        # Low confidence in_taxonomy must fail
        bad2 = {**valid_payload, "confidence": 0.3}
        ok2, err2, _ = validate_classification(bad2, item, self.taxonomy)
        self.assertFalse(ok2)
        self.assertTrue(err2.startswith("confidence_below_threshold:"))

        # Out of taxonomy with lingering primary_track must fail
        bad3 = {**valid_payload, "in_taxonomy": False}
        ok3, err3, _ = validate_classification(bad3, item, self.taxonomy)
        self.assertFalse(ok3)
        self.assertTrue(err3.startswith("unexpected_primary_track:"))

    def test_classify_item_llm_accepts_valid_json_and_falls_back_on_hallucination(self):
        item = {
            "id": "11111111111111111111111111111111",
            "sub_source_type": "product_hunt",
            "item_type": "product",
            "title": "DailyBrief — AI morning brief for developers",
            "url": "https://dailybrief.example.com",
            "content": "Receive a curated daily digest of Hacker News and GitHub.",
        }

        def good_llm(_sys, _usr):
            return (
                {
                    "is_product_or_idea": True,
                    "in_taxonomy": True,
                    "primary_track": "daily-digest-newsletter",
                    "secondary_tracks": [],
                    "unmatched_topic": None,
                    "product_name": "DailyBrief",
                    "confidence": 0.94,
                    "market_scope": "global",
                    "evidence_quote": "curated daily digest",
                    "reason": "面向开发者的每日精选简报产品。",
                },
                "deepseek-flash",
            )

        res = classify_item(item, self.taxonomy, use_llm=True, llm_fn=good_llm)
        self.assertEqual(res["method"], "llm")
        self.assertEqual(res["model"], "deepseek-flash")
        self.assertTrue(res["in_taxonomy"])
        self.assertEqual(res["primary_track"], "daily-digest-newsletter")

        def hallucinating_llm(_sys, _usr):
            return (
                {
                    "is_product_or_idea": True,
                    "in_taxonomy": True,
                    "primary_track": "non-existent-track",
                    "secondary_tracks": [],
                    "confidence": 0.99,
                    "market_scope": "global",
                    "evidence_quote": "curated daily digest",
                    "reason": "invented track",
                },
                "deepseek-flash",
            )

        res_fb = classify_item(item, self.taxonomy, use_llm=True, llm_fn=hallucinating_llm)
        self.assertEqual(res_fb["method"], "heuristic_fallback")
        self.assertTrue(res_fb["fallback_reason"].startswith("unknown_primary_track:"))
        self.assertEqual(res_fb["primary_track"], "daily-digest-newsletter")

    def test_classify_observations_preserves_order_and_handles_batch(self):
        batch = [
            {
                "id": "a" * 32,
                "snapshot_date": "2026-12-24",
                "sub_source_type": "github",
                "item_type": "repo",
                "title": "Memos — self-hosted note-taking app",
                "url": "https://github.com/usememos/memos",
                "content": "Privacy-first note taking timeline.",
            },
            {
                "id": "b" * 32,
                "snapshot_date": "2026-12-24",
                "sub_source_type": "hackernews",
                "item_type": "article",
                "title": "Company announces quarterly earnings and stock price drop",
                "url": "https://example.com/earnings",
                "content": "Quarterly earnings fell short of analyst estimates.",
            },
        ]
        results = classify_observations(batch, self.taxonomy, use_llm=False, max_workers=2)
        self.assertEqual([r["observation_id"] for r in results], ["a" * 32, "b" * 32])
        self.assertTrue(results[0]["in_taxonomy"])
        self.assertEqual(results[0]["primary_track"], "notes-pkm")
        self.assertFalse(results[1]["is_product_or_idea"])
        self.assertFalse(results[1]["in_taxonomy"])

    def test_heuristic_handles_short_english_boundary_without_false_positive(self):
        # 'pkm' should not match inside unrelated substring like 'pkmn'
        item = {
            "sub_source_type": "show_hn",
            "item_type": "product",
            "title": "Show HN: pkmn-sprite-packer for retro GBA ROMs",
            "url": "https://github.com/example/pkmn-sprite-packer",
            "content": "Command line sprite compiler for retro handheld ROM assets.",
        }
        res = heuristic_classify_item(item, self.taxonomy)
        self.assertTrue(res["is_product_or_idea"])
        self.assertNotEqual(res["primary_track"], "notes-pkm")


if __name__ == "__main__":
    unittest.main()
