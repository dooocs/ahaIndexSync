import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from stages.deal_claims import verified_claim
from stages.deal_analyst import Analyst, valid_vote
from stages.deal_proposals import admission, apple, jetbrains, psbc, live
from stages.deal_publication import combine, safe_item
from stages.deal_research import run, official_cash
from stages.deal_review import CN
from stages.deal_sources import (FOLLOW_UP, PACK, JB_APPLY, JB_TERMS, allowed, apple_prices,
                                 shop, source_link)

AT = datetime(2026, 12, 16, 4, tzinfo=CN)
JB = {"title": "JetBrains", "content": "Student education license", "url": PACK+"#jetbrains",
      "sub_source_type": "deals_github_education", "deal": {}}
DATA = {JB_APPLY: "大学电子邮件地址 中国大陆高校 学信网 学籍验证报告 续期",
        JB_TERMS: "免费获取 IntelliJ IDEA Ultimate 不能用于商业工作"}
BANK = {"title": "肯德基优惠", "content": "周六代金券", "sub_source_type": "deals_psbc",
        "url": "https://www.psbc.com/cn/grfw/xyk/tyhd/qgthhd/01.html", "deal": {}}
BODY = ("活动对象 邮储信用卡持卡人 活动时间 2026年12月1日00:00:00至2027年2月28日23:59:59 "
        "指定肯德基门店 天天减 活动1：每月1日 肯德基APP 支付宝 已绑定的邮储信用卡 满36元减6元 每月限享1次 "
        "活动2：满1.01减1。其他券需上月消费6000元。名额月初一次性投放。无剩余名额则不显示。")


def fake_get(urls):
    return {u: (DATA.get(u, ""), ()) for u in urls}


def fake_call(prompt):
    items = json.loads(prompt.splitlines()[-1])
    if isinstance(items[0], list):
        return [[x[0], 8, "资格"] for x in items]
    return [{"id": x["id"], "recommend": True, "points": [20, 22, 18, 7, 8, 6],
             "evidence": "中国大陆高校", "reason": "已核对学校认证方式"} for x in items]


