from datetime import datetime
import unittest
from unittest.mock import MagicMock, patch

from pipeline.config_loader import PipelineConfig, RankGroupConfig, TagSlotConfig
from stages.deal_evidence import azure_terms_match
from stages.deal_review import AZURE_URL, CN, evaluate
from stages.rank import run_rank


AT = datetime(2026, 12, 14, 10, tzinfo=CN)


def offer(source, title, url, body, **details):
    return dict(sub_source_type="deals_" + source, title=title, url=url, content=body, deal=details)


def epic(**details):
    terms = dict(region="CN", kind="giveaway", benefit="限时免费", original_price_text="¥68",
                 expires_at="2026-12-21T10:00:00+08:00")
    terms.update(details)
    return offer("epic_free", "游戏", "https://store.epicgames.com/zh-CN/p/game", "七天内领取，永久入库", **terms)


def coupon(region="全国部分城市", **details):
    return offer("meituan", "闪购满30减8", "https://source.meituan.com/offer/123", "满30减8元。领券后在活动页面下单。",
                 region=region, ends_on="2026-12-15", **details)


class DealReviewTests(unittest.TestCase):
    def test_dec14_three_previously_published_offers(self):
        azure = offer("azure_student", "Azure 学生优惠", AZURE_URL, "凭学校邮箱可申请 100 美元额度")
        trial = offer("tencent_cloud", "轻量应用服务器 2核4G", "https://cloud.tencent.com/act/pro/free#trial-abc",
                      "个人已认证，免费试用7天", kind="trial")
        offers, audit = evaluate([azure, trial, coupon()], AT, {"azure": True})
        self.assertEqual([a["status"] for a in audit], ["入选", "不入选", "待核实"])
        self.assertEqual([o["category"] for o in offers], ["长期权益"])
        self.assertIn("中国大陆", offers[0]["eligibility"])
        self.assertIn("全日制", offers[0]["terms"])
        self.assertEqual(evaluate([azure], AT, {})[0], [])
        self.assertNotEqual(offers[0]["evidenceUrl"], offers[0]["url"])

    def test_azure_worldwide_number_alone_is_insufficient(self):
        terms = "$100 12 months 18 or older full-time email address 140 countries two-year or four-year credit card is not required"
        region = "China is included in the 140 countries."
        self.assertTrue(azure_terms_match(terms, region))
        self.assertFalse(azure_terms_match(terms, "140 countries worldwide"))
        self.assertFalse(azure_terms_match(terms.replace("$100", "$10"), region))

    def test_expiry_timezone_and_seven_day_claim_distinct_from_trial(self):
        rows = [epic(), epic(expires_at=AT.isoformat()), epic(starts_at="2026-12-15T00:00:00+08:00"),
                epic(expires_at="2026-12-20T09:00:00"), epic(original_price_text="-8"), epic(region="US")]
        offers, audit = evaluate(rows, AT, {})
        self.assertEqual(len(offers), 1)
        self.assertEqual([v["status"] for v in audit], ["入选", "不入选", "不入选", "待核实", "待核实", "待核实"])

    def test_account_cost_and_uncertain_benefits(self):
        bodies = ["仅限美国居民", "US residents only", "US billing address required", "需要美国信用卡",
                  "免费7天后收费", "自动续费", "抽奖", "已抢光"]
        rows = [dict(epic(), content=text) for text in bodies]
        self.assertEqual([a["status"] for a in evaluate(rows, AT, {})[1]], ["不入选"] * len(rows))

    def test_local_coupon_amount_geography_threshold_and_duplicate(self):
        r = coupon("上海市", conditions="每人一次，在参与商家下单时使用")
        detail = "参与入口 在活动页点击领取满30减8元券 覆盖范围 上海市 覆盖城市 上海 热门亮点 活动规则 1 每人仅限一次 权益说明"
        evidence = {"issuer": {r["url"]: detail}}
        self.assertFalse(evaluate([r], AT, {})[0])
        self.assertFalse(evaluate([r], AT, {"issuer": {r["url"]: detail + " 领取入口需在App内核实"}})[0])
        offers, audit = evaluate([r, r, dict(r, content="满30减8元或满100减50元"),
                                  dict(r, title="最高满30减8元"), dict(r, url="https://source.meituan.com.evil.test/a")], AT, evidence)
        self.assertEqual(len(offers), 1)
        self.assertEqual((offers[0]["eligibility"], offers[0]["benefit"]), ("上海市", "满 30 元减 8 元"))
        self.assertEqual([a["status"] for a in audit], ["入选", "重复", "待核实", "待核实", "待核实"])

    def test_official_issuer_article_must_identify_audience_dates_and_discount(self):
        url = "https://www.abchina.com/cn/abc.html"
        r = offer("abchina", "冬季消费券", url, "冬季消费券")
        terms = "活动时间：2026年12月10日至2026年12月20日。活动地区：浙江省。活动对象：农行浙江分行信用卡持卡人。满100元减10元。"
        offers, _ = evaluate([r], AT, {"issuer": {url: terms}})
        self.assertEqual(offers[0]["eligibility"], "浙江省")
        self.assertIn("信用卡持卡人", offers[0]["terms"])
        for incomplete in (terms.replace("浙江省。","部分城市。"), terms.replace("满100元减10元", "最高立减100元"), ""):
            self.assertEqual(evaluate([r], AT, {"issuer": {url: incomplete}})[0], [])

    def test_app_needs_both_a_real_old_price_and_live_zero_yuan_in_china(self):
        url = "https://zw.applecompare.com/free/app/123456789"
        r = offer("ios_cn", "测试 App", url, "应用限免", region="CN", original_price_text="¥18", benefit="限免")
        app = dict(trackViewUrl="https://apps.apple.com/cn/app/example/id123456789", price=0, currency="CNY", trackName="示例")
        def approved(row, data):
            return evaluate([row], AT, {"apps": {"123456789": data}})[0]
        self.assertEqual(len(approved(r, app)), 1)
        self.assertFalse(approved(dict(r, deal={**r["deal"], "original_price_text": "$5.99"}), app))
        self.assertFalse(approved(r, dict(app, description="必须订阅才能使用")))
        for changed in (dict(app, price=3), dict(app, currency="USD"), dict(app, trackViewUrl="https://apps.apple.com/cn/app/id999")):
            self.assertFalse(approved(r, changed))
        self.assertFalse(approved(dict(r, title="内购限免"), app))
        self.assertFalse(approved(dict(r, deal={**r["deal"], "original_price_text": "原价未知"}), app))

    def test_every_candidate_gets_a_reason_and_no_fillers(self):
        rows = [{}, dict(epic(), content=""), coupon()]
        offers, decisions = evaluate(rows, AT, {})
        self.assertFalse(offers)
        self.assertTrue(all(d["status"] == "待核实" and d["reason"] for d in decisions))
        self.assertEqual(len(decisions), len(rows))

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
