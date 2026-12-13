import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from pipeline.article_traffic import (
    HOST,
    TRACKING_ORIGIN,
    bounds,
    event_page,
    event_report,
    ga_report,
)
from pipeline.daily_lifecycle import SITE, checks, collect_sources, compare, decide, impact
from pipeline.traffic_audit import read_context, report_rows, summary
from tests.test_daily_lifecycle import END, URL, data, item, query


def response(entries):
    return {
        "rowCount": len(entries),
        "metadata": {"timeZone": "Asia/Shanghai"},
        "dimensionHeaders": [{"name": "dateHour"}, {"name": "pagePath"}],
        "metricHeaders": [{"name": "screenPageViews"}, {"name": "engagedSessions"}],
        "rows": [
            {
                "dimensionValues": [{"value": hour}, {"value": path}],
                "metricValues": [{"value": str(views)}, {"value": str(engaged)}],
            }
            for hour, path, views, engaged in entries
        ],
    }


class TrafficTest(unittest.TestCase):
    def test_pacific_boundaries_and_pagination(self):
        days = ["2026-12-10"]
        payload = response(
            [
                ("2026121015", "/article/a", 99, 1),
                ("2026121016", "/article/a", 2, 0),
                ("2026121105", "/article/a/index.html", 3, 1),
                ("2026121115", "/article/b/", 1, 0),
                ("2026121115", "/article/", 4, 1),
                ("2026121116", "/article/b", 99, 1),
            ]
        )

        def fetch(body):
            self.assertEqual(
                body["dimensionFilter"]["andGroup"]["expressions"][0]["filter"]["stringFilter"]["value"], HOST
            )
            start = int(body["offset"])
            return dict(payload, rows=payload["rows"][start : start + 2])

        ga, meta = ga_report(fetch, days, 2)
        self.assertEqual(ga[days[0]], {"a": [5, True], "b": [1, False]})
        self.assertEqual(meta["issues"], [])

    def test_ga4_coverage_and_truncation(self):
        p = response([("2026121016", "/article/a", 80, 0)])
        p["metadata"]["subjectToThresholding"] = True
        _, meta = ga_report(lambda _: p, ["2026-12-09", "2026-12-10"])
        self.assertEqual(set(meta["issues"]), {"ga4_missing_days", "ga4_no_engagement", "ga4_limited"})
        p["rowCount"] = 2
        with self.assertRaisesRegex(ValueError, "duplicate"):
            ga_report(lambda _: p, ["2026-12-10"])

    def test_site_read_has_no_visitor_identifiers(self):
        session = Mock()
        session.get.return_value.status_code = 206
        session.get.return_value.headers = {"Content-Range": "0-0/3"}
        session.get.return_value.json.return_value = [{}]
        reader = event_page(session, TRACKING_ORIGIN, "testing")
        self.assertEqual(reader(*bounds(["2026-12-10"]), 0, 10)[1], 3)
        params = session.get.call_args.kwargs["params"]
        self.assertIn(("select", "item_id,event_type,created_at"), params)
        self.assertNotIn("user_id", str(params))
        self.assertNotIn("snapshot_date", str(params))
        with self.assertRaisesRegex(ValueError, "origin"):
            event_page(session, "https://example.com", "testing")
        with self.assertRaisesRegex(ValueError, "range"):
            reader(*bounds(["2026-12-10"]), 1, 10)

    def test_event_time_and_short_pages(self):
        days = ["2026-11-01", "2026-11-02"]
        entries = [
            {"item_id": "a", "event_type": "impression", "created_at": "2026-11-01T07:00:00Z"},
            {"item_id": "a", "event_type": "click", "created_at": "2026-11-02T07:59:59Z"},
            {"item_id": "a", "event_type": "click_original", "created_at": "2026-11-02T08:00:00Z"},
        ]

        def read(start, stop, offset, size):
            self.assertEqual(stop - start, timedelta(hours=49))
            return entries[offset : offset + 1], 3

        events, meta = event_report(read, days)
        self.assertEqual(events, {days[0]: {"a": [1, 0]}, days[1]: {"a": [0, 1]}})
        self.assertFalse(meta["issues"])
        with self.assertRaisesRegex(ValueError, "truncated"):
            event_report(lambda *args: ([], 2), days)
        _, empty = event_report(lambda *args: ([], 0), days)
        self.assertIn("events_missing_days", empty["issues"])

    def test_keep_in_both_modes_without_faking_google_clicks(self):
        cases = [("ga4", [1, True]), ("ga4", [10, False]), ("events", [1, 0]), ("events", [0, 1])]
        for source, value in cases:
            with self.subTest(source=source, value=value):
                snapshot = data()
                snapshot[str(END)][source]["a"] = value
                rows = decide([item("a")], snapshot, self.fail)
                self.assertEqual(rows[0]["decision"], "KEEP")
                self.assertEqual(rows[0]["clicks"], 0)
                self.assertIsNone(rows[0]["last_click"])
                for mode in (False, True):
                    self.assertFalse(impact(rows, [], END, mode)["ids"])
                self.assertTrue(compare(data(), snapshot))

    def test_ga4_detail_view_threshold_without_other_signals(self):
        for views in range(12):
            with self.subTest(views=views):
                snapshot = data()
                snapshot[str(END)]["ga4"]["a"] = [views, False]
                decision = decide([item("a")], snapshot, query)[0]["decision"]
                self.assertEqual(decision, "KEEP" if views >= 10 else "OFFLINE_CANDIDATE")

    def test_ga4_views_across_days_apply_to_preview_and_audit(self):
        snapshot = data()
        snapshot[str(END)]["ga4"]["a"] = [9, False]
        self.assertEqual(decide([item("a")], snapshot, query)[0]["decision"], "OFFLINE_CANDIDATE")
        snapshot[min(snapshot)]["ga4"]["a"] = [1, False]
        snapshot[str(END)]["ga4"]["b"] = [9, False]
        clicked = SITE + "/article/c"
        snapshot[str(END)]["urls"][clicked] = [1, 1]
        rows = decide([item("a"), item("b")], snapshot, lambda _: {"responseAggregationType": "byPage"})
        self.assertEqual([r["decision"] for r in rows], ["KEEP", "NO_RECORD"])
        self.assertEqual(rows[0]["ga4_views"], 10)
        snapshot[str(END)]["urls"][SITE + "/article/b"] = [0, 1]
        audit = list(report_rows(snapshot, {URL: [0, 360], SITE + "/article/b": [0, 1], clicked: [1, 1]}))
        self.assertEqual([r["newly_protected"] for r in audit], [True, False, False])
        self.assertEqual(summary(audit)["zero_with_ga"], 1)
        self.assertEqual(summary(audit)["zero_without_signals"], 1)

    def test_ga4_views_protect_missing_search_record_in_both_modes(self):
        snapshot = data()
        snapshot[str(END)]["ga4"]["b"] = [10, False]
        rows = decide([item("b")], snapshot, self.fail)
        self.assertEqual(rows[0]["decision"], "KEEP")
        for inclusive in (False, True):
            self.assertFalse(impact(rows, [], END, inclusive)["ids"])

    def test_lost_ga4_view_protection_vs_expiry(self):
        old, new = data(), data()
        old[min(old)]["ga4"]["a"] = [1, False]
        old[str(END)]["ga4"]["a"] = [9, False]
        new[str(END)]["ga4"]["a"] = [9, False]
        self.assertTrue(any("lost_ga4_views:a" in issue for issue in compare(new, old)))
        old[min(old)]["events"]["a"] = [1, 1]
        rolled = data(END + timedelta(days=1))
        rolled[str(END)]["ga4"]["a"] = [9, False]
        self.assertEqual(compare(rolled, old), [])

    def test_previous_rule_cannot_warm_new_review(self):
        yesterday = str(END - timedelta(days=1))
        old = {"run_day": yesterday, "rule": SITE + "/web/final/ga4-events/v4", "snapshot": data()}
        missing, problems, refs = checks(data(), [old], END)
        self.assertIn(yesterday, missing)
        self.assertFalse(problems or refs)

    def test_dedup_and_report(self):
        snapshot = data()
        snapshot[str(END)]["ga4"]["a"] = [2, True]
        snapshot[str(END)]["events"]["a"] = [3, 2]
        snapshot[str(END)]["urls"][SITE + "/article/b"] = [1, 1]
        rows = list(report_rows(snapshot, {URL: [0, 360], SITE + "/article/b": [1, 1]}))
        self.assertEqual(summary(rows)["zero_protected"], 1)
        self.assertEqual(summary(rows)["zero_with_both"], 1)
        self.assertEqual(rows[0]["original_clicks"], 2)

    def test_bad_coverage_fails_closed(self):
        with (
            patch("pipeline.daily_lifecycle.collect", return_value=data()),
            patch("pipeline.daily_lifecycle.load_traffic") as load,
        ):
            empty = {d: {} for d in data()}
            for source in ["ga4", "user_events"]:
                meta = {"ga4": {"issues": []}, "user_events": {"issues": []}}
                meta[source]["issues"].append("missing")
                load.return_value = empty, empty, meta
                with self.assertRaisesRegex(ValueError, "traffic_incomplete"):
                    collect_sources(None, END)
            load.return_value = {}, empty, meta
            with self.assertRaisesRegex(ValueError, "days_mismatch"):
                collect_sources(None, END)

    @patch.dict("os.environ", SUPABASE_URL=TRACKING_ORIGIN, SUPABASE_SERVICE_ROLE_KEY="test")
    def test_preview_inventory_read_only_and_no_silent_fallback(self):
        session = Mock()
        response = session.get.return_value
        response.status_code = 200
        response.json.return_value = {"items": []}
        self.assertEqual(read_context(session), {"items": []})
        self.assertEqual(session.get.call_args.args, (TRACKING_ORIGIN + "/rest/v1/rpc/daily_review_context",))
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
        for status, code, error in [
            (403, "42501", "unavailable"),
            (404, "PGRST202", "not_installed"),
            (500, "internal", "unavailable"),
        ]:
            response.status_code = status
            response.json.return_value = {"code": code}
            with self.assertRaisesRegex(ValueError, error):
                read_context(session)
        session.post.assert_not_called()

    def test_dry_run_protects_no_record_and_reports_recheck_disagreement(self):
        snapshot = data()
        snapshot[str(END)]["events"]["b"] = [0, 1]
        snapshot[str(END)]["ga4"]["c"] = [1, True]

        def changed(body):
            result = query(body)
            result["rows"][0]["impressions"] -= 1
            return result

        rows = decide([item("a"), item("b"), item("c")], snapshot, changed)
        self.assertEqual([r["decision"] for r in rows], ["DATA_ABNORMAL", "KEEP", "KEEP"])
        self.assertFalse(impact(rows, [], END, True)["ids"])
