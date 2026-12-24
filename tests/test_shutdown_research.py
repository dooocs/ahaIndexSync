from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from pipeline.shutdown_catalog import load_collection, main as shutdown_cli_main
from stages.deal_review import CN
from stages.public_contract_guard import main as guard_cli_main, validate_shutdowns_catalog
from stages.shutdown_analyst import ShutdownAnalyst, valid_shutdown_vote
from stages.shutdown_research import render_markdown_summary, run_shutdown_research
from stages.shutdown_rules import classify_shutdown_event, shutdown_noise_reason

DAY = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 8, 50, tzinfo=CN)


class ShutdownRulesTests(unittest.TestCase):
    def test_noise_filter_rejects_maintenance_physical_and_settings(self):
        self.assertEqual(
            shutdown_noise_reason("《某热门手游》12月24日停服维护2小时公告", "维护结束后正常登录"),
            "temporary_maintenance",
        )
        self.assertEqual(
            shutdown_noise_reason("A股收盘跌1%，某咖啡连锁门店关闭20家", ""),
            "non_product_closure",
        )
        self.assertEqual(
            shutdown_noise_reason("如何关闭 iPhone 系统广告与通知弹窗", ""),
            "account_or_setting_noise",
        )
        self.assertIsNone(
            shutdown_noise_reason("某手游国服宣布将于2026年12月31日正式停服", "关闭游戏服务器并开放退款")
        )

    def test_event_classification_covers_effective_announced_and_upcoming(self):
        c1 = classify_shutdown_event(DAY, "2026-12-24", "2026-10-01")
        self.assertEqual((c1["eventType"], c1["countdownDays"], c1["sameDayAnnouncement"]), ("closed_today", 0, False))

        c2 = classify_shutdown_event(DAY, "2026-12-24", "2026-12-24")
        self.assertEqual((c2["eventType"], c2["countdownDays"], c2["sameDayAnnouncement"]), ("closed_today", 0, True))

        c3 = classify_shutdown_event(DAY, "2027-01-15", "2026-12-24")
        self.assertEqual((c3["eventType"], c3["countdownDays"]), ("announced_today", 22))

        c4 = classify_shutdown_event(DAY, "2026-12-30", "2026-11-01")
        self.assertEqual((c4["eventType"], c4["countdownDays"]), ("upcoming_soon", 6))

        c5 = classify_shutdown_event(DAY, "2025-12-01", "2025-10-01")
        self.assertEqual(c5["eventType"], "out_of_window")


