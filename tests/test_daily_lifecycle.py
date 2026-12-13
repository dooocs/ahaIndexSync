import unittest
from datetime import date

from pipeline.daily_lifecycle import (
    DAY,
    RULE,
    SITE,
    article,
    checks,
    collect,
    compare,
    decide,
    impact,
    pages,
    window,
)

END = date(2026, 12, 10)
URL = SITE + "/article/a"


def data(end=END):
    return {
        d: {"site": [2, 100], "ga4": {}, "events": {}, "urls": {URL: [0, 4], SITE: [2, 96]}}
        for d in window(end)
    }


def item(pid, days=40, click=None):
    return {
        "id": pid,
        "first_public": str(END - days * DAY),
        "last_click": click,
        "published": True,
        "dates": ["2026-01-01"],
    }


def query(body):
    return {
        "responseAggregationType": "byPage",
        "rows": [{"keys": [URL], "clicks": 0, "impressions": 360}],
    }


class Lifecycle(unittest.TestCase):
    def test_identity(self):
        self.assertEqual(article("http://amazingindex.com/article/a/index.html?x=1"), "a")
        self.assertIsNone(article("https://other.tld/article/a"))
        self.assertIsNone(article(SITE + "/article/a/more"))

    def test_age_and_no_row(self):
        result = decide(
            [item("a", 28), item("b", 27), item("c"), dict(item("d"), manual_keep=True)], data(), query
        )
        self.assertEqual(
            [x["decision"] for x in result],
            ["OFFLINE_CANDIDATE", "PROTECTED", "NO_RECORD", "MANUAL_KEEP"],
        )

    def test_three_windows(self):
        history = [
            {"run_day": str(END - i * DAY), "rule": RULE, "snapshot": data(END - i * DAY)} for i in [1, 2]
        ]
        missing, problems, refs = checks(data(), history, END)
        self.assertFalse(missing or problems)
        self.assertEqual([r["shared"] for r in refs], [89, 88])
        self.assertTrue(checks(data(), history[:1], END)[0])
        history[1]["snapshot"][window(END)[0]]["urls"][URL] = [1, 4]
        self.assertTrue(checks(data(), history, END)[1])

    def test_expiry(self):
        yesterday = data(END - DAY)
        yesterday[min(yesterday)]["urls"][URL] = [1, 4]
        self.assertFalse(compare(data(), yesterday))
        self.assertEqual(
            decide([item("a", 120, min(yesterday))], data(), query)[0]["decision"], "OFFLINE_CANDIDATE"
        )

    def test_lost_click_even_with_same_total(self):
        old, new = data(), data()
        old[str(END)]["urls"][URL] = [1, 4]
        new[str(END)]["urls"][SITE] = [3, 96]
        self.assertTrue(any("lost_click" in p for p in compare(new, old)))

    def test_latest_click_survives_missing_rows(self):
        rows = decide([item("a", 100, window(END)[0])], data(), query)
        self.assertEqual(rows[0]["decision"], "DATA_ABNORMAL")
        current = data()
        current[min(current)]["urls"][URL + "/"] = [1, 2]
        self.assertEqual(decide([item("a", 100)], current, query)[0]["decision"], "KEEP")

    def test_no_mass_drop(self):
        rows = decide([item("a"), item("b")], data(), query)
        self.assertTrue(impact(rows, [], END, True)["blocked"])
        self.assertFalse(impact(rows, [], END)["blocked"])
        rows[0]["dates"].append("2026-02-01")
        self.assertEqual(impact(rows, [], END)["empty"], ["2026-02-01"])

    def test_rolling_limit(self):
        rows = [dict(item(str(i)), decision="KEEP" if i else "OFFLINE_CANDIDATE") for i in range(100)]
        plan = impact(
            rows, [{"day": str(END - DAY), "ids": ["old" + str(i) for i in range(20)], "empty": []}], END
        )
        self.assertEqual(plan["limits"], ["30:10%"])

    def test_gap_and_empty(self):
        with self.assertRaisesRegex(ValueError, "empty_property"):
            collect(lambda _: {"responseAggregationType": "byProperty"}, END)
        with self.assertRaisesRegex(ValueError, "missing_date"):
            collect(
                lambda _: {
                    "responseAggregationType": "byProperty",
                    "rows": [{"keys": [str(END - DAY)], "clicks": 1, "impressions": 1}],
                },
                END,
            )
        with self.assertRaises(ValueError):
            pages(lambda _: {}, str(END), str(END))

    def test_standalone_rechecked_without_changing_cards(self):
        rows = decide([dict(item("a", 28), dates=[]), dict(item("b"), manual_keep=True)], data(), query)
        self.assertEqual(rows[0]["scope"], "standalone")
        self.assertEqual(rows[0]["decision"], "OFFLINE_CANDIDATE")
        self.assertEqual(rows[0]["recheck_impressions"], 360)
        self.assertEqual(rows[1]["scope"], "edition")
        plan = impact(rows, [], END)
        self.assertEqual(plan["ids"], ["a"])
        self.assertEqual(plan["standalone_count"], 1)
        self.assertFalse(plan["dates"] or plan["empty"] or plan["blocked"])

    def test_standalone_protections_and_no_record(self):
        current = data()
        current[min(current)]["ga4"] = {"b": [10, False], "c": [1, True], "a": [9, False]}
        current[max(current)]["events"] = {"d": [1, 0], "e": [0, 1]}
        current[max(current)]["urls"][SITE + "/article/f"] = [1, 3]
        items = [dict(item(pid), dates=[]) for pid in "abcdefg"]
        items.extend([
            dict(item("h"), dates=[], manual_keep=True),
            dict(item("i", 27), dates=[]),
            dict(item("j"), dates=[], published=False),
            dict(item("k"), dates=[], first_public=None),
            dict(item("l", click=min(current)), dates=[]),
            dict(item("m"), manual_keep=True),
        ])
        rows = decide(items, current, query)
        self.assertEqual([row["decision"] for row in rows], [
            "OFFLINE_CANDIDATE", *["KEEP"] * 5, "NO_RECORD", "MANUAL_KEEP", "PROTECTED",
            "DATA_ABNORMAL", "DATA_ABNORMAL", "DATA_ABNORMAL", "MANUAL_KEEP",
        ])
        self.assertEqual(impact(rows, [], END)["ids"], ["a"])
        self.assertEqual(impact(rows, [], END, True)["ids"], ["a", "g"])

    def test_malformed_dates_are_not_standalone(self):
        for invalid in (None, "", {}, [None], ["broken"]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decide([dict(item("a"), dates=invalid)], data(), query)

    def test_scope_and_edition_guards(self):
        visible = dict(item("v"), decision="OFFLINE_CANDIDATE")
        independent = [dict(item(str(i)), dates=[], decision="KEEP") for i in range(19)]
        plan = impact([visible, *independent], [], END)
        self.assertTrue(plan["blocked"])  # No clearing every edition.
        self.assertEqual(plan["limits"], ["batch:5%", "30:10%", "90:20%"])
        visible["decision"] = "KEEP"
        independent[0]["decision"] = "OFFLINE_CANDIDATE"
        plan = impact([visible, *independent], [], END)
        self.assertFalse(plan["limits"])  # One of 20 articles, no edition removed.
        self.assertFalse(plan["blocked"])
        self.assertTrue(impact(independent, [], END)["blocked"])  # No visible roster.

    def test_standalone_recheck_can_rescue_or_quarantine(self):
        for clicks, impressions, decision in ((1, 360, "KEEP"), (0, 359, "DATA_ABNORMAL")):
            def changed(body):
                reply = query(body)
                reply["rows"][0].update(clicks=clicks, impressions=impressions)
                return reply
            row = decide([dict(item("a"), dates=[])], data(), changed)[0]
            self.assertEqual(row["decision"], decision)
            self.assertEqual(bool(row.get("recheck_conflict")), bool(clicks))

    def test_old_scope_does_not_count_toward_new_history(self):
        old = [{"run_day": str(END - DAY), "rule": RULE.replace("/v6", "/v5"), "snapshot": data()}]
        self.assertEqual(len(checks(data(), old, END)[0]), 2)

    def test_end_to_end_preview_no_publish(self):
        from datetime import datetime
        from unittest.mock import Mock, patch

        from pipeline.daily_lifecycle import SHANGHAI, build_report, preview

        now = datetime.now(SHANGHAI)
        day = now.date()
        end = day - 3 * DAY
        days = window(end)

        def google(body):
            if body["dimensions"] == ["date"]:
                return {
                    "responseAggregationType": "byProperty",
                    "rows": [{"keys": [d], "clicks": 1, "impressions": 100} for d in days],
                }
            if "dimensionFilterGroups" in body:
                return query(body)
            return {
                "responseAggregationType": "byPage",
                "rows": [
                    {"keys": [URL], "clicks": 0, "impressions": 4},
                    {"keys": [SITE + "/article/b"], "clicks": 1, "impressions": 96},
                ],
            }

        db = Mock()
        previous = collect(google, day)
        for row in previous.values():
            row.update(ga4={}, events={})
        db.rpc.return_value.execute.return_value.data = {
            "inventory": "v1",
            "items": [
                dict(item("a"), first_public=None, dates=[]),
                dict(item("b"), first_public=None),
            ],
            "applied": [],
            "history": [{"run_day": str(day - n * DAY), "rule": RULE, "snapshot": previous} for n in [1, 2]],
        }
        volumes = (
            {d: {} for d in days},
            {d: {} for d in days},
            {"ga4": {"issues": []}, "user_events": {"issues": []}},
        )
        with (
            patch("pipeline.daily_lifecycle.sitemap_ids", return_value={"a", "b"}),
            patch("pipeline.daily_lifecycle.load_traffic", return_value=volumes),
        ):
            context = db.rpc.return_value.execute.return_value.data
            cold = dict(context, history=[])
            readonly, _ = build_report(cold, google, now, "read-only")
            db.rpc.assert_not_called()
            self.assertEqual(readonly["state"], "warming")
            self.assertEqual(len(readonly["missing"]), 2)
            self.assertIsNone(cold["items"][0]["first_public"])
            self.assertEqual(readonly["items"][0]["first_public"], min(days))
            preview(db, google, now, "test")
        self.assertEqual(
            [c.args[0] for c in db.rpc.call_args_list], ["daily_review_context", "daily_record_review"]
        )
        report = db.rpc.call_args.args[1]["report"]
        self.assertEqual(report["state"], "ready")
        self.assertEqual(report["items"], readonly["items"])
        self.assertEqual(report["choices"], readonly["choices"])
        self.assertEqual(report["choices"]["standard"]["ids"], ["a"])
        self.assertEqual(report["counts_by_scope"]["standalone"], {"OFFLINE_CANDIDATE": 1})
        self.assertEqual(report["counts_by_scope"]["edition"], {"KEEP": 1})
        self.assertEqual(report["choices"]["standard"]["dates"], {})
