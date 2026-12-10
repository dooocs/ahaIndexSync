import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from pipeline import search_console as gsc


def row(url, clicks=1, impressions=10, position=2):
    return {"keys": ["2026-12-08", url], "clicks": clicks, "impressions": impressions, "position": position}


class SearchConsoleTests(unittest.TestCase):
    def test_pagination_and_same_story_aliases(self):
        requests = []

        def query(body):
            requests.append(body)
            if body["startRow"] == 0:
                return {"metadata": {"first_incomplete_date": "2026-12-08"}, "rows": [
                    row("https://amazingindex.com/article/x/?ref=home"),
                    row("https://www.amazingindex.com/blog/post?id=1")]}
            return {"rows": [row("https://www.amazingindex.com/article/x", 3, 30, 6)]}

        with patch.object(gsc, "ROW_LIMIT", 2):
            state, rows = gsc.read_day(query, "2026-12-08")
        self.assertEqual(state, "partial")
        self.assertEqual([r["startRow"] for r in requests], [0, 2])
        self.assertEqual(requests[0]["dimensions"], ["date", "page"])
        self.assertEqual(requests[0]["dataState"], "all")
        self.assertEqual(rows[0], {"page_url": "https://www.amazingindex.com/article/x",
                                   "impressions": 40, "clicks": 4, "position": 5})
        self.assertEqual(rows[1]["page_url"], "https://www.amazingindex.com/blog/post?id=1")

    def test_empty_is_pending_and_complete_is_final(self):
        self.assertEqual(gsc.read_day(lambda _: {}, "2026-12-08"), ("pending", []))
        self.assertEqual(gsc.read_day(lambda _: {"rows": [row("https://example.com")]}, "2026-12-08")[0], "final")

    def test_retry_skips_final_dates_and_replaces_pending_ones(self):
        db = MagicMock()
        db.table().select().eq().gte().lte().execute().data = [{"data_date": "2026-12-07"}]
        query = MagicMock(return_value={"rows": [row("https://amazingindex.com/article/x")]})
        gsc.sync(query, db, date(2026, 12, 8), 2)
        self.assertEqual(query.call_count, 1)
        name, args = db.rpc.call_args.args
        self.assertEqual((name, args["p_state"], args["p_date"]), ("save_gsc_day", "final", "2026-12-08"))

    def test_page_failure_does_not_commit_a_partial_batch(self):
        db = MagicMock()
        db.table().select().eq().gte().lte().execute().data = []
        query = MagicMock(side_effect=[{"rows": [row("https://example.com")]}, RuntimeError("unavailable")])
        with patch.object(gsc, "ROW_LIMIT", 1), self.assertRaises(RuntimeError):
            gsc.sync(query, db, date(2026, 12, 8), 1)
        db.rpc.assert_not_called()
