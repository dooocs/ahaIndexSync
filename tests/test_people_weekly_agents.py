from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest

from pipeline.people_weekly import main as people_weekly_cli_main
from stages.people_agents import (
    DELIVERABLE_TO_CATEGORY,
    FEATURED_LIMIT,
    PersonCandidateLead,
    PersonDossierWriterAgent,
    PersonScoutAgent,
    PersonTagBundle,
    PersonTaggerAgent,
    PersonVerifierAgent,
    WeeklyLifecycleCurator,
    compute_person_score,
    derive_top_category,
    is_disqualified_lead,
    run_weekly_people_pipeline,
    validate_person_dossier,
    validate_tag_bundle,
)
from stages.people_agents.agents import CN, extract_clean_work_name, is_non_human_entity
from stages.people_agents.schema import clean_public_https_url
from stages.people_agents.sources import _extract_readable_html_snippet
from stages.people_agents.sources import (
    DeliverableProbeResult,
    parse_rss_items,
    probe_deliverable_health,
)
from stages.public_contract_guard import validate_people_weekly_catalog


def _ok_probe(url: str) -> DeliverableProbeResult:
    return DeliverableProbeResult(
        url=url,
        reachable=True,
        status_code=200,
        hijacked_or_parked=False,
        snippet="Independent developer shipping verified production tools for small engineering teams.",
    )


