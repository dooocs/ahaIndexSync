import unittest

from pipeline.eval_harness import DEFAULT_DATASET, run_eval_suite


class GoldenEvalTests(unittest.TestCase):
    def test_golden_eval_dataset_achieves_100_percent_pass_rate(self):
        self.assertTrue(DEFAULT_DATASET.is_file(), "Golden dataset jsonl must exist")
        summary = run_eval_suite(DEFAULT_DATASET)
        self.assertGreaterEqual(summary["total"], 60)
        self.assertEqual(summary["failures"], [], f"Golden eval regressions: {summary['failures']}")
        self.assertEqual(summary["pass_rate"], 100.0)
        self.assertEqual(
            set(summary["by_category"].keys()),
            {
                "url_sanitization",
                "content_hygiene",
                "deal_device",
                "deal_vote_verification",
                "shutdown_hygiene",
                "shutdown_vote_verification",
                "public_catalog_contract",
                "free_eligibility_judgment",
                "llm_api_agent_verification",
                "domestic_specialist_agent_verification",
                "people_weekly_agent_pipeline",
                "content_digest_reconstruction",
                "track_classification",
                "novelty_detection",
            },
        )


if __name__ == "__main__":
    unittest.main()
