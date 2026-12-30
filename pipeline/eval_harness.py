"""
Golden Eval Harness for ahaIndexSync.

Runs deterministic regression evaluations across:
  1. url_sanitization       — scraper newline / %20 corruption & unsafe scheme rejection
  2. content_hygiene        — stale dates, low-star HN GitHub repos, bare videos, paywalled stubs
  3. deal_device            — Mac / iPad whole-device exclusion vs accessories & software
  4. deal_vote_verification — verbatim official-source quote enforcement & score bound validation

Usage:
  python3 -m pipeline.eval_harness
  python3 -m pipeline.eval_harness --category content_hygiene
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

from stages.agents import classify_demand_route, get_specialist_agent
from stages.deal_analyst import valid_vote
from stages.deal_devices import device_offer
from stages.free_discovery import extract as extract_free_signals, is_domestic_provider_url
from stages.free_plans import Evidence, Plan
from stages.free_resources import CN as FREE_CN, collect as collect_free_resources, compact as compact_free_doc
from stages.people_agents import run_weekly_people_pipeline
from stages.people_agents.sources import DeliverableProbeResult
from stages.public_contract_guard import (
    validate_deals_catalog,
    validate_free_resources_catalog,
    validate_people_weekly_catalog,
    validate_shutdowns_catalog,
)
from stages.quality_gates import evaluate_content_hygiene, sanitize_candidate_url
from stages.shutdown_analyst import valid_shutdown_vote
from stages.shutdown_rules import classify_shutdown_event, shutdown_noise_reason
from stages.track_classifier import heuristic_classify_item, load_taxonomy, validate_classification

DEFAULT_DATASET = Path(__file__).resolve().parents[1] / "tests" / "evals" / "golden_cases.jsonl"
_TRACK_TAXONOMY = load_taxonomy()


def load_golden_cases(path: Path = DEFAULT_DATASET, *, category: str | None = None) -> list[dict]:
    cases = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        case = json.loads(stripped)
        if "id" not in case or "category" not in case:
            raise ValueError(f"Malformed eval case at {path}:{line_no}")
        if category and case["category"] != category:
            continue
        cases.append(case)
    return cases


def evaluate_case(case: dict) -> tuple[bool, str]:
    cat = case["category"]
    inp = case["input"]
    exp = case["expected"]

    if cat == "url_sanitization":
        actual = sanitize_candidate_url(inp.get("url", ""))
        is_valid = actual is not None
        if is_valid != exp["valid"]:
            return False, f"expected valid={exp['valid']}, got {is_valid} ({actual!r})"
        if exp.get("sanitized_url") is not None and actual != exp["sanitized_url"]:
            return False, f"expected {exp['sanitized_url']!r}, got {actual!r}"
        return True, f"url={actual!r}"

    if cat == "content_hygiene":
        passed, reason = evaluate_content_hygiene(
            inp["item"],
            reference_date=inp["reference_date"],
            max_age_days=int(inp.get("max_age_days", 7)),
            min_hn_github_stars=int(inp.get("min_hn_github_stars", 50)),
        )
        if passed != exp["passed"]:
            return False, f"expected passed={exp['passed']}, got {passed} (reason={reason})"
        prefix = exp.get("reason_prefix")
        if prefix and not reason.startswith(prefix):
            return False, f"expected reason starting with {prefix!r}, got {reason!r}"
        return True, f"passed={passed}, reason={reason}"

    if cat == "deal_device":
        actual = bool(device_offer(inp["item"]))
        if actual != exp["is_excluded_device"]:
            return False, f"expected is_excluded_device={exp['is_excluded_device']}, got {actual}"
        return True, f"is_excluded_device={actual}"

    if cat == "deal_vote_verification":
        actual = bool(valid_vote(inp["vote"], inp["doc"]))
        if actual != exp["valid"]:
            return False, f"expected valid={exp['valid']}, got {actual}"
        return True, f"valid={actual}"

    if cat == "shutdown_hygiene":
        if "title" in inp:
            noise = shutdown_noise_reason(inp.get("title", ""), inp.get("content", ""))
            passed = noise is None
            if passed != exp["passed"]:
                return False, f"expected passed={exp['passed']}, got {passed} (noise={noise})"
            if exp.get("reason") is not None and noise != exp["reason"]:
                return False, f"expected reason={exp['reason']!r}, got {noise!r}"
            return True, f"passed={passed}, noise={noise}"
        result = classify_shutdown_event(
            inp["target_day"],
            inp.get("effective_date"),
            inp.get("announced_date"),
        )
        if result["eventType"] != exp["eventType"]:
            return False, f"expected eventType={exp['eventType']!r}, got {result['eventType']!r}"
        if "countdownDays" in exp and result["countdownDays"] != exp["countdownDays"]:
            return False, f"expected countdownDays={exp['countdownDays']!r}, got {result['countdownDays']!r}"
        if "sameDayAnnouncement" in exp and result["sameDayAnnouncement"] != exp["sameDayAnnouncement"]:
            return False, f"expected sameDayAnnouncement={exp['sameDayAnnouncement']!r}, got {result['sameDayAnnouncement']!r}"
        return True, f"eventType={result['eventType']}, countdown={result['countdownDays']}"

    if cat == "shutdown_vote_verification":
        actual = bool(valid_shutdown_vote(inp["vote"], inp["doc"]))
        if actual != exp["valid"]:
            return False, f"expected valid={exp['valid']}, got {actual}"
        return True, f"valid={actual}"

    if cat == "public_catalog_contract":
        kind = inp["kind"]
        if kind == "free-resources":
            ok, reason = validate_free_resources_catalog(
                inp["catalog"],
                inp["providers"],
                now=inp["now"],
                previous_catalog=inp.get("previous_catalog"),
            )
        elif kind == "deals":
            ok, reason = validate_deals_catalog(
                inp["catalog"],
                now=inp["now"],
                previous_catalog=inp.get("previous_catalog"),
            )
        elif kind == "shutdowns":
            ok, reason = validate_shutdowns_catalog(
                inp["catalog"],
                now=inp["now"],
            )
        elif kind == "people-weekly":
            ok, reason = validate_people_weekly_catalog(
                inp["catalog"],
                now=inp["now"],
                previous_catalog=inp.get("previous_catalog"),
            )
        else:
            raise ValueError(f"Unknown public_catalog_contract kind: {kind!r}")
        if ok != exp["valid"]:
            return False, f"expected valid={exp['valid']}, got {ok} (reason={reason})"
        prefix = exp.get("reason_prefix")
        if prefix and not reason.startswith(prefix):
            return False, f"expected reason starting with {prefix!r}, got {reason!r}"
        return True, f"valid={ok}, reason={reason}"

    if cat == "track_classification":
        mode = inp.get("mode", "heuristic")
        if mode == "validate":
            ok, reason, _ = validate_classification(inp["classification"], inp["item"], _TRACK_TAXONOMY)
            if ok != exp["valid"]:
                return False, f"expected valid={exp['valid']}, got {ok} (reason={reason})"
            prefix = exp.get("reason_prefix")
            if prefix and not reason.startswith(prefix):
                return False, f"expected reason starting with {prefix!r}, got {reason!r}"
            return True, f"valid={ok}, reason={reason}"
        actual = heuristic_classify_item(inp["item"], _TRACK_TAXONOMY)
        for field in ("is_product_or_idea", "in_taxonomy", "primary_track"):
            if field in exp and actual.get(field) != exp[field]:
                return False, f"expected {field}={exp[field]!r}, got {actual.get(field)!r} (reason={actual.get('reason')!r})"
        return True, (
            f"product={actual['is_product_or_idea']}, in_taxonomy={actual['in_taxonomy']}, "
            f"primary={actual['primary_track']!r}"
        )

    if cat == "free_eligibility_judgment":
        from datetime import datetime
        url = inp["url"]
        text = inp["doc_text"]
        domestic = is_domestic_provider_url(url)
        hints = extract_free_signals(text)
        required = {"mainland", "account", "quota", "recurring"} if domestic else {"account", "quota", "recurring"}
        missing = sorted(required - set(hints))
        plan = Plan(
            inp.get("id", "eval-plan"), "api", inp.get("name", "Eval"), "邮件发送", "300", "封 / 天", "按天",
            inp.get("limit", "部分邮件可能被判为垃圾邮件"), "免绑卡", "达上限停发", "wait", "全球接入",
            ("注册账号",), "注意投递限制",
            Evidence(url, tuple(inp["anchors"])),
            Evidence(url, tuple(inp["anchors"])),
            Evidence(url, tuple(inp["anchors"])),
        )
        _, decisions = collect_free_resources(
            datetime(2026, 12, 27, 9, 0, tzinfo=FREE_CN),
            {url: compact_free_doc(text)}.__getitem__,
            (plan,),
        )
        status = decisions[0]["status"]
        if status != exp["status"]:
            return False, f"expected status={exp['status']!r}, got {status!r} ({decisions[0]['reasons']})"
        if "missing" in exp and missing != exp["missing"]:
            return False, f"expected missing={exp['missing']}, got {missing} (hints={sorted(hints)})"
        if "has_payment_trap" in exp and ("payment" in hints) != exp["has_payment_trap"]:
            return False, f"expected has_payment_trap={exp['has_payment_trap']}, got {'payment' in hints}"
        return True, f"status={status}, domestic={domestic}, missing={missing}"

    if cat == "llm_api_agent_verification":
        from datetime import datetime
        route = classify_demand_route(inp["candidate"])
        if tuple(exp["route"]) != route:
            return False, f"expected route={tuple(exp['route'])}, got {route}"
        agent = get_specialist_agent(*route)
        if agent is None or agent.agent_id != exp["agent_id"]:
            return False, f"expected agent_id={exp['agent_id']}, got {getattr(agent, 'agent_id', None)}"
        envelope = agent.evaluate(
            inp["payload"],
            inp["docs"],
            datetime(2026, 12, 27, 19, 30, tzinfo=FREE_CN),
        )
        if envelope.barrel_level != exp["barrel_level"]:
            return False, f"expected barrel_level={exp['barrel_level']!r}, got {envelope.barrel_level!r} ({envelope.metering})"
        if envelope.barrel_level != "rejected":
            flash_calls = envelope.metering["flash_quota"]["free_calls"]
            pro_calls = envelope.metering["pro_quota"]["free_calls"]
            if flash_calls != exp["flash_calls"] or pro_calls != exp["pro_calls"]:
                return False, f"expected flash={exp['flash_calls']}/pro={exp['pro_calls']}, got flash={flash_calls}/pro={pro_calls}"
            for req_tag in exp.get("required_tags", ()):
                if req_tag not in envelope.constraints["headline_tags"]:
                    return False, f"missing required constraint tag {req_tag!r} in {envelope.constraints['headline_tags']}"
        return True, f"route={route}, level={envelope.barrel_level}"

    if cat == "domestic_specialist_agent_verification":
        from datetime import datetime
        route = classify_demand_route(inp["candidate"])
        if tuple(exp["route"]) != route:
            return False, f"expected route={tuple(exp['route'])}, got {route}"
        agent = get_specialist_agent(*route)
        if agent is None or agent.agent_id != exp["agent_id"]:
            return False, f"expected agent_id={exp['agent_id']}, got {getattr(agent, 'agent_id', None)}"
        envelope = agent.evaluate(
            inp["payload"],
            inp["docs"],
            datetime(2026, 12, 28, 23, 50, tzinfo=FREE_CN),
        )
        if envelope.barrel_level != exp["barrel_level"]:
            return False, f"expected barrel_level={exp['barrel_level']!r}, got {envelope.barrel_level!r} ({envelope.metering})"
        if "rejected_reason" in exp and envelope.metering.get("rejected_reason") != exp["rejected_reason"]:
            return False, f"expected rejected_reason={exp['rejected_reason']!r}, got {envelope.metering.get('rejected_reason')!r}"
        return True, f"route={route}, agent={agent.agent_id}, level={envelope.barrel_level}"

    if cat == "people_weekly_agent_pipeline":
        from stages.deal_review import instant

        probe_table = inp.get("probes") or {}

        def _fake_probe(url: str) -> DeliverableProbeResult:
            spec = probe_table.get(url)
            if spec is None:
                return DeliverableProbeResult(
                    url=url,
                    reachable=True,
                    status_code=200,
                    hijacked_or_parked=False,
                    snippet="Verified live product page delivering independent developer tooling.",
                )
            return DeliverableProbeResult(
                url=url,
                reachable=bool(spec.get("reachable", False)),
                status_code=int(spec.get("status_code", 200 if spec.get("reachable") else 404)),
                hijacked_or_parked=bool(spec.get("hijacked_or_parked", False)),
                snippet=str(spec.get("snippet", "")),
                error=str(spec.get("error", "")),
            )

        now_dt = instant(inp["now"])
        catalog, decisions = run_weekly_people_pipeline(
            observations=inp["observations"],
            previous_catalog=inp["previous_catalog"],
            now_dt=now_dt,
            probe_fn=_fake_probe,
            heartbeat_urls=inp.get("heartbeat_urls"),
            use_llm=False,
        )
        contract_ok, contract_reason = validate_people_weekly_catalog(catalog, now=now_dt)
        if not contract_ok:
            return False, f"generated catalog failed contract guard: {contract_reason}"

        if "promoted" in exp and decisions["promoted"] != exp["promoted"]:
            return False, f"expected promoted={exp['promoted']}, got {decisions['promoted']}"
        if "evicted_slugs" in exp and catalog["evictedSlugs"] != exp["evicted_slugs"]:
            return False, f"expected evictedSlugs={exp['evicted_slugs']}, got {catalog['evictedSlugs']}"
        if "watchlist_slugs" in exp:
            actual_watch = [w["slug"] for w in catalog["watchlist"]]
            if actual_watch != exp["watchlist_slugs"]:
                return False, f"expected watchlist={exp['watchlist_slugs']}, got {actual_watch}"
        for slug, tag_checks in (exp.get("expected_tags") or {}).items():
            actual_tags = catalog["tagsBySlug"].get(slug)
            if not actual_tags:
                return False, f"missing expected slug in tagsBySlug: {slug}"
            for k, v in tag_checks.items():
                if actual_tags.get(k) != v:
                    return False, f"tag mismatch for {slug}.{k}: expected {v!r}, got {actual_tags.get(k)!r}"
        for absent in exp.get("absent_slugs") or ():
            if absent in catalog["tagsBySlug"] or any(d["slug"] == absent for d in catalog["dossiers"]):
                return False, f"expected non-human/disqualified slug {absent!r} to be absent from catalog"
        return True, f"promoted={decisions['promoted']}, active={decisions['activeCount']}"

    if cat == "content_digest_reconstruction":
        from enrichers._utils import clean_body_for_llm
        from stages.content_digest_rules import sanitize_content_digest

        if inp.get("mode") == "clean_body":
            cleaned = clean_body_for_llm(inp.get("raw_body", ""), max_chars=int(inp.get("max_chars", 3500)))
            for sub in exp.get("must_contain") or ():
                if sub not in cleaned:
                    return False, f"expected {sub!r} in cleaned body ({cleaned[:120]!r})"
            for sub in exp.get("must_not_contain") or ():
                if sub in cleaned:
                    return False, f"expected {sub!r} to be stripped from cleaned body"
            return True, f"cleaned_len={len(cleaned)}"

        sanitized = sanitize_content_digest(
            inp.get("raw_ai"),
            primary_body=inp.get("primary_body", ""),
            title=inp.get("title", ""),
            has_comments=bool(inp.get("has_comments", False)),
        )
        if exp.get("is_none"):
            return (sanitized is None, f"sanitized={sanitized!r}")
        if sanitized is None:
            return False, "expected non-None sanitized digest, got None"
        if sanitized["source_fidelity"] != exp["source_fidelity"]:
            return False, f"expected fidelity={exp['source_fidelity']!r}, got {sanitized['source_fidelity']!r}"
        if "key_points_count" in exp and len(sanitized["key_points"]) != exp["key_points_count"]:
            return False, f"expected {exp['key_points_count']} key_points, got {len(sanitized['key_points'])}"
        if "reply_highlights_count" in exp and len(sanitized["reply_highlights"]) != exp["reply_highlights_count"]:
            return False, f"expected {exp['reply_highlights_count']} reply_highlights, got {len(sanitized['reply_highlights'])}"
        for sub in exp.get("overview_must_not_contain") or ():
            if sub in sanitized["overview"]:
                return False, f"expected {sub!r} to be stripped from overview ({sanitized['overview']!r})"
        return True, f"fidelity={sanitized['source_fidelity']}, points={len(sanitized['key_points'])}"

    if cat == "novelty_detection":
        from stages.novelty_rules import (
            check_novelty_eligibility,
            classify_search_footprint,
            evaluate_repo_freshness,
            extract_novelty_candidate_heuristic,
            sanitize_novelty_assessment,
        )

        item = inp["item"]
        ref_date = inp["reference_date"]
        elig_ok, elig_reason = check_novelty_eligibility(
            item,
            reference_date=ref_date,
            max_repo_age_days=int(inp.get("max_repo_age_days", 14)),
        )
        if "eligible" in exp and elig_ok != exp["eligible"]:
            return False, f"expected eligible={exp['eligible']}, got {elig_ok} ({elig_reason})"
        if not elig_ok:
            prefix = exp.get("reason_prefix")
            if prefix and not elig_reason.startswith(prefix):
                return False, f"expected reason starting with {prefix!r}, got {elig_reason!r}"
            return True, f"eligible=False, reason={elig_reason}"

        cand = inp.get("candidate") or extract_novelty_candidate_heuristic(item)
        if exp.get("candidate_is_none"):
            return (cand is None, f"cand={cand!r}")
        if cand is None:
            return False, "expected extracted candidate, got None"
        if "expected_term" in exp and cand["term"] != exp["expected_term"]:
            return False, f"expected term={exp['expected_term']!r}, got {cand['term']!r}"

        repo_age_days = None
        repo_created_iso = None
        if "repo_meta" in inp:
            repo_ok, repo_reason, repo_age_days, repo_created_iso = evaluate_repo_freshness(
                inp["repo_meta"],
                reference_date=ref_date,
                max_repo_age_days=int(inp.get("max_repo_age_days", 14)),
            )
            if "repo_fresh" in exp and repo_ok != exp["repo_fresh"]:
                return False, f"expected repo_fresh={exp['repo_fresh']}, got {repo_ok} ({repo_reason})"
            if not repo_ok:
                return True, f"repo_fresh=False, reason={repo_reason}"

        fp = classify_search_footprint(
            term=cand["term"],
            search_query=cand["search_query"],
            results=inp.get("search_results", []),
            item_url=str(item.get("original_url") or ""),
            reference_date=ref_date,
            repo_full_name=cand.get("repo_full_name", ""),
            product_homepage=str((item.get("extra") or {}).get("website") or ""),
            max_prior_external_hits=int(inp.get("max_prior_external_hits", 2)),
        )
        if fp["passed"] != exp["footprint_passed"]:
            return False, f"expected footprint_passed={exp['footprint_passed']}, got {fp['passed']} ({fp})"
        if "scarcity_level" in exp and fp["scarcity_level"] != exp["scarcity_level"]:
            return False, f"expected scarcity_level={exp['scarcity_level']!r}, got {fp['scarcity_level']!r}"
        if "prior_external_hits" in exp and fp["prior_external_hits"] != exp["prior_external_hits"]:
            return False, f"expected prior_external_hits={exp['prior_external_hits']}, got {fp['prior_external_hits']}"

        if "raw_ai" in inp:
            assessed = sanitize_novelty_assessment(
                inp["raw_ai"],
                footprint=fp,
                fallback_term=cand["term"],
                fallback_kind=cand["novelty_kind"],
                aha_index=float(item.get("aha_index") or 0.8),
                repo_age_days=repo_age_days,
                repo_created_at=repo_created_iso,
            )
            if (assessed is not None) != exp["verified"]:
                return False, f"expected verified={exp['verified']}, got {assessed is not None} ({assessed})"
            if assessed and "novelty_kind" in exp and assessed["novelty_kind"] != exp["novelty_kind"]:
                return False, f"expected novelty_kind={exp['novelty_kind']!r}, got {assessed['novelty_kind']!r}"
        return True, f"term={cand['term']}, scarcity={fp['scarcity_level']}, prior_hits={fp['prior_external_hits']}"

    raise ValueError(f"Unknown eval category: {cat!r}")


def run_eval_suite(path: Path = DEFAULT_DATASET, *, category: str | None = None) -> dict:
    cases = load_golden_cases(path, category=category)
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "passed": 0})
    failures: list[dict] = []

    for case in cases:
        ok, detail = evaluate_case(case)
        bucket = by_category[case["category"]]
        bucket["total"] += 1
        if ok:
            bucket["passed"] += 1
        else:
            failures.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "description": case.get("description", ""),
                    "detail": detail,
                }
            )

    total = len(cases)
    passed = total - len(failures)
    return {
        "total": total,
        "passed": passed,
        "failed": len(failures),
        "pass_rate": round((passed / total) * 100.0, 2) if total else 0.0,
        "by_category": dict(by_category),
        "failures": failures,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run ahaIndexSync Golden Evals")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--category", type=str, default=None)
    args = parser.parse_args(argv)

    summary = run_eval_suite(args.dataset, category=args.category)
    print(f"=== Golden Eval Scorecard ({summary['passed']}/{summary['total']} · {summary['pass_rate']}%) ===")
    for cat, stats in sorted(summary["by_category"].items()):
        rate = (stats["passed"] / stats["total"] * 100.0) if stats["total"] else 0.0
        print(f"  - {cat:<24} {stats['passed']:>2}/{stats['total']:<2} ({rate:.1f}%)")

    if summary["failures"]:
        print("\nFailures:")
        for fail in summary["failures"]:
            print(f"  [FAIL] {fail['id']} ({fail['category']}): {fail['detail']} — {fail['description']}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
