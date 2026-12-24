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

from stages.deal_analyst import valid_vote
from stages.deal_devices import device_offer
from stages.public_contract_guard import (
    validate_deals_catalog,
    validate_free_resources_catalog,
    validate_shutdowns_catalog,
)
from stages.quality_gates import evaluate_content_hygiene, sanitize_candidate_url
from stages.shutdown_analyst import valid_shutdown_vote
from stages.shutdown_rules import classify_shutdown_event, shutdown_noise_reason

DEFAULT_DATASET = Path(__file__).resolve().parents[1] / "tests" / "evals" / "golden_cases.jsonl"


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
        else:
            raise ValueError(f"Unknown public_catalog_contract kind: {kind!r}")
        if ok != exp["valid"]:
            return False, f"expected valid={exp['valid']}, got {ok} (reason={reason})"
        prefix = exp.get("reason_prefix")
        if prefix and not reason.startswith(prefix):
            return False, f"expected reason starting with {prefix!r}, got {reason!r}"
        return True, f"valid={ok}, reason={reason}"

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
