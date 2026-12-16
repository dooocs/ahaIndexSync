from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from stages.deal_queue import choose, key, load, finish
from stages.deal_sources import PACK
from tests.test_deal_research import AT, JB, BANK


def schedule(rows, cache, n, now=AT, active=()):
    audit = [dict(status="待核实") for r in rows]
    selected = choose(rows, audit, {}, {i:[7,"资格"] for i in range(len(rows))},
                      now, cache, active, n)
    return selected, audit


class QueueTests(unittest.TestCase):
    def test_no_fixed_five_and_issuer_refresh_outside_slots(self):
        rows = [dict(JB,url=PACK+"#s"+str(i),title="Test "+str(i)) for i in range(20)]
        picks, _ = schedule(rows+[BANK,JB], {}, 10)
        self.assertEqual(len(picks),12)
        self.assertTrue({20,21}.issubset(picks))
        rows.append(dict(BANK,title="新一轮活动"))
        self.assertIn(20,schedule(rows,{},2)[0])

    def test_rotation_changed_retry_expired(self):
        rows = [dict(JB,url=PACK+"#s"+str(i)) for i in range(8)]
        cache = {}
        ids, audit = schedule(rows, cache, 6)
        with TemporaryDirectory() as temp:
            path=Path(temp)/"seen"
            stats=finish(rows,audit,ids,dict.fromkeys(ids[1:]),cache,AT,path)
            self.assertEqual(stats["firstInvestigations"],5)
            cache=load(path,AT)
        self.assertFalse(set(ids) & set(schedule(rows,cache,6)[0]))
        self.assertIn(ids[0],schedule(rows,cache,8,AT+timedelta(hours=7))[0])
        rows[ids[2]]["content"]="条款变更"
        self.assertIn(ids[2],schedule(rows,cache,8)[0])
        self.assertEqual(len(schedule(rows,cache,8,AT+timedelta(days=1))[0]),8)

    def test_active_recheck_and_reposts(self):
        entry=dict(BANK,sub_source_type="deals_v2ex",title="首发",url="https://www.v2ex.com/t/1")
        repost=dict(entry,url="https://www.v2ex.com/t/2")
        third=dict(entry,url="https://www.v2ex.com/t/3",deal={"ends_on":"2027-01-01"})
        rows=[entry,repost,third]
        picks,audit=schedule(rows,{},10)
        self.assertEqual(set(picks),{0,2})
        self.assertEqual(audit[1]["status"],"重复")
        self.assertEqual(schedule([entry],{},0,active={key(entry)})[0],[0])

    def test_unmapped_not_unavailable(self):
        self.assertEqual(schedule([dict(BANK, title="普通活动",url="https://example.org/")],{},5)[1][0]["queue"],"unmapped")


class CouponTests(unittest.TestCase):
    def test_bundle_requires_current_national_listing_and_specific_terms(self):
        from stages.deal_bundles import bundle, NATIONAL, MEITUAN, LABEL, REQUIRED
        row = dict(sub_source_type="deals_cib",url=MEITUAN)
        text = LABEL + " 2026年11月15至2026年12月31日 " + " ".join(REQUIRED)
        pages = {NATIONAL:"全国优惠活动 2026-11-15 "+LABEL, MEITUAN:text}
        offer = bundle(row,pages,AT)
        self.assertIn("每单限一张",offer["terms"])
        self.assertIn("面额合计",offer["research"]["caution"])
        self.assertFalse(bundle(row,{MEITUAN:text},AT))
        self.assertFalse(bundle(row,pages,AT+timedelta(days=16)))
        self.assertFalse(bundle(dict(row,sub_source_type="deals_mfzy"),pages,AT))
        for altered in (text+"已暂停",text.replace("每单仅可用","每单不限"),
                        text.replace("每日名额不设上限","限量"),text.replace("88元","80元")):
            self.assertFalse(bundle(row,{**pages,MEITUAN:altered},AT))


class ReviewCandidates(unittest.TestCase):
    def test_unverified_deals_never_reuse_verified_fields(self):
        from stages.deal_candidates import deal_candidates
        d=dict(status="待核实", reason="缺少证据", assessment="内部审核摘要",priority=1)
        c=dict(JB,title='Example',url=PACK+'#example')
        items=deal_candidates([c,c],[d,d],AT,AT)
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]['group'],'edu')
        self.assertNotIn('内部审核摘要',str(items))
        self.assertNotIn('reviewedAt',items[0])
        self.assertNotIn('claim',items[0])
        self.assertFalse(deal_candidates([c],[dict(d,status="入选")],AT,AT))
        self.assertFalse(deal_candidates([c],[dict(d,status="重复")],AT,AT))

    def test_hard_exclusions_and_deadlines_survive(self):
        from stages.deal_candidates import deal_candidates
        d=dict(status="待核实",reason="缺证")
        for r in [dict(BANK,title="MacBook Pro 教育价"), dict(BANK,content="仅限美国用户"),
                  dict(BANK,title="免费试用7天"), dict(BANK,title="电话 13800000000"),
                  dict(BANK,url="https://not-a-bank.example/"),dict(BANK,url=BANK["url"]+"?code=123"),
                  dict(BANK,deal={"ends_on":"2026-12-15"}),dict(BANK,_observed=(AT-timedelta(days=2)).isoformat())]:
            self.assertFalse(deal_candidates([r],[d],AT,AT))
        end=AT+timedelta(minutes=10)
        row=dict(BANK,deal={"expires_at":end.isoformat()})
        self.assertEqual(deal_candidates([row],[d],AT,AT)[0]['until'],int(end.timestamp()*1000))
