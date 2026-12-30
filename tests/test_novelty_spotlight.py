import json
import unittest
from unittest.mock import MagicMock

from pipeline.config_loader import PipelineConfig
from stages.novelty_rules import (
    check_novelty_eligibility,
    classify_search_footprint,
    evaluate_repo_freshness,
    extract_novelty_candidate_heuristic,
    is_daily_new_thing_row,
    is_well_known_or_generic_term,
    pin_daily_new_thing_first,
    sanitize_novelty_assessment,
)
from stages.novelty_spotlight import run_novelty_spotlight


class NoveltySpotlightTests(unittest.TestCase):
    def test_well_known_entities_and_generic_terms_are_blocked(self):
        for known in ("Claude Code", "Claude 4", "OpenAI", "LangChain v0.3", "MCP", "Context Engineering", "v1.2.0", "AI Agent"):
            blocked, reason = is_well_known_or_generic_term(known)
            self.assertTrue(blocked, f"expected {known!r} to be blocked, got {reason}")

        for novel in ("SpecKV-Mesh", "zeroclaw", "Promptwire", "acme/agent-wal"):
            blocked, reason = is_well_known_or_generic_term(novel)
            self.assertFalse(blocked, f"expected {novel!r} to be allowed, got {reason}")

    def test_heuristic_extraction_handles_repos_show_hn_and_generic_slugs(self):
        # Generic repo slug falls back to owner/repo so search doesn't query bare "agent"
        generic_repo = extract_novelty_candidate_heuristic({
            "original_url": "https://github.com/acme-labs/agent",
            "content_type": "repo",
            "raw_title": "acme-labs/agent",
        })
        self.assertIsNotNone(generic_repo)
        assert generic_repo is not None
        self.assertEqual(generic_repo["term"], "acme-labs/agent")
        self.assertEqual(generic_repo["search_query"], '"acme-labs/agent"')
        self.assertEqual(generic_repo["novelty_kind"], "new_repo")

        # Distinctive repo slug searches exact repo name
        distinct_repo = extract_novelty_candidate_heuristic({
            "original_url": "https://github.com/acme-labs/zeroclaw",
            "content_type": "repo",
            "raw_title": "acme-labs/zeroclaw",
        })
        assert distinct_repo is not None
        self.assertEqual(distinct_repo["term"], "zeroclaw")
        self.assertEqual(distinct_repo["novelty_kind"], "new_repo")

        # CJK title embedding a novel proper-cased identifier
        cjk_post = extract_novelty_candidate_heuristic({
            "original_url": "https://www.v2ex.com/t/1999999",
            "source_name": "V2EX",
            "content_type": "v2ex_hot",
            "raw_title": "分享创造：开源了一个零拷贝本地记忆总线 Memloom，欢迎拍砖",
        })
        assert cjk_post is not None
        self.assertEqual(cjk_post["term"], "Memloom")

    def test_repo_freshness_rejects_old_or_forked_repos(self):
        ok_new, _, age, created = evaluate_repo_freshness(
            {"created_at": "2026-12-26T12:00:00Z", "fork": False, "stargazers_count": 140, "forks_count": 9},
            reference_date="2026-12-30",
            max_repo_age_days=14,
        )
        self.assertTrue(ok_new)
        self.assertEqual(age, 4)
        self.assertEqual(created, "2026-12-26")

        ok_old, reason_old, _, _ = evaluate_repo_freshness(
            {"created_at": "2025-03-10T00:00:00Z", "fork": False, "stargazers_count": 500, "forks_count": 40},
            reference_date="2026-12-30",
            max_repo_age_days=14,
        )
        self.assertFalse(ok_old)
        self.assertTrue(reason_old.startswith("repo_not_new:"))

        ok_fork, reason_fork, _, _ = evaluate_repo_freshness(
            {"created_at": "2026-12-29T00:00:00Z", "fork": True},
            reference_date="2026-12-30",
        )
        self.assertFalse(ok_fork)
        self.assertEqual(reason_fork, "repo_is_fork")

    def test_eligibility_excludes_papers_tweet_digest_and_curated_lists(self):
        ok_paper, _ = check_novelty_eligibility(
            {"content_type": "hf_papers", "source_name": "HuggingFace Papers", "original_url": "https://huggingface.co/papers/1"},
            reference_date="2026-12-30",
        )
        self.assertFalse(ok_paper)

        ok_awesome, reason_awesome = check_novelty_eligibility(
            {"content_type": "repo", "source_name": "GitHub Search", "raw_title": "user/awesome-mcp-agents", "original_url": "https://github.com/user/awesome-mcp-agents"},
            reference_date="2026-12-30",
        )
        self.assertFalse(ok_awesome)
        self.assertEqual(reason_awesome, "toy_or_curated_list")

    def test_run_novelty_spotlight_elects_single_verified_winner_and_persists_enrichments(self):
        sb = MagicMock()
        tables: dict[str, MagicMock] = {}

        def _get_table(name: str) -> MagicMock:
            if name not in tables:
                tbl = MagicMock()
                tbl.select.return_value.in_.return_value.execute.return_value.data = [
                    {
                        "item_id": "item-new-repo",
                        "raw_body": "Zeroclaw is a 12MB seccomp-bpf isolated local agent kernel written in Rust.",
                        "enriched_body": None,
                    },
                    {
                        "item_id": "item-new-concept",
                        "raw_body": "SpecKV-Mesh introduces decentralized peer-to-peer KV-cache routing over consumer GPUs.",
                        "enriched_body": None,
                    },
                ]
                tables[name] = tbl
            return tables[name]

        sb.table.side_effect = _get_table
        config = PipelineConfig(params={"novelty_spotlight_enabled": True, "novelty_max_workers": 2})

        candidates = [
            {
                "item_id": "item-established",
                "source_name": "HackerNews",
                "content_type": "article",
                "raw_title": "Show HN: TensorPipe – Distributed tensor RPC",
                "processed_title": "分布式张量通信 TensorPipe",
                "summary": "Tensor RPC library",
                "original_url": "https://tensorpipe.example.com",
                "aha_index": 0.92,
                "extra": {},
            },
            {
                "item_id": "item-new-repo",
                "source_name": "GitHub Search",
                "content_type": "repo",
                "raw_title": "acme-labs/zeroclaw",
                "processed_title": "12MB 纯本地沙箱代理内核 zeroclaw",
                "summary": "Rust seccomp-bpf agent sandbox",
                "original_url": "https://github.com/acme-labs/zeroclaw",
                "aha_index": 0.85,
                "raw_metrics": {"stars": 240, "forks": 15},
                "extra": {},
            },
            {
                "item_id": "item-new-concept",
                "source_name": "HackerNews",
                "content_type": "article",
                "raw_title": 'Introducing "SpecKV-Mesh": Peer-to-peer KV routing',
                "processed_title": "新概念 SpecKV-Mesh：无中心显卡 KV 缓存网格",
                "summary": "Decentralized KV routing protocol",
                "original_url": "https://research.acme.dev/2026/12/29/speckv-mesh",
                "aha_index": 0.89,
                "extra": {},
            },
        ]

        def _fake_search(query: str, max_results: int):
            if "TensorPipe" in query:
                return [
                    {"title": "TensorPipe 1", "url": "https://pytorch.org/2022/01/01/tensorpipe", "content": "TensorPipe RPC"},
                    {"title": "TensorPipe 2", "url": "https://github.com/pytorch/tensorpipe", "content": "TensorPipe repo"},
                    {"title": "TensorPipe 3", "url": "https://medium.com/tensorpipe-guide", "content": "TensorPipe tutorial"},
                ]
            if "zeroclaw" in query:
                return [
                    {"title": "acme-labs/zeroclaw", "url": "https://github.com/acme-labs/zeroclaw", "content": "zeroclaw repo"},
                ]
            if "SpecKV-Mesh" in query:
                return []
            return []

        def _fake_repo_meta(owner: str, repo: str):
            return {"created_at": "2026-12-28T00:00:00Z", "fork": False, "stargazers_count": 240, "forks_count": 15}

        def _fake_llm(prompt: str, prompt_cfg):
            if "SpecKV-Mesh" in prompt:
                return {
                    "is_genuine_new_thing": True,
                    "novelty_kind": "new_concept",
                    "term": "SpecKV-Mesh",
                    "one_liner": "跨异构消费级显卡对等共享 KV 缓存的无中心路由协议",
                    "why_new": "首次提出无需中心调度器的异构显卡 KV 网格协议，目前搜索引擎历史 0 收录。",
                    "worthiness_score": 92,
                }
            return {
                "is_genuine_new_thing": True,
                "novelty_kind": "new_repo",
                "term": "zeroclaw",
                "one_liner": "基于 seccomp-bpf 的 12MB 无容器 Agent 安全沙箱内核",
                "why_new": "建仓仅 2 天的原创 Rust 内核级代理沙箱，替代厚重的容器虚拟化方案。",
                "worthiness_score": 84,
            }

        stats = run_novelty_spotlight(
            sb,
            config,
            candidates,
            table_suffix="_test",
            snapshot_date="2026-12-30",
            search_fn=_fake_search,
            repo_meta_fn=_fake_repo_meta,
            llm_fn=_fake_llm,
        )

        self.assertEqual(stats["evaluated"], 3)
        self.assertEqual(stats["footprint_passed"], 2)
        self.assertEqual(stats["verified"], 2)
        self.assertEqual(stats["winner_item_id"], "item-new-concept")
        self.assertEqual(stats["winner_term"], "SpecKV-Mesh")

        # Only the #1 winner has daily_new_thing=True
        concept_cand = next(c for c in candidates if c["item_id"] == "item-new-concept")
        repo_cand = next(c for c in candidates if c["item_id"] == "item-new-repo")
        self.assertTrue(is_daily_new_thing_row(concept_cand))
        self.assertFalse(is_daily_new_thing_row(repo_cand))
        self.assertTrue(repo_cand["extra"]["enrichment"]["novelty"]["is_verified_new_thing"])

        upserted = tables["item_enrichments_test"].upsert.call_args.args[0]
        self.assertEqual(len(upserted), 2)

    def test_pin_daily_new_thing_first_promotes_winner_to_rank_1_and_renumbers(self):
        rows = [
            {"processed_item_id": "a", "rank": 1, "processed_title": "Top Regular Story", "extra": {}},
            {"processed_item_id": "b", "rank": 2, "processed_title": "Second Story", "extra": {}},
            {
                "processed_item_id": "c",
                "rank": 3,
                "processed_title": "Brand New Concept",
                "extra": {"daily_new_thing": True, "enrichment": {"novelty": {"is_daily_new_thing": True, "term": "SpecKV-Mesh"}}},
            },
        ]
        ordered = pin_daily_new_thing_first(rows)
        self.assertEqual([r["processed_item_id"] for r in ordered], ["c", "a", "b"])
        self.assertEqual([r["rank"] for r in ordered], [1, 2, 3])

    def test_sanitize_novelty_assessment_blocks_positive_llm_when_footprint_failed(self):
        failed_fp = classify_search_footprint(
            term="TensorPipe",
            search_query='"TensorPipe"',
            results=[
                {"title": "1", "url": "https://a.com/2022/01/01/tp", "content": "TensorPipe"},
                {"title": "2", "url": "https://b.com/2023/01/01/tp", "content": "TensorPipe"},
                {"title": "3", "url": "https://c.com/2024/01/01/tp", "content": "TensorPipe"},
            ],
            item_url="https://demo.example.com",
            reference_date="2026-12-30",
        )
        self.assertFalse(failed_fp["passed"])
        res = sanitize_novelty_assessment(
            {
                "is_genuine_new_thing": True,
                "novelty_kind": "new_product",
                "term": "TensorPipe",
                "one_liner": "分布式张量传输通道工具",
                "why_new": "试图在搜索已存在大量记录的情况下强行判定为新物种。",
                "worthiness_score": 95,
            },
            footprint=failed_fp,
            fallback_term="TensorPipe",
            fallback_kind="new_product",
        )
        self.assertIsNone(res)

    def test_backfill_promotes_unseen_processed_item_winner_to_rank_1(self):
        from pipeline.backfill_novelty import backfill_novelty_for_edition
        from pipeline.config_loader import PipelineConfig

        class _FakeQuery:
            def __init__(self, rows):
                self._rows = rows
                self.inserted = []
                self.updated = []

            def select(self, *_args, **_kwargs):
                return self

            def eq(self, *_args, **_kwargs):
                return self

            def in_(self, *_args, **_kwargs):
                return self

            def order(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def upsert(self, rows, **_kwargs):
                self.inserted.extend(rows)
                return self

            def insert(self, row):
                self.inserted.append(row)
                return self

            def update(self, payload):
                self.updated.append(payload)
                return self

            def execute(self):
                return unittest.mock.MagicMock(data=list(self._rows))

        display_q = _FakeQuery([
            {
                "id": "uuid-1",
                "processed_item_id": "old-popular",
                "snapshot_date": "2026-12-30",
                "rank": 1,
                "source_name": "HackerNews",
                "content_type": "article",
                "original_url": "https://pytorch.org/blog/tensorpipe",
                "processed_title": "主流成熟框架更新",
                "summary": "老项目更新",
                "aha_index": 0.91,
                "tags": ["Infra"],
                "extra": {},
            }
        ])
        processed_q = _FakeQuery([
            {
                "item_id": "old-popular",
                "snapshot_date": "2026-12-30",
                "source_name": "HackerNews",
                "content_type": "article",
                "original_url": "https://pytorch.org/blog/tensorpipe",
                "raw_title": "Show HN: TensorPipe",
                "processed_title": "主流成熟框架更新",
                "summary": "老项目更新",
                "aha_index": 0.91,
                "tags": ["Infra"],
                "extra": {},
            },
            {
                "item_id": "hidden-gem-repo",
                "snapshot_date": "2026-12-30",
                "source_name": "GitHub Search",
                "content_type": "repo",
                "original_url": "https://github.com/indie-org/nanomesh",
                "raw_title": "indie-org/nanomesh",
                "processed_title": "零配置对等推理网格 nanomesh",
                "summary": "刚建仓 2 天的极简推理网格。",
                "aha_index": 0.74,
                "tags": ["Agent"],
                "raw_metrics": {"stars": 120, "forks": 9},
                "extra": {"created_at": "2026-12-28T10:00:00Z"},
            },
        ])
        raw_q = _FakeQuery([
            {"id": "hidden-gem-repo", "title": "indie-org/nanomesh", "extra": {"created_at": "2026-12-28T10:00:00Z"}, "raw_metrics": {"stars": 120, "forks": 9}},
        ])
        content_q = _FakeQuery([
            {"item_id": "hidden-gem-repo", "raw_body": "nanomesh is a 2-day-old peer inference mesh."},
        ])
        ie_q = _FakeQuery([])
        tables = {
            "raw_items_test": raw_q,
            "processed_items_test": processed_q,
            "display_items_test": display_q,
            "items_content_test": content_q,
            "item_enrichments_test": ie_q,
        }
        sb = unittest.mock.MagicMock()
        sb.table.side_effect = lambda name: tables[name]

        def _search(q: str, _n: int):
            if "nanomesh" in q.lower():
                return [{"title": "GitHub - indie-org/nanomesh", "url": "https://github.com/indie-org/nanomesh", "content": "nanomesh"}]
            return [
                {"title": "1", "url": "https://a.com/2021/01/01/tp", "content": "TensorPipe"},
                {"title": "2", "url": "https://b.com/2022/01/01/tp", "content": "TensorPipe"},
                {"title": "3", "url": "https://c.com/2023/01/01/tp", "content": "TensorPipe"},
            ]

        def _llm(_prompt: str, _cfg):
            return {
                "is_genuine_new_thing": True,
                "novelty_kind": "new_repo",
                "term": "nanomesh",
                "one_liner": "刚建仓两天的零配置对等本地推理网格",
                "why_new": "此前同类推理调度依赖中心主控节点，该项目刚建仓两天即实现无主节点对等发现，搜索引擎尚无历史收录。",
                "worthiness_score": 87,
            }

        summary = backfill_novelty_for_edition(
            sb,
            PipelineConfig(),
            snapshot_date="2026-12-30",
            table_suffix="_test",
            force=True,
            search_fn=_search,
            llm_fn=_llm,
        )
        self.assertTrue(summary["promoted_from_processed"])
        self.assertEqual(summary["winner_item_id"], "hidden-gem-repo")
        self.assertEqual(summary["total"], 2)
        self.assertEqual(len(display_q.inserted), 1)
        self.assertEqual(display_q.inserted[0]["processed_item_id"], "hidden-gem-repo")
        self.assertEqual(display_q.inserted[0]["rank"], 1)
        self.assertTrue(display_q.inserted[0]["extra"]["daily_new_thing"])

    def test_hybrid_search_circuits_tavily_432_and_falls_back_to_public_indexes(self):
        import io
        import os
        import urllib.error
        import stages.novelty_spotlight as ns

        ns._TAVILY_QUOTA_TRIPPED = False
        calls = []

        class _FakeResp:
            def __init__(self, payload: dict):
                self.status = 200
                self._buf = json.dumps(payload).encode("utf-8")

            def read(self):
                return self._buf

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def _fake_urlopen(req, timeout=10):
            url = req.full_url
            calls.append(url)
            if "api.tavily.com" in url:
                raise urllib.error.HTTPError(url, 432, "Plan limit exceeded", {}, io.BytesIO(b""))
            if "hn.algolia.com" in url:
                return _FakeResp({
                    "hits": [
                        {
                            "objectID": "101",
                            "title": "Show HN: SpecKV-Mesh",
                            "url": "https://research.acme.dev/speckv-mesh",
                            "created_at": "2026-12-29T12:00:00Z",
                        }
                    ]
                })
            if "api.github.com/search/repositories" in url:
                return _FakeResp({
                    "items": [
                        {
                            "full_name": "acme/speckv-mesh",
                            "html_url": "https://github.com/acme/speckv-mesh",
                            "description": "Peer KV cache routing",
                            "created_at": "2026-12-29T08:00:00Z",
                        }
                    ]
                })
            raise AssertionError(f"Unexpected URL: {url}")

        with unittest.mock.patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test"}, clear=False):
            with unittest.mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                r1 = ns.hybrid_footprint_search('"SpecKV-Mesh"', max_results=6)
                r2 = ns.hybrid_footprint_search('"AnotherTerm"', max_results=6)

        ns._TAVILY_QUOTA_TRIPPED = False
        self.assertIsNotNone(r1)
        self.assertEqual(len(r1), 2)
        self.assertIsNotNone(r2)
        # Tavily should only be called ONCE because HTTP 432 tripped the circuit breaker
        tavily_calls = [u for u in calls if "api.tavily.com" in u]
        self.assertEqual(len(tavily_calls), 1)


if __name__ == "__main__":
    unittest.main()
