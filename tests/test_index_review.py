import csv
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from pipeline.daily_lifecycle import PROPERTY, RULE, SHANGHAI, SITE
from pipeline.index_review import ENDPOINT, collect, evaluate, index_status, inspect_url, read_scope
from pipeline.traffic_audit import dry_run

DAY = date(2026, 5, 15)
END = DAY - timedelta(days=2)
URL = SITE + "/article/a"
SCOPE = {"a": {"url": URL, "observed_on": "2026-05-09", "status": "DISCOVERED"}}


def observation(**updates):
    return dict({
        "url": URL, "checked_at": "2026-05-15T13:00:00+08:00", "verdict": "NEUTRAL",
        "coverage": "Discovered - currently not indexed", "canonical_other": False,
        "indexing": "INDEXING_STATE_UNSPECIFIED", "fetch": "PAGE_FETCH_STATE_UNSPECIFIED",
    }, **updates)


def review(**updates):
    item = dict({
        "id": "a", "scope": "standalone", "dates": [], "published": True,
        "decision": "OFFLINE_CANDIDATE", "manual_keep": False,
        "first_public": str(END - timedelta(days=28)), "last_click": None,
        "impressions": 2, "clicks": 0, "recheck_impressions": 2, "recheck_clicks": 0,
        "ga4_views": 9, "ga4_engaged": False, "site_clicks": 0, "original_clicks": 0,
    }, **updates)
    return {
        "run_day": str(DAY), "state": "warming", "errors": [], "rule": RULE, "items": [item],
        "start": str(END - timedelta(days=89)), "end": str(END),
    }


class IndexReviewTest(unittest.TestCase):
    def test_exact_request_and_no_redirect(self):
        session = Mock()
        res = session.post.return_value
        res.status_code = 200
        res.json.return_value = {"inspectionResult": {"indexStatusResult": {
            "verdict": "NEUTRAL", "coverageState": "Crawled - currently not indexed",
            "pageFetchState": "SUCCESSFUL", "indexingState": "INDEXING_ALLOWED", "googleCanonical": URL,
        }}}
        row = inspect_url(session, URL)
        self.assertEqual(index_status(row), "CRAWLED")
        session.post.assert_called_once_with(
            ENDPOINT, json={"inspectionUrl": URL, "siteUrl": PROPERTY, "languageCode": "en-US"},
            timeout=45, allow_redirects=False,
        )
        res.status_code = 429
        with self.assertRaisesRegex(ValueError, "inspection_http_429"):
            inspect_url(session, URL)
        with self.assertRaises(ValueError):
            inspect_url(session, "https://other.example/article/a")
        self.assertEqual(session.post.call_count, 2)

    def test_only_explicit_current_exclusions_can_pass(self):
        for updates, status, result in [
            ({}, "DISCOVERED", "OFFLINE_CANDIDATE"),
            ({"coverage": "Crawled - currently not indexed"}, "CRAWLED", "OFFLINE_CANDIDATE"),
            ({"verdict": "PASS"}, "INDEXED", "INDEXED_KEEP"),
            ({"coverage": "URL is unknown to Google"}, "UNKNOWN", "INDEX_REVIEW"),
            ({"canonical_other": True}, "REVIEW", "INDEX_REVIEW"),
            ({"fetch": "NOT_FOUND"}, "REVIEW", "INDEX_REVIEW"),
            ({"indexing": "BLOCKED_BY_META_TAG"}, "REVIEW", "INDEX_REVIEW"),
            ({"indexing": ""}, "REVIEW", "INDEX_REVIEW"),
            ({"verdict": "FAIL"}, "REVIEW", "INDEX_REVIEW"),
            ({"coverage": "unrecognized"}, "REVIEW", "INDEX_REVIEW"),
        ]:
            with self.subTest(updates=updates):
                report = review()
                before = json.dumps(report)
                row, = evaluate(report, SCOPE, [observation(**updates)], DAY)
                self.assertEqual((row["index_status"], row["index_decision"]), (status, result))
                self.assertEqual(json.dumps(report), before)

    def test_protection_is_never_overruled(self):
        for tag in ("PROTECTED", "MANUAL_KEEP", "KEEP", "NO_RECORD", "DATA_ABNORMAL"):
            row, = evaluate(review(decision=tag, scope="edition"), SCOPE, [observation()], DAY)
            self.assertEqual(row["index_decision"], tag)

    def test_inconsistent_candidates_fail_closed(self):
        for updates in [
            {"ga4_views": 10}, {"ga4_engaged": True}, {"site_clicks": 1}, {"original_clicks": 1},
            {"first_public": str(END - timedelta(days=27))}, {"manual_keep": True},
            {"clicks": 1}, {"recheck_clicks": 1}, {"recheck_impressions": 3},
            {"impressions": 0, "recheck_impressions": 0}, {"last_click": str(END)},
        ]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                evaluate(review(**updates), SCOPE, [observation()], DAY)

    def test_snapshot_and_cohort_validation(self):
        for observations in ([], [observation(), observation()], [observation(url=URL+"b")],
                             [observation(checked_at="2026-05-14T00:00:00+08:00")],
                             [observation(checked_at="2026-05-15T01:00:00")]):
            with self.assertRaises(ValueError):
                evaluate(review(), SCOPE, observations, DAY)
        for report in [review(published=False), review(decision="RECHECK"), review() | {"state": "blocked"},
                       review() | {"rule": "old"}, review() | {"errors": ["mismatch"]},
                       review() | {"run_day": "2026-05-14"}, review() | {"items": []}]:
            with self.assertRaises(ValueError):
                evaluate(report, SCOPE, [observation()], DAY)
        with self.assertRaisesRegex(ValueError, "daily_limit"):
            list(collect(dict.fromkeys(range(2001))))

    def test_csv_replay_without_network_or_secret_access(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)
            scope, snapshot, cached, output = [path / f for f in ("cohort", "review", "api", "result")]
            header = "url,observed_on,status\n"
            line = URL + ",2026-05-09,DISCOVERED\n"
            for text in (line + line, line.replace(URL, URL+"?x"), line.replace("05-09", "05-19"),
                         line.replace("DISCOVERED", "UNKNOWN"), ""):
                scope.write_text(header + text)
                with self.assertRaises(ValueError):
                    read_scope(scope, DAY)
            scope.write_text(header + line)
            snapshot.write_text(json.dumps(review()))
            cached.write_text(json.dumps(observation())+"\n")
            buf = io.StringIO()
            with patch("pipeline.traffic_audit.datetime") as clock, patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                    patch("pipeline.traffic_audit.read_context") as db, patch("pipeline.index_review.authorized") as auth, \
                    redirect_stdout(buf):
                clock.now.return_value = datetime(2026, 5, 15, tzinfo=SHANGHAI)
                dry_run(output, index_scope=scope, inspections=cached, review_json=snapshot)
                db.assert_not_called()
                auth.assert_not_called()
                self.assertNotIn("OFFLINE_CANDIDATE", buf.getvalue())
                self.assertNotIn(URL, buf.getvalue())
                with self.assertRaises(FileExistsError):
                    dry_run(output, index_scope=scope, inspections=cached, review_json=snapshot)
            with output.open(encoding="utf-8-sig") as f:
                row, = list(csv.DictReader(f))
            self.assertEqual(row["index_decision"], "OFFLINE_CANDIDATE")
