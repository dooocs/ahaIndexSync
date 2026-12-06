import os
import unittest
from unittest.mock import Mock, patch

from pipeline.octopus_input import prepare_daily_input


class DailyInputTests(unittest.TestCase):
    def setUp(self):
        self.sb = Mock()
        self.rpc = self.sb.rpc.return_value.execute
        self.ready = {"state": "ready", "collection_status": "partial", "count": 1,
                      "item_ids": ["one"], "failed_channels": ["down_source"]}

    def test_preview_and_test_target_are_explicit(self):
        self.rpc.return_value.data = self.ready
        self.assertEqual(prepare_daily_input(self.sb, "2026-12-06", "_test", preview=True), self.ready)
        self.sb.rpc.assert_called_once_with("sync_prepare_daily_input",
            {"p_date": "2026-12-06", "p_test": True, "p_preview": True})

    def test_waits_for_the_same_date_without_processing_partial_writes(self):
        self.rpc.side_effect = [Mock(data={"state": "waiting"}), Mock(data=self.ready)]
        with patch.dict(os.environ, {"OCTOPUS_WAIT_SECONDS": "60"}), patch("pipeline.octopus_input.time.sleep") as sleep:
            self.assertEqual(prepare_daily_input(self.sb, "2026-12-06", "")["count"], 1)
            sleep.assert_called_once()

    def test_bad_receipts_cannot_start_ranking(self):
        for receipt in ({"state":"waiting"}, {"state":"failed","reason":"no output"}, {**self.ready,"count":2},
                        {**self.ready,"count":2,"item_ids":["one","one"]}):
            with self.subTest(receipt=receipt), patch.dict(os.environ, {"OCTOPUS_WAIT_SECONDS":"0"}):
                self.rpc.return_value.data = receipt
                with self.assertRaises(RuntimeError):
                    prepare_daily_input(self.sb, "2026-12-06", "")
        with self.assertRaises(ValueError):
            prepare_daily_input(self.sb, "2026-12-06", "_unknown")
