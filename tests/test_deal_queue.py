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
