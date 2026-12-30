import unittest

from enrichers._utils import clean_body_for_llm, split_body_and_comments
from stages.content_digest_rules import (
    extract_digest_inputs,
    is_substantive_primary_body,
    is_v2ex_item_dict,
    sanitize_content_digest,
)


class ContentDigestRulesTests(unittest.TestCase):
    def test_split_body_and_comments_separates_octopus_trailing_comments(self):
        raw = "Project README body with architecture details and CLI flags.\n\nTop comments:\n- alice: Works great on Linux.\n- bob: +1"
        body, comments = split_body_and_comments(raw)
        self.assertEqual(body, "Project README body with architecture details and CLI flags.")
        self.assertIn("alice: Works great on Linux.", comments)

    def test_clean_body_for_llm_strips_badges_and_preserves_3500_chars(self):
        badge_wall = (
            '<p align="center"><img src="https://example.com/banner.png" /></p>\n'
            "[![Build](https://img.shields.io/badge/build-passing-green)](https://github.com/a/b)\n"
        ) * 20
        real_prose = "## Architecture\n" + ("Zero-copy ring buffer with io_uring batch submission. " * 40)
        cleaned = clean_body_for_llm(badge_wall + real_prose, max_chars=3500)
        self.assertNotIn("shields.io", cleaned)
        self.assertNotIn("<img", cleaned)
        self.assertIn("## Architecture", cleaned)
        self.assertIn("io_uring batch submission", cleaned)
        self.assertLessEqual(len(cleaned), 3500)

    def test_extract_digest_inputs_combines_body_and_filters_water_comments(self):
        item = {
            "raw_title": "Show HN: Local SQLite Sync Engine",
            "processed_title": "开源本地 SQLite 增量同步引擎",
            "source_name": "HackerNews",
            "content_type": "repo",
            "extra": {
                "top_comments": [
                    {"author": "water", "points": 1, "text": "+1"},
                    {"author": "db_hacker", "points": 42, "text": "<p>Tested CRDT merge latency: 1.8ms per 1k rows on M3.</p>"},
                ]
            },
        }
        raw_body = (
            "Local SQLite Sync Engine uses hybrid logical clocks and page-level WAL diffing "
            "to synchronize embedded databases over WebSockets without central lock contention."
        )
        inputs = extract_digest_inputs(item, raw_body)
        self.assertTrue(inputs["has_substantive_body"])
        self.assertTrue(inputs["has_comments"])
        self.assertEqual(inputs["body_status"], "full_or_excerpt")
        self.assertNotIn("@water", inputs["comments_text"])
        self.assertIn("@db_hacker", inputs["comments_text"])
        self.assertIn("1.8ms per 1k rows", inputs["comments_text"])

    def test_is_v2ex_item_dict_excludes_v2ex_but_keeps_linuxdo_and_hn(self):
        self.assertTrue(is_v2ex_item_dict({"source_name": "V2EX", "content_type": "v2ex_hot"}))
        self.assertFalse(is_v2ex_item_dict({"source_name": "LINUX DO", "content_type": "linuxdo_hot"}))
        self.assertFalse(is_v2ex_item_dict({"source_name": "HackerNews", "content_type": "article"}))

    def test_sanitize_content_digest_enforces_headline_only_guard(self):
        self.assertFalse(is_substantive_primary_body("Short Title", "Short Title"))
        res = sanitize_content_digest(
            {
                "source_fidelity": "full",
                "overview": "本文主要介绍了 **Short Title** 的背景。",
                "key_points": ["不应该保留的脑补要点一", "不应该保留的脑补要点二"],
                "community_summary": "评论区补充了实测对比数据。",
                "reply_highlights": [{"author": "@u1", "point": "实测在 Ubuntu 24.04 下内存占用仅 18MB"}],
            },
            primary_body="Short Title",
            title="Short Title",
            has_comments=True,
        )
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res["source_fidelity"], "headline_only")
        self.assertEqual(res["key_points"], [])
        self.assertNotIn("本文主要介绍了", res["overview"])
        self.assertNotIn("**", res["overview"])
        self.assertEqual(len(res["reply_highlights"]), 1)
        self.assertEqual(res["reply_highlights"][0]["author"], "u1")


if __name__ == "__main__":
    unittest.main()
