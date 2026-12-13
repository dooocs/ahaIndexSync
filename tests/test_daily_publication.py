import io
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

import main
from infra.time_utils import set_override_date


class DailyPublicationTests(unittest.TestCase):
    date = "2026-12-02"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.addCleanup(set_override_date, None)
        self.log = stack.enter_context(redirect_stdout(io.StringIO()))
        folder = stack.enter_context(tempfile.TemporaryDirectory())
        self.output = Path(folder, "output")
        stack.enter_context(patch.dict(os.environ, GITHUB_OUTPUT=str(self.output), RUN_MODE="daily", TABLE_SUFFIX=""))
        stack.enter_context(patch.object(sys, "argv", ["main.py", "--date", self.date]))
        self.sb = stack.enter_context(patch("pipeline.runner.get_supabase")).return_value
        self.tables = {}
        self.sb.table.side_effect = lambda name: self.tables.setdefault(name, MagicMock())
        self.runs = self.sb.table("pipeline_runs")
        self.runs.insert.return_value.execute.return_value.data = [{"id": "run-1"}]
        self.finish = self.runs.update.return_value.eq.return_value.select.return_value.execute
        self.finish.return_value.data = [{"id": "run-1"}]
        display = self.sb.table("display_items").select.return_value.eq.return_value.order.return_value
        self.display = display.execute.return_value
        self.display.count = 1
        self.display.data = [{"rank": 1, "aha_index": 0.5, "processed_title": "Story"}]
        self.archive = self.sb.table("daily_archives")
        self.archive.select.return_value.eq.return_value.execute.return_value.data = []
        self.archive.select.return_value.gte.return_value.lt.return_value.execute.return_value.data = []
        self.saved = self.archive.upsert.return_value.select.return_value.execute.return_value
        self.saved.data = [{"snapshot_date": self.date, "item_count": 1}]
        stack.enter_context(patch("pipeline.runner.load_config"))
        stack.enter_context(patch("pipeline.octopus_input.prepare_daily_input", return_value={"item_ids": ["one"], "collection_status": "success"}))
        for stage in ("tweet_aggregate", "process", "coarse_filter", "enrich"):
            stack.enter_context(patch(f"stages.{stage}.run_{stage}", return_value={}))
        self.rank = stack.enter_context(patch("stages.rank.run_rank", return_value={"display_count": 1}))
        self.fresh = stack.enter_context(patch("pipeline.run_tracker.make_supabase_client"))
        self.retry_db = self.fresh.return_value.postgrest.__enter__.return_value
        self.retry = self.retry_db.table.return_value.update.return_value.eq.return_value.select.return_value.execute
        stack.enter_context(patch("pipeline.run_tracker.time.sleep"))

    def test_lost_update_response_replays_same_row_and_payload(self):
        self.finish.side_effect = httpx.LocalProtocolError("closed")
        self.retry.return_value.data = [{"id": "run-1"}]
        main.main()
        self.assertEqual(self.output.read_text(), "publish_ready=true\n")
        self.fresh.assert_called_once()
        retried_update = self.retry_db.table.return_value.update
        self.assertEqual(self.runs.update.call_args, retried_update.call_args)
        retried_update.return_value.eq.assert_called_once_with("id", "run-1")
        self.fresh.return_value.postgrest.__exit__.assert_called_once()

    def test_exhausted_status_updates_warn_and_allow_verified_edition(self):
        self.finish.side_effect = self.retry.side_effect = httpx.ReadTimeout("timed out")
        main.main()
        self.assertEqual(self.output.read_text(), "publish_ready=true\n")
        self.assertEqual(self.fresh.call_count, 2)
        self.assertIn("::warning::pipeline_runs run-1 的 success", self.log.getvalue())
        self.assertEqual(self.runs.update.call_args.args[0]["status"], "success")

    def test_optional_deals_failure_does_not_block_or_recount_the_edition(self):
        self.date = "2026-12-14"
        self.saved.data = [{"snapshot_date": self.date, "item_count": 1}]
        # The first edition also closes the prior calendar week.
        self.archive.select.return_value.gte.return_value.lte.return_value.order.return_value.execute.return_value.data = [
            {"snapshot_date": "2026-12-13", "item_count": 20, "aha_score": 52},
        ]
        self.sb.rpc.side_effect = RuntimeError("unavailable")
        with patch.object(sys, "argv", ["main.py", "--date", self.date]):
            main.main()
        self.assertIn("优惠精选异常", self.log.getvalue())
        self.assertEqual(self.output.read_text(), "publish_ready=true\n")
        row = self.archive.upsert.call_args.args[0]
        self.assertEqual((row["item_count"], row["aha_score"]), (1, 50))
        self.archive.update.assert_not_called()

    def test_incomplete_or_stale_ranking_cannot_publish(self):
        for ranked, counted in ((0, 1), (2, 1), (1, 2)):
            with self.subTest(ranked=ranked, counted=counted):
                self.rank.return_value = {"display_count": ranked}
                self.display.count = counted
                with self.assertRaisesRegex(ValueError, self.date):
                    main.main()
                self.archive.upsert.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_unconfirmed_archive_blocks_publish_even_if_status_update_fails(self):
        self.finish.side_effect = ValueError("tracking error")
        for result in ([], [{"snapshot_date": "2026-12-01", "item_count": 1}],
                       [{"snapshot_date": self.date, "item_count": 2}]):
            with self.subTest(result=result):
                self.saved.data = result
                with self.assertRaisesRegex(RuntimeError, "daily_archives"):
                    main.main()
                self.assertFalse(self.output.exists())
                self.assertEqual(self.runs.update.call_args.args[0]["status"], "failed")
                self.fresh.assert_not_called()

    def test_test_tables_never_emit_publication_output(self):
        with patch.object(sys, "argv", ["main.py", "--mode", "test", "--suffix", "_test"]):
            main.main()
        self.assertFalse(self.output.exists())
        self.archive.upsert.assert_not_called()