class PeopleWeeklyAgentsTests(unittest.TestCase):
    def test_6d_tag_schema_derives_three_categories_deterministically(self):
        self.assertEqual(derive_top_category("software_saas_app"), "独立开发者")
        self.assertEqual(derive_top_category("open_source_tool"), "独立开发者")
        self.assertEqual(derive_top_category("newsletter_media"), "内容社区")
        self.assertEqual(derive_top_category("podcast_video"), "内容社区")
        self.assertEqual(derive_top_category("community_network"), "内容社区")
        self.assertEqual(derive_top_category("digital_asset"), "内容社区")
        self.assertEqual(derive_top_category("consulting_design"), "其他")
        self.assertEqual(derive_top_category("offline_shop_craft"), "其他")
        self.assertEqual(derive_top_category("career_transition"), "其他")
        self.assertEqual(derive_top_category("body_personal_os"), "其他")
        self.assertEqual(set(DELIVERABLE_TO_CATEGORY.values()), {"独立开发者", "内容社区", "其他"})

        bundle = PersonTagBundle(
            deliverable="podcast_video",
            org_scale="opc_solo",
            proof_level="tier2_cross_interview",
            stage="S2_fulltime_closed_loop",
            origins=("non_cs_self_taught",),
            market="cn",
            freshness="active_growing",
            updated_at="2026-12-27",
        )
        raw = bundle.to_dict()
        self.assertEqual(raw["category"], "内容社区")
        ok, _ = validate_tag_bundle(raw)
        self.assertTrue(ok)

        tampered = {**raw, "category": "独立开发者"}
        ok_bad, reason = validate_tag_bundle(tampered)
        self.assertFalse(ok_bad)
        self.assertIn("category_deliverable_mismatch", reason)

    def test_anti_spam_and_ssrf_rss_guards(self):
        self.assertTrue(is_disqualified_lead("AI 副业训练营", "带你轻松月入过万，加微领资料")[0])
        self.assertTrue(is_disqualified_lead("Acme AI raises $45M Series B funding", "Enterprise round")[0])
        self.assertTrue(is_disqualified_lead("MacBook Air M5 教育优惠", "高校直减")[0])
        self.assertFalse(is_disqualified_lead("Show HN: LogLite", "Built solo reaching $4,200 MRR")[0])

        # XXE entity declaration must be rejected immediately
        xxe_xml = """<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&xxe;</title><link>https://example.com/a</link></item></channel></rss>"""
        self.assertEqual(parse_rss_items(xxe_xml, "rss_test"), [])

        # Valid RSS 2.0 & Atom parsing filters out non-HTTPS links
        rss_xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item><title>独立播客第 42 期：一人 SaaS 复盘</title><link>https://sspai.com/post/99999</link><description>讲述如何从零跑通订阅闭环</description><author>阿泽</author></item>
          <item><title>Insecure HTTP</title><link>http://sspai.com/post/1</link></item>
        </channel></rss>"""
        parsed = parse_rss_items(rss_xml, "sspai_matrix")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["author_id"], "阿泽")

        # Private/loopback & non-HTTPS deliverable probes fail closed without network socket open
        self.assertEqual(probe_deliverable_health("http://example.com").error, "non_https")
        self.assertEqual(probe_deliverable_health("https://localhost/test").error, "non_https")
        self.assertEqual(probe_deliverable_health("https://127.0.0.1/admin").error, "untrusted_host")
        self.assertEqual(probe_deliverable_health("https://service.local/test").error, "untrusted_host")

        # Corporate / Big-Tech / Brand / Research org entities are blocked from /people
        self.assertTrue(is_non_human_entity("alibaba", "alibaba", "alibaba/open-code-review"))
        self.assertTrue(is_non_human_entity("google-gemini", "google-gemini", "google-gemini/demolab"))
        self.assertTrue(is_non_human_entity("thesysdev", "thesysdev", "thesysdev/openui"))
        self.assertTrue(is_non_human_entity("nextlevelbuilder", "nextlevelbuilder"))
        self.assertTrue(is_non_human_entity("Fermion Research", "fermion-research"))
        self.assertFalse(is_non_human_entity("Daniel Caridi", "ddcaridi", "Kibu"))
        self.assertFalse(is_non_human_entity("方正", "fangzheng-xunji", "训记"))

        # UTM tracking query parameters are stripped while preserving real query IDs
        self.assertEqual(
            clean_public_https_url("https://www.producthunt.com/products/foo?utm_campaign=api&utm_source=ph"),
            "https://www.producthunt.com/products/foo",
        )
        self.assertEqual(
            clean_public_https_url("https://news.ycombinator.com/item?id=42999111&utm_source=x"),
            "https://news.ycombinator.com/item?id=42999111",
        )
        self.assertEqual(
            extract_clean_work_name("Show HN: Microsprite – Free online pixel sprite editor"),
            "Microsprite",
        )
        html_doc = '<html><head><title>Microsprite</title><meta name="description" content="Pixel sprite editor for indie devs"><script>const x = "bundle.js";</script></head><body>Draw frames fast.</body></html>'
        snippet = _extract_readable_html_snippet(html_doc)
        self.assertIn("Pixel sprite editor", snippet)
        self.assertNotIn("bundle.js", snippet)

    def test_watchlist_second_source_promotion_and_incremental_ledger_delta(self):
        now_w1 = datetime(2026, 12, 20, 20, 0, tzinfo=CN)
        now_w2 = datetime(2026, 12, 27, 20, 0, tzinfo=CN)
        now_w3 = datetime(2027, 1, 3, 20, 0, tzinfo=CN)

        empty_prev = {
            "version": 1,
            "checkedAt": "2026-12-13T20:00:00+08:00",
            "featuredLimit": 100,
            "dossiers": [],
            "tagsBySlug": {},
            "evictedSlugs": [],
            "watchlist": [],
        }

        # Week 1: Single-source post (only V2EX host, no standalone product domain yet) -> Watchlist
        cat_w1, dec_w1 = run_weekly_people_pipeline(
            observations=[
                {
                    "sub_source_type": "community_v2ex",
                    "title": "开源并上线了独立笔记同步插件 SyncNote",
                    "url": "https://www.v2ex.com/t/1100111",
                    "content": "一个人用周末写完第一个版本，先把同步延迟压到了 200ms 以内。",
                    "author_id": "chenzhou",
                    "author_url": "",
                    "metrics": {},
                    "extra": {"startup_name": "SyncNote"},
                }
            ],
            previous_catalog=empty_prev,
            now_dt=now_w1,
            probe_fn=_ok_probe,
        )
        self.assertEqual(dec_w1["promoted"], [])
        self.assertEqual(len(cat_w1["watchlist"]), 1)
        self.assertEqual(cat_w1["watchlist"][0]["slug"], "chenzhou")

        # Week 2: Second independent host (TrustMRR + standalone domain) arrives -> Promoted!
        cat_w2, dec_w2 = run_weekly_people_pipeline(
            observations=[
                {
                    "sub_source_type": "trustmrr",
                    "title": "SyncNote — Fast note sync by chenzhou",
                    "url": "https://trustmrr.com/startup/syncnote",
                    "content": "Solo developer chenzhou grew SyncNote to $3,600 MRR with zero employees.",
                    "author_id": "chenzhou",
                    "author_url": "https://x.com/chenzhou",
                    "metrics": {"mrr": 3600, "mrr_added_30d": 900},
                    "extra": {"startup_name": "SyncNote", "website": "https://syncnote.app"},
                }
            ],
            previous_catalog=cat_w1,
            now_dt=now_w2,
            probe_fn=_ok_probe,
        )
        self.assertEqual(dec_w2["promoted"], ["chenzhou"])
        self.assertEqual(cat_w2["watchlist"], [])
        self.assertEqual(cat_w2["tagsBySlug"]["chenzhou"]["category"], "独立开发者")

        # Week 3: Existing dossier hits $6,800 MRR milestone -> Incremental ledger delta applied!
        cat_w3, dec_w3 = run_weekly_people_pipeline(
            observations=[
                {
                    "sub_source_type": "trustmrr",
                    "title": "SyncNote — Fast note sync by chenzhou",
                    "url": "https://trustmrr.com/startup/syncnote",
                    "content": "SyncNote reached $6,800 MRR verified via Stripe.",
                    "author_id": "chenzhou",
                    "author_url": "https://x.com/chenzhou",
                    "metrics": {"mrr": 6800},
                    "extra": {"startup_name": "SyncNote", "website": "https://syncnote.app"},
                }
            ],
            previous_catalog=cat_w2,
            now_dt=now_w3,
            probe_fn=_ok_probe,
        )
        self.assertEqual(dec_w3["updated"], ["chenzhou"])
        updated_dossier = cat_w3["dossiers"][0]
        self.assertEqual(updated_dossier["ledger"]["items"][0]["value"], "$6,800 MRR")
        ok, detail = validate_people_weekly_catalog(cat_w3, now=now_w3, previous_catalog=cat_w2)
        self.assertTrue(ok, detail)

    def test_100_seat_cap_rotates_lowest_scored_thin_cards_before_deep_dossiers(self):
        now_dt = datetime(2026, 12, 27, 20, 0, tzinfo=CN)
        tags_by_slug = {}
        for i in range(FEATURED_LIMIT):
            slug = f"member-{i:03d}"
            tags_by_slug[slug] = {
                "deliverable": "software_saas_app",
                "category": "独立开发者",
                "org_scale": "opc_solo",
                "proof_level": "tier3_self_ledger" if i < 5 else "tier2_cross_interview",
                "stage": "S1_first_revenue_loop",
                "origins": [],
                "market": "cn",
                "freshness": "steady_running",
            }

        prev = {
            "version": 1,
            "checkedAt": "2026-12-20T20:00:00+08:00",
            "featuredLimit": FEATURED_LIMIT,
            "dossiers": [],
            "tagsBySlug": tags_by_slug,
            "evictedSlugs": [],
            "watchlist": [],
        }

        lead = PersonCandidateLead(
            slug="star-founder",
            name="Star Founder",
            role="MetricBox 创始人",
            x_handle="starfounder",
            primary_domain="metricbox.io",
            work_name="MetricBox",
            work_url="https://metricbox.io",
            source_urls=["https://trustmrr.com/startup/metricbox", "https://metricbox.io"],
            evidence_texts={"https://trustmrr.com/startup/metricbox": "MetricBox reached $25,000 MRR as a solo founder SaaS."},
            metrics={"mrr": 25000},
            channels={"trustmrr"},
        )
        tagger = PersonTaggerAgent()
        writer = PersonDossierWriterAgent()
        bundle = tagger.tag_candidate(lead, now_dt.isoformat())
        dossier = writer.build_dossier(lead, bundle, "MetricBox reached $25,000 MRR as a solo founder SaaS", "2026-12-27")
        score = compute_person_score(bundle, distinct_source_count=2)

        curator = WeeklyLifecycleCurator(featured_limit=FEATURED_LIMIT)
        # Protect member-000 as a baseline deep dossier; member-001 (thin card, tier3) should be rotated out!
        catalog, decisions = curator.curate(
            previous_catalog=prev,
            verified_newcomers=[(score, lead, bundle, dossier)],
            delta_dossiers={},
            heartbeat_failures=set(),
            hijacked_slugs=set(),
            watchlisted_leads=[],
            baseline_dossier_slugs={"member-000"},
            now_dt=now_dt,
        )
        self.assertEqual(decisions["activeCount"], FEATURED_LIMIT)
        self.assertIn("star-founder", decisions["promoted"])
        self.assertNotIn("member-000", catalog["evictedSlugs"])
        self.assertIn("member-001", catalog["evictedSlugs"])

        ok, detail = validate_person_dossier(dossier, bundle.to_dict())
        self.assertTrue(ok, detail)

    def test_cli_offline_execution_writes_contract_valid_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "people-review"
            rc = people_weekly_cli_main(["--offline", "--output", str(out_dir)])
            self.assertEqual(rc, 0)
            cat_path = out_dir / "catalog.json"
            dec_path = out_dir / "decisions.json"
            self.assertTrue(cat_path.is_file())
            self.assertTrue(dec_path.is_file())
            catalog = json.loads(cat_path.read_text(encoding="utf-8"))
            ok, detail = validate_people_weekly_catalog(catalog)
            self.assertTrue(ok, detail)


if __name__ == "__main__":
    unittest.main()
