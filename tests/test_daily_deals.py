from datetime import date, datetime
import unittest
from unittest.mock import MagicMock, patch

from pipeline.config_loader import PipelineConfig, RankGroupConfig, TagSlotConfig
from stages.daily_deals import CN, FIRST_EDITION, preview_deals, save_deals, select_deals
from stages.rank import run_rank


AT = datetime(2026, 12, 14, 2, tzinfo=CN)


def offer(name="1", **info):
    return {
        "sub_source_type": "deals_epic_free",
        "title": f"游戏 {name}", "content": "限时免费",
        "url": f"https://store.epicgames.com/zh-CN/p/{name}",
        "deal": {"verified": False, "benefit": "限时免费", "expires_at": "2026-12-16T02:00:00Z", **info},
    }


def candidates():
    return [
        offer(), offer("2"),
        dict(offer(), sub_source_type="deals_apple_edu", title="iPad", url="https://www.apple.com.cn/cn-edu/",
             deal={"conditions": "教育优惠价", "price_text": "RMB 2222 起"}),
        dict(offer(), sub_source_type="deals_tencent_cloud", title="云服务器", content="试用",
             url="https://cloud.tencent.com/act/pro/free", deal={"conditions": "个人认证", "benefit": "1个月"}),
        dict(offer(), sub_source_type="deals_github_education", title="IDE", content="IDE\nOne year free",
             url="https://education.github.com/pack#ide", deal={"conditions": "GitHub Student Developer Pack"}),
    ]


class DailyDealsTests(unittest.TestCase):
    def test_three_distinct_sources_no_raw_payload_and_stable_order(self):
        picks = select_deals(candidates(), AT, [])
        self.assertEqual(picks, select_deals(list(reversed(candidates())), AT, []))
        self.assertEqual([p["title"] for p in picks], ["游戏 1", "云服务器", "IDE"])
        self.assertEqual(picks[0]["ends"], "2026-12-16 10:00")
        self.assertTrue(all(set(p) == {"title", "url", "source", "detail", "ends"} for p in picks))
        self.assertEqual(select_deals([offer(), offer("3")], AT, []), picks[:1])

    def test_invalid_or_expired_offers_are_not_used_to_fill_quota(self):
        rows = [
            {}, dict(offer(), url="https://store.epicgames.com@other.example/game"),
            dict(offer(), url="javascript:alert(1)"), dict(offer(), title="已抢光"),
            dict(offer(), sub_source_type="deals_untrusted"), dict(offer(), deal={}),
            offer(starts_on="2026-12-15"), offer(ends_on="2026-12-13"), offer(ends_on="bad"),
            offer(expires_at="2026-12-13T18:00:00Z"), offer(starts_at="2026-12-14T03:00:00+08:00"),
            offer(expires_at="2026-12-16T10:00:00"),
        ]
        self.assertEqual(select_deals(rows, AT, []), [])
        self.assertEqual(len(select_deals(rows + [offer()], AT, [])), 1)

    def test_preview_excludes_recent_picks_and_the_normal_edition(self):
        sb = MagicMock()
        query = sb.rpc.return_value.in_.return_value.order.return_value.order.return_value
        query.range.return_value.execute.return_value.data = candidates()
        recent = sb.table.return_value.select.return_value.gte.return_value.lt.return_value
        recent.execute.return_value.data = [{"deal_picks": [{"title": "游戏 1"}, {"title": "游戏 2"}]}]
        picks = preview_deals(sb, FIRST_EDITION, [{"original_url": candidates()[3]["url"]}])
        self.assertEqual([p["title"] for p in picks], ["IDE", "iPad"])
        sb.rpc.assert_called_once_with("sync_daily_deal_candidates", {"p_date": "2026-12-14"})
        sb.table.return_value.update.assert_not_called()

    def test_retry_preserves_saved_selection_and_skips_previous_editions(self):
        sb = MagicMock()
        self.assertEqual(save_deals(sb, date(2026, 12, 13), []), 0)
        sb.table.assert_not_called()
        table = sb.table.return_value
        saved = table.select.return_value.eq.return_value.execute.return_value
        saved.data = [{"deal_picks": None}]
        result = table.update.return_value.eq.return_value.is_.return_value.select.return_value.execute.return_value
        picks = select_deals([offer()], AT, [])
        result.data = [{"deal_picks": picks}]
        with patch("stages.daily_deals.preview_deals", return_value=picks) as preview:
            self.assertEqual(save_deals(sb, FIRST_EDITION, []), 1)
            saved.data = result.data
            self.assertEqual(save_deals(sb, FIRST_EDITION, []), 1)
            preview.assert_called_once()
        table.update.assert_called_once_with({"deal_picks": picks})
        table.update.return_value.eq.assert_called_once_with("snapshot_date", "2026-12-14")
        table.update.return_value.eq.return_value.is_.assert_called_once_with("deal_picks", "null")

    @patch("stages.rank.today_str", return_value="2026-12-14")
    @patch("stages.rank._fetch_enrichment_map", return_value={})
    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "fixture"})
    def test_deals_cannot_take_a_regular_place_even_through_another_tag(self, *_):
        sb = MagicMock()
        tables = {}
        sb.table.side_effect = lambda name: tables.setdefault(name, MagicMock())
        cfg = PipelineConfig(
            rank_groups=[RankGroupConfig("news", ["site"], 2, False, 1)],
            tag_slots=[TagSlotConfig("deal", 1, 45), TagSlotConfig("macro", 1, 45)],
        )
        items = [dict(item_id=k, source_name="site", content_type="news", original_url="https://example.org/"+k,
                      aha_index=0.8, processed_title=k) for k in ("offer", "A", "B")]
        records = [
            dict(item=item, selected=False, ai_score=99-i, tags=["deal", "macro"] if i == 0 else [])
            for i, item in enumerate(items)
        ]
        with patch.object(PipelineConfig, "get_prompt", return_value=object()), \
             patch("stages.rank._score_batch_with_llm", return_value=records):
            stats = run_rank(sb, cfg, candidates=items)
        self.assertEqual(stats["display_count"], 2)
        rows = tables["display_items"].insert.call_args.args[0]
        self.assertEqual([(r["rank"], r["processed_item_id"]) for r in rows], [(1, "A"), (2, "B")])
