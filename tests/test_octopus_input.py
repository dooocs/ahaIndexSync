import hashlib
import unittest
from unittest.mock import MagicMock, patch

from pipeline.octopus_input import require_handoff


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.sb = MagicMock()
        self.tables = {
            name: MagicMock() for name in ("octp_pipelines", "octp_pipeline_runs", "raw_items_test")
        }
        self.sb.table.side_effect = self.tables.__getitem__
        for table in self.tables.values():
            for method in ("select", "eq", "neq", "order", "range", "limit"):
                getattr(table, method).return_value = table
        self.tables["octp_pipelines"].execute.return_value.data = [{"id": "test-subscription"}]
        self.receipt = {
            "status": "success",
            "summary": {
                "collection_only": True,
                "handed_off": 1,
                "item_ids_sha256": hashlib.sha256(b"item-a").hexdigest(),
            },
        }
        self.tables["octp_pipeline_runs"].execute.return_value.data = [self.receipt]
        self.tables["raw_items_test"].execute.return_value.data = [{"id": "item-a"}]
        environment = patch.dict("os.environ", {"OCTOPUS_WAIT_SECONDS": "0"})
        environment.start()
        self.addCleanup(environment.stop)

    def test_matching_test_batch_is_ready(self):
        self.assertEqual(require_handoff(self.sb, "2026-12-05", "_test"), 1)
        self.tables["octp_pipelines"].eq.assert_called_with("slug", "aha_daily_handoff_test")
        self.tables["raw_items_test"].select.assert_called_with("id,items_content_test!inner(item_id)")

    def test_incomplete_batch_is_rejected_before_ranking(self):
        for status in ("partial", "failed", "running"):
            with self.subTest(status=status):
                self.receipt["status"] = status
                with self.assertRaisesRegex(RuntimeError, "No completed"):
                    require_handoff(self.sb, "2026-12-05", "_test")
        self.tables["raw_items_test"].execute.assert_not_called()

    def test_equal_count_with_wrong_id_is_rejected(self):
        self.tables["raw_items_test"].execute.return_value.data = [{"id": "item-b"}]
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            require_handoff(self.sb, "2026-12-05", "_test")
