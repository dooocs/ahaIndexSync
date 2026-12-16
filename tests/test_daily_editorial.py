from datetime import datetime
import json
from pathlib import Path
import re
import unittest
from unittest.mock import MagicMock, patch

from infra.models import ContentRecord, RawItem
from pipeline.config_loader import PipelineConfig, PromptConfig, RankGroupConfig, TagSlotConfig
from pipeline.editorial import scored_records, select_edition, source_material
from stages.process import _process_item
from stages.rank import run_rank


def config():
    sql = (Path(__file__).resolve().parents[1] / "supabase/migrations/20261217010000_daily_editorial_v3.sql").read_text()
    templates = re.findall(r"\('([a-z_]+)', \$prompt\$(.*?)\$prompt\$\)", sql, re.S)
    return PipelineConfig(
        prompts={key: PromptConfig(key, key.split("_")[0], body, "deepseek-flash", "https://api.deepseek.com",
                                   0.6, 2, 0, 2) for key, body in templates},
        rank_groups=[RankGroupConfig("tools", ["GitHub Search"], 6, False, 1),
                     RankGroupConfig("news", ["HackerNews"], 3, True, 2)],
        tag_slots=[TagSlotConfig("incident", 1, 45)],
    )


def candidate(i, src="GitHub Search"):
    return {"item_id": str(i), "source_name": src, "content_type": "repo" if src == "GitHub Search" else "article",
            "raw_title": f"raw {i}", "processed_title": f"draft {i}", "summary": "draft",
            "original_url": f"https://example.org/{i}", "aha_index": .99, "_source": {"title_only": False}}


def vote(i=1, **kwargs):
    return dict({"index": i, "event_key": f"product-{i}-release", "decision": "keep", "comment": "按量计价",
                 "freshness": 20, "evidence": 20, "impact": 15, "actionability": 15, "audience_fit": 8,
                 "marketing_penalty": 0, "duplicate_penalty": 0, "political_penalty": 0, "tags": []}, **kwargs)


def record(i, group="tools", **kwargs):
    rec = scored_records([candidate(i)], [vote(**{"event_key": f"product-{i}", **kwargs})])[0]
    rec["group"] = group
    return rec