class ShutdownResearchPipelineTests(unittest.TestCase):
    def _sample_rows(self) -> list[dict]:
        return [
            {
                "sub_source_type": "shutdowns_killedbygoogle",
                "title": "Google Legacy Cast 停服/关停 (2026-12-24)",
                "url": "https://9to5google.com/2026/12/24/google-legacy-cast-shutdown/",
                "content": "Google Legacy Cast was a media casting service. | 关停日期: 2026-12-24 | 厂商: Google",
                "shutdown": {
                    "product": "Google Legacy Cast",
                    "vendor": "Google",
                    "category": "big_tech",
                    "source_kind": "registry",
                    "announced_date": None,
                    "effective_date": "2026-12-24",
                    "countdown_days": 0,
                    "match_reason": "effective_today",
                    "replacement": "Google TV Cast",
                    "cause": "discontinued-by-google",
                    "source_link": "https://9to5google.com/2026/12/24/google-legacy-cast-shutdown/",
                    "verified": False,
                },
            },
            {
                "sub_source_type": "shutdowns_theverge",
                "title": "Google Legacy Cast shuts down today",
                "url": "https://www.theverge.com/2026/12/24/google-legacy-cast-over",
                "content": "Google officially pulls the plug on Google Legacy Cast today, December 24, 2026.",
                "shutdown": {
                    "product": "Google Legacy Cast",
                    "vendor": "Google",
                    "category": "big_tech",
                    "source_kind": "media",
                    "announced_date": "2026-12-24",
                    "effective_date": "2026-12-24",
                    "countdown_days": 0,
                    "source_link": "https://www.theverge.com/2026/12/24/google-legacy-cast-over",
                    "verified": False,
                },
            },
            {
                "sub_source_type": "shutdowns_ithome",
                "title": "《星海传说》国服宣布将于 2027 年 1 月 15 日正式停服",
                "url": "https://www.ithome.com/0/999/101.htm",
                "content": "官方发布公告称，《星海传说》国服将于 2027 年 1 月 15 日 10 时正式终止运营并关闭服务器，开放补偿退款。",
                "shutdown": {
                    "product": "",
                    "vendor": "",
                    "category": "game",
                    "source_kind": "media",
                    "announced_date": "2026-12-24",
                    "effective_date": "2027-01-15",
                    "countdown_days": 22,
                    "source_link": "https://www.ithome.com/0/999/101.htm",
                    "verified": False,
                },
            },
            {
                "sub_source_type": "shutdowns_ithome",
                "title": "《某热门手游》12 月 24 日停服维护 2 小时公告",
                "url": "https://www.ithome.com/0/999/102.htm",
                "content": "例行停服维护，维护结束后可正常登录。",
                "shutdown": {
                    "product": "",
                    "vendor": "",
                    "category": "game",
                    "source_kind": "media",
                    "announced_date": "2026-12-24",
                    "effective_date": None,
                    "source_link": "https://www.ithome.com/0/999/102.htm",
                    "verified": False,
                },
            },
            {
                "sub_source_type": "shutdowns_v2ex",
                "title": "网传某小众网盘将于明年关停，大家快备份",
                "url": "https://www.v2ex.com/t/1122334",
                "content": "传闻某小众网盘疑似将关闭服务，目前官网还没发正式公告。",
                "shutdown": {
                    "product": "某小众网盘",
                    "vendor": "",
                    "category": "consumer_app",
                    "source_kind": "community",
                    "announced_date": "2026-12-24",
                    "effective_date": None,
                    "source_link": "https://www.v2ex.com/t/1122334",
                    "verified": False,
                },
            },
            {
                "sub_source_type": "shutdowns_killedbymicrosoft",
                "title": "Microsoft Classic Notes 停服/关停 (2026-12-28)",
                "url": "https://learn.microsoft.com/en-us/lifecycle/announcements/classic-notes",
                "content": "Microsoft Classic Notes was a lightweight note-taking app. | 关停日期: 2026-12-28",
                "shutdown": {
                    "product": "Microsoft Classic Notes",
                    "vendor": "Microsoft",
                    "category": "consumer_app",
                    "source_kind": "registry",
                    "announced_date": None,
                    "effective_date": "2026-12-28",
                    "countdown_days": 4,
                    "source_link": "https://learn.microsoft.com/en-us/lifecycle/announcements/classic-notes",
                    "verified": False,
                },
            },
        ]

    def test_two_tier_llm_verification_dedup_rumor_quarantine_and_contract(self):
        def fake_llm(prompt: str, *, deep: bool = False):
            payload = json.loads(prompt.splitlines()[-1])
            if not deep:
                return [[row[0], 8, "宣布", ""] for row in payload]
            out = []
            for doc in payload:
                idx = doc["id"]
                if "Google Legacy Cast" in doc["title"]:
                    out.append(
                        {
                            "id": idx,
                            "isShutdown": True,
                            "productName": "Google Legacy Cast",
                            "vendor": "Google",
                            "category": "big_tech",
                            "announcedDate": "2026-12-24" if doc["sourceKind"] == "media" else None,
                            "effectiveDate": "2026-12-24",
                            "severity": 86,
                            "reason": "Google 正式关停旧版媒体投屏服务",
                            "migration": "请升级至 Google TV Cast",
                            "evidenceQuote": doc["evidence"][:36],
                        }
                    )
                elif "星海传说" in doc["title"]:
                    out.append(
                        {
                            "id": idx,
                            "isShutdown": True,
                            "productName": "星海传说",
                            "vendor": "星海工作室",
                            "category": "game",
                            "announcedDate": "2026-12-24",
                            "effectiveDate": "2027-01-15",
                            "severity": 74,
                            "reason": "国服宣布将于 2027-01-15 正式终止运营",
                            "migration": "停服前按官方通道申请未消耗货币退款",
                            "evidenceQuote": "将于 2027 年 1 月 15 日 10 时正式终止运营并关闭服务器",
                        }
                    )
                elif "某小众网盘" in doc["title"]:
                    out.append(
                        {
                            "id": idx,
                            "isShutdown": True,
                            "productName": "某小众网盘",
                            "vendor": "",
                            "category": "consumer_app",
                            "announcedDate": "2026-12-24",
                            "effectiveDate": None,
                            "severity": 45,
                            "reason": "社区传闻即将关闭",
                            "migration": "建议提前备份",
                            "evidenceQuote": "传闻某小众网盘疑似将关闭服务",
                        }
                    )
                elif "Classic Notes" in doc["title"]:
                    out.append(
                        {
                            "id": idx,
                            "isShutdown": True,
                            "productName": "Microsoft Classic Notes",
                            "vendor": "Microsoft",
                            "category": "consumer_app",
                            "announcedDate": None,
                            "effectiveDate": "2026-12-28",
                            "severity": 70,
                            "reason": "微软将于 4 天后停止 Classic Notes 支持",
                            "migration": "迁移笔记至 OneNote",
                            "evidenceQuote": "Microsoft Classic Notes was a lightweight note-taking app.",
                        }
                    )
            return out

        analyst = ShutdownAnalyst(NOW, call=fake_llm)
        catalog, decisions, stats = run_shutdown_research(self._sample_rows(), DAY, NOW, analyst, use_llm=True)

        # Deduplicated Google Legacy Cast across registry + The Verge into 1 closedToday item with 2 sources!
        self.assertEqual(catalog["counts"], {"closedToday": 1, "announcedToday": 1, "upcomingSoon": 1, "candidates": 1})
        closed = catalog["closedToday"][0]
        self.assertEqual(closed["productName"], "Google Legacy Cast")
        self.assertEqual(set(closed["sources"]), {"shutdowns_killedbygoogle", "shutdowns_theverge"})
        self.assertEqual(closed["countdownDays"], 0)

        announced = catalog["announcedToday"][0]
        self.assertEqual(announced["productName"], "星海传说")
        self.assertEqual(announced["countdownDays"], 22)

        upcoming = catalog["upcomingSoon"][0]
        self.assertEqual(upcoming["productName"], "Microsoft Classic Notes")
        self.assertEqual(upcoming["countdownDays"], 4)

        # Unconfirmed rumor quarantined into candidates; maintenance item excluded!
        self.assertEqual(catalog["candidates"][0]["source"], "shutdowns_v2ex")
        self.assertTrue(any(d["reason"] == "temporary_maintenance" for d in decisions))

        ok, detail = validate_shutdowns_catalog(catalog, now=NOW)
        self.assertTrue(ok, detail)

        md = render_markdown_summary(catalog)
        self.assertIn("Google Legacy Cast", md)
        self.assertIn("星海传说", md)
        self.assertIn("倒计时 22 天", md)

    def test_hallucinated_llm_quote_is_rejected_into_candidate(self):
        def hallucinating_llm(prompt: str, *, deep: bool = False):
            payload = json.loads(prompt.splitlines()[-1])
            if not deep:
                return [[row[0], 9, "宣布", "ReadBox"] for row in payload]
            return [
                {
                    "id": payload[0]["id"],
                    "isShutdown": True,
                    "productName": "ReadBox",
                    "vendor": "ReadBox",
                    "category": "consumer_app",
                    "announcedDate": "2026-12-24",
                    "effectiveDate": "2027-01-15",
                    "severity": 80,
                    "reason": "停服",
                    "migration": "导出",
                    "evidenceQuote": "这是模型自己编造的不存在于原文中的话",
                }
            ]

        rows = [self._sample_rows()[2]]
        analyst = ShutdownAnalyst(NOW, call=hallucinating_llm)
        catalog, decisions, _ = run_shutdown_research(rows, DAY, NOW, analyst, use_llm=True)
        self.assertEqual(catalog["counts"]["announcedToday"], 0)
        self.assertEqual(catalog["counts"]["candidates"], 1)
        self.assertEqual(decisions[0]["reason"], "deep_review_missing_or_invalid_quote")

    def test_cli_end_to_end_with_jsonl_and_contract_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_path = Path(tmp) / "raw_items.jsonl"
            out_dir = Path(tmp) / "out"
            raw_rows = []
            for r in self._sample_rows():
                raw_rows.append(
                    {
                        "sub_source_type": r["sub_source_type"],
                        "title": r["title"],
                        "url": r["url"],
                        "content": r["content"],
                        "context_content": {"shutdown": r["shutdown"]},
                    }
                )
            raw_path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in raw_rows) + "\n", encoding="utf-8")

            rc = shutdown_cli_main(
                ["--date", "2026-12-24", "--input-jsonl", str(raw_path), "--output", str(out_dir), "--no-llm"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "shutdowns.json").is_file())
            self.assertTrue((out_dir / "decisions.json").is_file())
            self.assertTrue((out_dir / "summary.md").is_file())

            guard_rc = guard_cli_main(["--kind", "shutdowns", "--catalog", str(out_dir / "shutdowns.json")])
            self.assertEqual(guard_rc, 0)

    def test_load_collection_reads_matching_supabase_batch(self):
        class FakeQuery:
            def __init__(self, data):
                self._data = data

            def select(self, *_a, **_k):
                return self

            def eq(self, *_a, **_k):
                return self

            def is_(self, *_a, **_k):
                return self

            def like(self, *_a, **_k):
                return self

            def in_(self, *_a, **_k):
                return self

            def gte(self, *_a, **_k):
                return self

            def lte(self, *_a, **_k):
                return self

            def order(self, *_a, **_k):
                return self

            def limit(self, *_a, **_k):
                return self

            def range(self, *_a, **_k):
                return self

            def execute(self):
                return MagicMock(data=self._data)

        batch_row = {
            "id": "run-1",
            "snapshot_date": "2026-12-24",
            "started_at": "2026-12-23T23:37:00+00:00",
            "finished_at": "2026-12-23T23:38:00+00:00",
            "summary": {
                "collection_schedule": "shutdowns",
                "write_supabase": True,
                "channels": ["shutdowns_killedbygoogle"],
                "sites": [
                    {"sub_source_type": "shutdowns_killedbygoogle", "status": "success", "written": 1},
                ],
            },
        }
        obs_row = {
            "id": "a" * 32,
            "sub_source_type": "shutdowns_killedbygoogle",
            "title": "Google Legacy Cast",
            "url": "https://9to5google.com/2026/12/24/google-legacy-cast-shutdown/",
            "content": "Google Legacy Cast was a media casting service.",
            "context_content": {"shutdown": {"product": "Google Legacy Cast", "effective_date": "2026-12-24"}},
        }

        sb = MagicMock()
        sb.table.side_effect = [
            FakeQuery([{"sub_source_type": "shutdowns_killedbygoogle"}]),
            FakeQuery([batch_row]),
            FakeQuery([obs_row]),
        ]
        batch, rows = load_collection(sb, DAY, history=False)
        self.assertEqual(batch["id"], "run-1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["shutdown"]["product"], "Google Legacy Cast")


if __name__ == "__main__":
    unittest.main()