class ResearchTests(unittest.TestCase):
    def test_no_model_links_or_fake_quotes(self):
        self.assertTrue(allowed(JB_TERMS))
        for url in ("https://www.apple.com.cn@localhost/a","https://www.apple.com.cn.evil.org/",
                    "https://127.0.0.1/", "http://www.apple.com.cn/", "https://www.apple.com.cn/?code=x",
                    "https://www.apple.com.cn:1234/", "https://www.apple.com.cn/\\foo"):
            self.assertFalse(allowed(url))
        self.assertFalse(source_link(dict(BANK, url=JB_TERMS)))
        vote = fake_call('[{"id":1}]')[0]
        self.assertFalse(valid_vote(vote, {"evidence": "完全不同的网站"}))
        self.assertFalse(valid_vote(dict(vote, points=[99]*6), {"evidence": "中国大陆高校"}))

    def test_education_eligibility_needs_dual_sources(self):
        self.assertIsNone(jetbrains(JB, {JB_TERMS: DATA[JB_TERMS]}))
        self.assertIsNone(jetbrains(dict(JB, url=PACK+"#other"), DATA))
        self.assertIn("商业", jetbrains(JB, DATA)["research"]["caution"])

    def test_prices_must_be_current_unambiguous_and_lower(self):
        self.assertEqual(apple_prices("iPad 深入探索 RMB 3799 起 iPad 深入探索 RMB 3999 起"), {})
        pages = {shop("mac", False): "MacBook Air 深入探索 RMB 9999 起",
                 shop("mac", True): "中国大陆 教育选购 高校学生 教职员工 MacBook Air 深入探索 RMB 9249 起"}
        self.assertIsNone(apple("mac", ["iMac"], pages))
        self.assertIn("¥9,249", apple("mac", ["MacBook Air"], pages)["benefit"])
        pages[shop("mac", False)] = "MacBook Air 深入探索 RMB 9099 起"
        self.assertIsNone(apple("mac", ["MacBook Air"], pages))

    def test_conditional_offer_separates_tiers_and_expires(self):
        offer = psbc(BANK, BODY, AT)
        self.assertIn("36", offer["benefit"])
        self.assertNotIn("6000", str(offer))
        self.assertIsNone(psbc(BANK, BODY, AT + timedelta(days=80)))
        self.assertIsNone(psbc(BANK, BODY.replace("每月限享1次",""), AT))
        self.assertIsNone(psbc(BANK, BODY.replace("满36元减6元", "抽奖满36元减6元"), AT))

    def test_admission_requires_two_matching_notices_and_current_dates(self):
        row = dict(title="千岛湖景区门票")
        a, b = FOLLOW_UP["千岛湖"]
        body = "2026年11月1日至2027年3月31日，千岛湖景区（含中心湖区、东南湖区）大门票实行全免，景区游船艇交通费用同步实行7折优惠。"
        pages = {a: body+"杭州发布 淳安发布 千旅集团", b: body}
        self.assertIn("另计", admission(row, pages, AT)["research"]["caution"])
        self.assertFalse(admission(row, {a: pages[a]}, AT))
        self.assertFalse(admission(row, pages, AT + timedelta(days=180)))
        self.assertFalse(admission(row, {**pages, b: body.replace("2027", "2026")}, AT))

    def test_new_format_must_quote_one_current_issuer_verbatim(self):
        claim = dict(region="浙江省", audience="本行借记卡持卡人", period="2026年12月1日至2026年12月31日",
                     benefit="满100元减20元", action="在指定商家使用本行卡支付")
        article = "适用地区 浙江省，本行借记卡持卡人，2026年12月1日至2026年12月31日，满100元减20元，在指定商家使用本行卡支付"
        source = {BANK["url"]:article}
        self.assertTrue(verified_claim(BANK, source, claim, AT))
        self.assertFalse(verified_claim(BANK, source, dict(claim, benefit="满100元减50元"), AT))
        self.assertFalse(verified_claim(BANK, {PACK:article}, claim, AT))
        self.assertFalse(verified_claim(BANK, {BANK["url"]:article+"，仅受邀客户"}, claim, AT))
        self.assertFalse(verified_claim(BANK, source, claim, AT+timedelta(days=32)))

    def test_new_issuer_discovered_from_aggregator(self):
        lead = dict(BANK, sub_source_type="deals_wool_payments", content="满100元减20元")
        rules = "活动时间 2026年12月1日至2026年12月31日。活动地区 浙江省。活动对象 指定持卡人。满100元减20元。"
        self.assertEqual(official_cash(lead, {BANK["url"]:rules}, AT)["url"], BANK["url"])
        self.assertIsNone(official_cash(lead, {BANK["url"]:rules.replace("20元","50元")}, AT))
        self.assertIsNone(official_cash(lead, {PACK:rules}, AT))

    def test_high_score_alone_cannot_publish_and_restrictions_win(self):
        for row in [dict(JB, content="仅限美国居民"), dict(JB, content="免费试用"),
                    dict(JB, title="已领完"), dict(JB, deal={"ends_on":"2026-12-14"}),
                    dict(JB, content="自动续费"), dict(JB, url=PACK+"#stripe")]:
            self.assertFalse(run([row], AT, {}, Analyst(AT, call=fake_call), fake_get)[0])
        def no_terms(urls):
            return {u: (DATA[JB_APPLY], ()) for u in urls}
        offers, audit, stats = run([JB], AT, {}, Analyst(AT, call=fake_call), no_terms)
        self.assertEqual(stats["scored"], 1)
        self.assertFalse(offers)

    def test_dedup_and_ttl_reuse_and_changed_evidence(self):
        with TemporaryDirectory() as temp:
            cache = Path(temp)/"cache.json"
            engine = Analyst(AT, cache, fake_call)
            offers, decisions, _ = run([JB, JB], AT, {}, engine, fake_get)
            self.assertEqual([d["status"] for d in decisions], ["入选", "重复"])
            self.assertTrue(safe_item(offers[0], AT))
            self.assertFalse(live(offers[0], AT + timedelta(days=7)))
            engine.save()
            self.assertEqual(run([JB], AT, {}, Analyst(AT, cache, fake_call), fake_get)[2]["calls"], 0)
            self.assertEqual(run([JB], AT+timedelta(days=8), {}, Analyst(AT+timedelta(days=8), cache, fake_call), fake_get)[2]["calls"], 2)
            def changed(urls):
                return {k:(v[0]+" 更新",()) for k,v in fake_get(urls).items()}
            self.assertEqual(run([JB], AT, {}, Analyst(AT, cache, fake_call), changed)[2]["calls"], 1)

    def test_retry_only_unverifiable_evidence(self):
        calls = []
        def respond(prompt):
            calls.append(prompt)
            rows = fake_call(prompt)
            if len(calls) == 2:
                rows[0]["evidence"] = "并未出现在官方网页"
            return rows
        self.assertTrue(run([JB], AT, {}, Analyst(AT, call=respond), fake_get)[0])
        self.assertEqual(len(calls), 3)

    def test_do_not_publish_on_missing_votes_or_old_snapshot(self):
        offers, decisions, stats = run([JB], AT, {}, Analyst(AT, call=fake_call), fake_get)
        old = dict(collectedAt=AT.isoformat(), offers=offers)
        current = dict(collectedAt=(AT+timedelta(hours=1)).isoformat(), offers=[])
        self.assertEqual(combine(dict(current), old, [], stats, AT+timedelta(hours=1))["offers"], offers)
        with self.assertRaises(ValueError):
            combine(dict(current), old, [dict(decisions[0], status="不入选")], dict(stats, proven=0), AT)
        self.assertEqual(combine(dict(current), old, [dict(decisions[0], status="不入选")], stats, AT)["offers"], [])
        with self.assertRaises(ValueError):
            combine(old, current, decisions, stats, AT)
        with self.assertRaises(ValueError):
            combine(old, {}, decisions, dict(stats, scored=0), AT)
        self.assertFalse(safe_item(dict(offers[0], secret="private"), AT))
        self.assertFalse(safe_item(dict(offers[0], url="https://example.net"), AT))