class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.assertEqual(len(self.cfg.prompts), 6)

    def test_source_and_date_reach_editor_without_placeholder_substitution(self):
        row = RawItem("Widget 2", "https://test.org", "GitHub Search", "REPO", "repo",
                      published_at=datetime.fromisoformat("2026-12-10T01:00:00+00:00"))
        with patch("stages.process.call_llm", return_value={"aha_index": .6}) as llm, \
             patch("stages.process.upsert_processed_item"):
            ok, _ = _process_item(row, ContentRecord(row.id, "keep {edition_date} verbatim"), self.cfg,
                                  "fixture", "processed_items_test", "2026-12-16")
        self.assertTrue(ok)
        text = llm.call_args.args[0]
        self.assertIn("业务日 2026-12-16", text)
        self.assertIn("2026-12-10", text)
        self.assertIn("keep {edition_date} verbatim", text)
        self.assertNotIn("{source_json}", text)

    def test_empty_sources_and_repeated_title_do_not_become_launches(self):
        for body in [None, "", "  model  1214\n"]:
            self.assertTrue(source_material("model 1214", body, None, "HF", "model", "url", {})["title_only"])
        self.assertFalse(source_material("Model", "Released today", None, "HF", "model", "url", {})["title_only"])

    def test_json_schema_and_total_are_enforced(self):
        items = [candidate(1), candidate(2)]
        good = scored_records(items, [vote(2, total=100, duplicate_penalty=8), vote()])
        self.assertEqual((good[0]["item"]["item_id"], good[0]["ai_score"]), ("2", 70))
        for bad in [[], [vote()], [vote(), vote()], [vote(), vote(3)], [vote(0), vote(2)]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                scored_records(items, bad)
        for corrupt in [dict(freshness=True), dict(evidence=26), dict(impact=-1), dict(decision="great"),
                        dict(actionability="18"), dict(comment=""), dict(tags=["ai"]), dict(event_key="  "),
                        dict(marketing_penalty=-1), dict(political_penalty=20)]:
            with self.subTest(corrupt=corrupt), self.assertRaises(ValueError):
                scored_records([items[0]], [vote(**corrupt)])

    def test_group_limits_do_not_promote_low_scores_or_duplicate_events(self):
        rows = [record(1, event_key="Widget_2_Launch"), record(2, "news", event_key="widget-2-launch", impact=20),
                record(3, "news", decision="stale"), record(4, decision="repeat"), record(5, tags=["deal", "incident"]),
                record(6, decision="unsupported"), record(7, decision="off_topic"), record(8, evidence=11),
                record(9, freshness=7), record(10, impact=0, actionability=0), record(11)]
        rows[-1]["item"]["_source"]["title_only"] = True
        result = select_edition(rows, self.cfg)
        self.assertEqual([r["item"]["item_id"] for r in result], ["2"])
        self.assertEqual(rows[0]["ai_detail"]["selection"], "duplicate_event")
        self.assertEqual(rows[-1]["ai_detail"]["selection"], "title_only")

    def test_tag_is_a_cap_and_cannot_displace_better_content(self):
        self.cfg.rank_groups[0].limit = 2
        rows = [record(1, tags=["incident"]), record(2, tags=["incident"], impact=14),
                record(3, impact=13), record(4, impact=12)]
        self.assertEqual(select_edition(rows, self.cfg), [rows[0], rows[2]])
        self.assertEqual(rows[1]["ai_detail"]["selection"], "tag_limit")
        self.assertEqual(rows[3]["ai_detail"]["selection"], "group_limit")

    def test_paper_cannot_suppress_the_visible_story_or_lead(self):
        first, paper, visible = record(1), record(2, impact=20), record(3, "news")
        paper["item"]["source_name"] = "HuggingFace Papers"
        with self.assertRaises(RuntimeError):
            select_edition([paper], self.cfg)
        self.assertEqual(select_edition([paper, visible], self.cfg), [visible, paper])
        first["ai_detail"]["event_key"] = paper["ai_detail"]["event_key"]
        self.assertEqual(select_edition([first, paper], self.cfg), [first])

    def test_diversify_close_scores_only(self):
        rows = [record(1), record(2), record(3), record(4, "news", impact=7)]
        self.assertEqual(select_edition(rows, self.cfg), [rows[0], rows[1], rows[3], rows[2]])
        rows[-1] = record(4, "news", impact=6)
        self.assertEqual(select_edition(rows, self.cfg), rows)


@patch.dict("os.environ", {"DEEPSEEK_API_KEY": "fixture"})
@patch("stages.rank.today_str", return_value="2026-12-16")
@patch("stages.rank._fetch_enrichment_map", return_value={})
@patch("stages.rank.make_llm_client")
class RankIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.sb, self.tables = MagicMock(), {}
        self.sb.table.side_effect = lambda t: self.tables.setdefault(t, MagicMock())
        self.display = self.sb.table("display_items")
        self.history = self.sb.table("published_edition_items").select.return_value
        self.history.gte.return_value.lt.return_value.order.return_value.order.return_value.limit.return_value.execute.return_value.data = [
            {"snapshot_date": "2026-12-15", "processed_title": "Yesterday's launch"}]
        self.raw = self.sb.table("raw_items").select.return_value
        self.raw.eq.return_value.in_.return_value.execute.return_value.data = [
            {"id": "1", "published_at": None, "items_content": {"raw_body": "A real test on two GPUs."}},
            {"id": "2", "published_at": "2026-12-15", "items_content": [{"raw_body": "Official price cut to $1."}]}]
        self.cfg = config()

    @staticmethod
    def response(*rows):
        data = MagicMock()
        data.choices[0].message.content = json.dumps({"scores": rows})
        return data

    def test_cross_group_order_real_prompt_and_private_material(self, client, *_):
        call = client.return_value.chat.completions.create
        call.side_effect = [self.response(vote(event_key="tool-test", impact=9)),
                            self.response(vote(event_key="api-price"))]
        result = run_rank(self.sb, self.cfg, candidates=[candidate(1), candidate(2, "HackerNews")])
        self.assertEqual(result["display_count"], 2)
        self.raw.eq.assert_called_once_with("snapshot_date", "2026-12-16")
        self.history.gte.assert_called_once_with("snapshot_date", "2026-12-13")
        self.history.gte.return_value.lt.assert_called_once_with("snapshot_date", "2026-12-16")
        rendered = call.call_args.kwargs["messages"][1]["content"]
        for expected in ["Yesterday's launch", "Official price cut", "raw 2", "draft 2", "2026-12-16"]:
            self.assertIn(expected, rendered)
        self.assertNotRegex(rendered, r"\{(group|edition_date|count|idea_guide|scoring_guide|recent_titles|candidate_text)\}")
        self.assertEqual(json.loads(rendered.splitlines()[-1])["scores"][0]["index"], 1)
        inserted = self.display.insert.call_args.args[0]
        self.assertEqual([(x["rank"], x["processed_item_id"], x["aha_index"]) for x in inserted],
                         [(1, "2", .78), (2, "1", .72)])
        self.assertNotIn("Official price cut", str(inserted))
        self.assertNotIn("Yesterday's launch", str(inserted))

    def test_no_quota_fallback_when_balance_exhausted_or_response_invalid(self, client, *_):
        call = client.return_value.chat.completions.create
        for error in [RuntimeError("Insufficient Balance"), self.response(), self.response(vote(decision="repeat"))]:
            with self.subTest(error=error):
                call.side_effect = [error, error]
                with self.assertRaises(RuntimeError):
                    run_rank(self.sb, self.cfg, candidates=[candidate(1)])
                self.display.delete.assert_not_called()
                self.display.insert.assert_not_called()

    def test_retry_missing_score_then_write_final_decision(self, client, *_):
        call = client.return_value.chat.completions.create
        call.side_effect = [self.response(vote()), self.response(vote(), vote(2, decision="unsupported"))]
        run_rank(self.sb, self.cfg, candidates=[candidate(1), candidate(2)])
        self.assertEqual(call.call_count, 2)
        self.assertEqual(len(self.display.insert.call_args.args[0]), 1)
        status = self.tables["processed_items"].update.call_args.args[0]
        self.assertEqual(status["rank_action"], "filtered_by_ai")
        self.assertEqual(status["rank_detail"]["selection"], "unsupported")
