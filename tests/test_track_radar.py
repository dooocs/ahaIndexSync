import json
from pathlib import Path
import tempfile
import unittest

from pipeline.track_radar import (
    build_daily_summary,
    fetch_observations_from_supabase,
    run_track_radar,
    should_include_observation,
)
from stages.track_classifier import load_taxonomy


class _FakeResult:
    def __init__(self, data):
        self.data = data


class _FakeTable:
    def __init__(self, sink: list, name: str):
        self.sink = sink
        self.name = name

    def upsert(self, payload, on_conflict=None):
        self.sink.append((self.name, on_conflict, payload))
        return self

    def execute(self):
        return _FakeResult([{"ok": True}])


class _FakeSupabase:
    def __init__(self, pages: list[list[dict]]):
        self._pages = list(pages)
        self.rpc_calls = []
        self.upserts = []

    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        data = self._pages.pop(0) if self._pages else []
        return type("_Exec", (), {"execute": lambda _self: _FakeResult(data)})()

    def table(self, name):
        return _FakeTable(self.upserts, name)


class TrackRadarPipelineTests(unittest.TestCase):
    def test_exclude_deals_and_fitness_channels_by_default(self):
        self.assertFalse(should_include_observation({"sub_source_type": "deals_smzdm"}))
        self.assertFalse(should_include_observation({"sub_source_type": "fitness_photos"}))
        self.assertFalse(should_include_observation({"sub_source_type": "shutdowns_killedbygoogle"}))
        self.assertFalse(should_include_observation({"sub_source_type": "x_feed_accounts"}))
        self.assertTrue(should_include_observation({"sub_source_type": "product_hunt"}))
        self.assertTrue(should_include_observation({"sub_source_type": "v2ex_create"}))

    def test_supabase_pagination_and_write_path(self):
        page1 = [
            {
                "id": "00000000000000000000000000000001",
                "snapshot_date": "2026-12-24",
                "sub_source_type": "deals_appinn",
                "source_type": "DEAL",
                "item_type": "deal",
                "title": "App discount",
                "url": "https://meta.appinn.net/t/1",
                "content": "Discount",
            },
            {
                "id": "00000000000000000000000000000002",
                "snapshot_date": "2026-12-24",
                "sub_source_type": "product_hunt",
                "source_type": "PRODUCT",
                "item_type": "product",
                "title": "CardNote — lightweight markdown notes app",
                "url": "https://cardnote.example.com",
                "content": "Local-first note-taking and second brain.",
            },
        ]
        page2 = [
            {
                "id": "00000000000000000000000000000003",
                "snapshot_date": "2026-12-24",
                "sub_source_type": "show_hn",
                "source_type": "COMMUNITY",
                "item_type": "product",
                "title": "Show HN: Open-source LoRa beehive weight sensor",
                "url": "https://github.com/example/beehive-sensor",
                "content": "Hardware firmware measuring hive honey weight over LoRa.",
            },
        ]
        sb = _FakeSupabase([page1, page2])
        rows = fetch_observations_from_supabase(sb, "2026-12-24", page_size=2)
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["id"] for r in rows], ["00000000000000000000000000000002", "00000000000000000000000000000003"])
        self.assertEqual(len(sb.rpc_calls), 2)
        self.assertEqual(sb.rpc_calls[1][1]["p_after_id"], "00000000000000000000000000000002")

        # Full run with write_supabase=True (default page_size=200 returns all 3 items on first page)
        sb2 = _FakeSupabase([page1 + page2])
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "radar.json"
            result = run_track_radar(
                snapshot_date="2026-12-24",
                output_path=str(out_file),
                write_supabase=True,
                use_llm=False,
                sb=sb2,
            )
            self.assertTrue(out_file.is_file())
            written_json = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(written_json["summary"]["totals"]["observed"], 2)
            self.assertEqual(written_json["summary"]["totals"]["in_taxonomy"], 1)
            self.assertEqual(written_json["summary"]["totals"]["out_of_taxonomy_products"], 1)
            self.assertEqual(result["summary"]["supabase_write"], {"observations_written": 2, "summaries_written": 1})
            table_names = [u[0] for u in sb2.upserts]
            self.assertEqual(table_names, ["indie_track_observations", "indie_track_daily_summaries"])

    def test_run_track_radar_from_local_jsonl(self):
        items = [
            {
                "id": "a" * 32,
                "snapshot_date": "2026-12-24",
                "sub_source_type": "v2ex_create",
                "title": "独立开发了一个 AI 日报和 RSS 阅读器工具",
                "url": "https://www.v2ex.com/t/1111",
                "content": "每天定时抓热榜和科技早报发邮件简报。",
                "extra": {"source_tag": "分享创造"},
            },
            {
                "id": "b" * 32,
                "snapshot_date": "2026-12-24",
                "sub_source_type": "v2ex_hot",
                "title": "某科技巨头财报不及预期导致股价下跌",
                "url": "https://www.v2ex.com/t/2222",
                "content": "讨论本季度财报和估值变化。",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            in_file = Path(tmp) / "raw.jsonl"
            in_file.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in items), encoding="utf-8")
            out_file = Path(tmp) / "out.json"
            res = run_track_radar(
                snapshot_date="2026-12-24",
                input_jsonl=str(in_file),
                output_path=str(out_file),
                write_supabase=False,
                use_llm=False,
            )
            totals = res["summary"]["totals"]
            self.assertEqual(totals["observed"], 2)
            self.assertEqual(totals["product_items"], 1)
            self.assertEqual(totals["in_taxonomy"], 1)
            self.assertEqual(totals["non_product_items"], 1)
            self.assertEqual(res["summary"]["track_breakdown"][0]["track_id"], "daily-digest-newsletter")

    def test_build_daily_summary_empty_is_safe(self):
        summary = build_daily_summary("2026-12-24", [], load_taxonomy())
        self.assertEqual(summary["totals"]["observed"], 0)
        self.assertEqual(summary["totals"]["in_taxonomy_rate"], 0.0)
        self.assertEqual(summary["track_breakdown"], [])

    def test_missing_supabase_table_degrades_gracefully_and_emits_markdown(self):
        from pipeline.track_radar import build_markdown_summary

        class _MissingTableSupabase(_FakeSupabase):
            def table(self, name):
                class _ErrTable:
                    def upsert(self, *_a, **_kw):
                        return self

                    def execute(self):
                        raise RuntimeError("{'code': 'PGRST205', 'message': \"Could not find the table 'public.indie_track_observations'\"}")

                return _ErrTable()

        page = [
            {
                "id": "00000000000000000000000000000009",
                "snapshot_date": "2026-12-30",
                "sub_source_type": "product_hunt",
                "source_type": "PRODUCT",
                "item_type": "product",
                "title": "QuickMemo — local-first markdown notes app",
                "url": "https://quickmemo.example.com",
                "content": "Fast note-taking app for developers.",
            }
        ]
        sb = _MissingTableSupabase([page])
        with tempfile.TemporaryDirectory() as tmp:
            out_json = Path(tmp) / "report.json"
            out_md = Path(tmp) / "summary.md"
            res = run_track_radar(
                snapshot_date="2026-12-30",
                output_path=str(out_json),
                summary_md_path=str(out_md),
                write_supabase=True,
                use_llm=False,
                sb=sb,
            )
            self.assertEqual(
                res["summary"]["supabase_write"]["skipped_reason"],
                "supabase_table_pending_migration",
            )
            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("Indie Track Radar · 2026-12-30", md_text)
            self.assertIn("notes-pkm", md_text)
            self.assertIn("QuickMemo", build_markdown_summary(res["summary"]))


if __name__ == "__main__":
    unittest.main()
