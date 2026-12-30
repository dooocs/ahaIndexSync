import gzip
import json
import unittest
from datetime import datetime, timedelta
from urllib.error import HTTPError
from stages.free_resources import (Article, decode, PLANS, CN, TTL, checked_url, compact,
                                   collect, merge, record)


class FreeResources(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 16, 8, 0, tzinfo=CN)
        self.docs = {d.url: compact("|".join(d.anchors)) for p in PLANS
                     for d in (p.terms, p.identity, p.access)}
        self.first, self.checks = collect(self.now, self.docs.__getitem__)

    def test_compressed_documents(self):
        body = "免费额度".encode()
        self.assertEqual(decode(gzip.compress(body)), "免费额度")
        self.assertEqual(decode(gzip.compress(body), "gzip"), "免费额度")
        with self.assertRaises(ValueError):
            decode(gzip.compress(b"0" * 4_000_001))

    def test_verified_groups(self):
        self.assertEqual(len(self.first["offers"]), len(PLANS))
        self.assertEqual({p.group for p in PLANS}, {"api", "saas", "host"})
        for doc in self.docs:
            checked_url(doc)
        for d in self.checks:
            self.assertEqual(len(d["proofs"]), 3)
        self.assertNotIn("sha256", json.dumps(self.first))

    def test_each_document_is_required(self):
        p = PLANS[0]
        for doc in (p.terms, p.identity, p.access):
            current, checks = collect(self.now, {**self.docs, doc.url: "中文网站 免费使用"}.get)
            self.assertEqual(checks[0]["status"], "rejected")
            self.assertNotIn(p.id, [o["id"] for o in current["offers"]])

    def test_withdrawn_terms_do_not_survive(self):
        p = PLANS[0]
        for tag in ("仅限海外", "免费额度已取消", "中国大陆用户不可注册", "仅限试用", "强制自动续费",
                    "Not available in Mainland China", "Excluding China", "US residents only",
                    "Work email required", "Free trial only"):
            current, checks = collect(self.now, {**self.docs, p.terms.url: self.docs[p.terms.url]+compact(tag)}.get)
            out = merge(current, checks, self.first, self.now)
            self.assertNotIn(p.id, [o["id"] for o in out["offers"]])

    def test_negative_identity_beats_valid_pricing(self):
        p = PLANS[0]
        for reason in ("停止向中国大陆用户提供", "中国内地不可用", "仅支持企业实名"):
            docs = {**self.docs, p.identity.url: self.docs[p.identity.url]+reason}
            _, checks = collect(self.now, docs.get)
            self.assertEqual(checks[0]["status"], "rejected")

    def test_missing_proof_and_replay(self):
        with self.assertRaises(ValueError):
            merge(self.first, self.checks, self.first, self.now+timedelta(hours=2))
        self.checks[0]["proofs"].pop()
        with self.assertRaises(ValueError):
            merge(self.first, self.checks, self.first, self.now)

    def test_independent_timeout_and_expiration(self):
        del self.docs[PLANS[0].terms.url]
        for offset in (timedelta(hours=4), TTL):
            now = self.now + offset
            current, checks = collect(now, self.docs.__getitem__)
            self.assertEqual(len(current["offers"]), len(PLANS)-1)
            out = merge(current, checks, self.first, now)
            self.assertEqual(record(PLANS[0], self.now) in out["offers"], offset < TTL)

    def test_deleted_source_and_tampering(self):
        def gone(url):
            if url == PLANS[0].terms.url:
                raise HTTPError(url, 410, "", {}, None)
            return self.docs[url]
        current, checks = collect(self.now, gone)
        self.assertEqual(checks[0]["status"], "rejected")
        current["offers"][0]["url"] = "https://invalid.example/"
        with self.assertRaises(ValueError):
            merge(current, checks, self.first, self.now)

    def test_hidden_evidence_and_unsafe_links(self):
        parser = Article()
        parser.feed("<script>free</script><nav>free</nav><p>paid</p>")
        self.assertEqual(parser.words, ["paid"])
        for link in ("https://example.org/", "http://cloud.tencent.com/", "https://help.aliyun.com/?key=1"):
            with self.assertRaises(ValueError):
                checked_url(link)
