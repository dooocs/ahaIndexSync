"""Cross-repository consumer contract and circuit-breaker guard for ahaIndex2 public catalogs.

Enforces the exact TypeScript consumer schemas of dooocs/ahaIndex2:
  - src/lib/free-resources.ts (`isVerified` / `currentResources`)
  - src/lib/deals.ts (`dealUntil` / `isCurrent` / `DealCatalog`)
  - src/lib/ai-index.ts (`buildVerifiedDealsApiPayload`)

Also prevents autonomous T0 runs from silently wiping out half of production
offers when an upstream provider introduces anti-bot HTML or transient errors.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from stages.deal_devices import device_offer
from stages.deal_publication import safe_item
from stages.deal_review import CN, instant
from stages.people_agents.schema import (
    SLUG_RE,
    is_https_url,
    validate_person_dossier,
    validate_tag_bundle,
)
from stages.shutdown_rules import VALID_CATEGORIES, parse_iso_date

_FREE_URL_RE = re.compile(r"^https://[a-z0-9.-]+/[a-zA-Z0-9_./~-]+$")
_FREE_ID_RE = re.compile(r"^[a-z0-9-]+$")
_FREE_GROUPS = {"api", "host", "saas"}
_FREE_RISKS = {"pay", "wait", "plain"}
_FREE_ACCESS = {"account", "identity", "filing", "card", "open"}
_FREE_REQUIRED_STRINGS = (
    "name",
    "use",
    "amount",
    "unit",
    "cycle",
    "limit",
    "need",
    "main",
    "region",
    "warning",
    "reviewedAt",
    "validUntil",
)
_FREE_MAX_AGE = timedelta(hours=30)
_FORBIDDEN_CANDIDATE_KEYS = {"score", "points", "raw_body", "token", "secret", "internal"}


def _free_issuer(link: object, host_to_provider: dict[str, str]) -> str | None:
    if not isinstance(link, str) or len(link) > 512 or not _FREE_URL_RE.match(link):
        return None
    parts = link.split("/")
    if "." in parts[3:] or ".." in parts[3:]:
        return None
    return host_to_provider.get(parts[2])


def _is_verified_free_resource(
    item: object,
    checked_dt: datetime,
    now_dt: datetime,
    host_to_provider: dict[str, str],
) -> tuple[bool, str]:
    if not isinstance(item, dict):
        return False, "non_object_offer"
    offer_id = item.get("id")
    if not isinstance(offer_id, str) or not _FREE_ID_RE.match(offer_id):
        return False, f"invalid_id:{offer_id!r}"
    provider = _free_issuer(item.get("url"), host_to_provider)
    if (
        not provider
        or _free_issuer(item.get("evidence"), host_to_provider) != provider
        or _free_issuer(item.get("identity"), host_to_provider) != provider
    ):
        return False, f"provider_proof_mismatch:{offer_id}"
    access = item.get("access")
    if access is not None and access not in _FREE_ACCESS:
        return False, f"invalid_access:{offer_id}"
    if item.get("scope") != "CN-mainland" or item.get("verification") != "official-terms":
        return False, f"invalid_scope_or_verification:{offer_id}"
    if item.get("group") not in _FREE_GROUPS or item.get("risk") not in _FREE_RISKS:
        return False, f"invalid_group_or_risk:{offer_id}"
    for key in _FREE_REQUIRED_STRINGS:
        val = item.get(key)
        if not isinstance(val, str) or not val.strip():
            return False, f"missing_field:{offer_id}.{key}"
    steps = item.get("steps")
    if not isinstance(steps, list) or not steps or not all(isinstance(s, str) and s.strip() for s in steps):
        return False, f"invalid_steps:{offer_id}"
    try:
        start_dt = instant(item["reviewedAt"])
        end_dt = instant(item["validUntil"])
    except (ValueError, TypeError):
        return False, f"invalid_timestamps:{offer_id}"
    if not (start_dt <= checked_dt <= now_dt < end_dt and end_dt <= start_dt + _FREE_MAX_AGE):
        return False, f"window_violation:{offer_id}"
    return True, "ok"


def _validate_candidates(
    candidates: object,
    active_ids: set[str],
    active_urls: set[str],
    *,
    reject_devices: bool = False,
) -> tuple[bool, str]:
    if candidates is None:
        return True, "ok"
    if not isinstance(candidates, list):
        return False, "candidates_not_list"
    for idx, cand in enumerate(candidates):
        if not isinstance(cand, dict):
            return False, f"candidate_not_object:{idx}"
        leaked = set(cand) & _FORBIDDEN_CANDIDATE_KEYS
        if leaked:
            return False, f"candidate_leaked_fields:{sorted(leaked)}"
        cid = cand.get("id")
        curl = cand.get("url")
        if cid in active_ids or curl in active_urls:
            return False, f"candidate_overlaps_verified_offer:{cid or curl}"
        if not isinstance(curl, str) or urlsplit(curl).scheme != "https":
            return False, f"candidate_non_https_url:{cid}"
        if reject_devices and device_offer(cand):
            return False, f"candidate_excluded_device:{cid}"
    return True, "ok"


def validate_free_resources_catalog(
    catalog: object,
    providers: dict[str, list[str]],
    *,
    now: datetime | str | None = None,
    previous_catalog: dict | None = None,
    max_drop_ratio: float = 0.5,
    allow_shrink: bool = False,
    min_baseline_for_drop_guard: int = 6,
) -> tuple[bool, str]:
    if not isinstance(catalog, dict) or catalog.get("version") != 1:
        return False, "invalid_catalog_version"
    if not isinstance(providers, dict) or not providers:
        return False, "empty_providers_manifest"
    try:
        checked_dt = instant(catalog.get("checkedAt") or "")
    except (ValueError, TypeError):
        return False, "invalid_checked_at"
    now_dt = instant(now) if isinstance(now, str) else (now or datetime.now(CN))
    if checked_dt > now_dt:
        return False, "checked_at_in_future"

    offers = catalog.get("offers")
    if not isinstance(offers, list) or not offers:
        return False, "empty_offers"

    host_to_provider = {
        host: provider
        for provider, hosts in providers.items()
        if isinstance(hosts, list)
        for host in hosts
        if isinstance(host, str)
    }

    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for offer in offers:
        ok, reason = _is_verified_free_resource(offer, checked_dt, now_dt, host_to_provider)
        if not ok:
            return False, reason
        oid = offer["id"]
        if oid in seen_ids:
            return False, f"duplicate_offer_id:{oid}"
        seen_ids.add(oid)
        seen_urls.add(offer["url"])

    cand_ok, cand_reason = _validate_candidates(
        catalog.get("candidates"), seen_ids, seen_urls, reject_devices=False
    )
    if not cand_ok:
        return False, cand_reason

    if not allow_shrink and isinstance(previous_catalog, dict) and isinstance(previous_catalog.get("offers"), list):
        prev_live = [
            o
            for o in previous_catalog["offers"]
            if isinstance(o, dict)
            and isinstance(o.get("validUntil"), str)
            and instant(o["validUntil"]) > now_dt
        ]
        if len(prev_live) >= min_baseline_for_drop_guard:
            min_allowed = max(1, int(len(prev_live) * (1.0 - max_drop_ratio)))
            if len(offers) < min_allowed:
                return (
                    False,
                    f"circuit_breaker_drop:{len(offers)}_below_{min_allowed}_from_{len(prev_live)}",
                )

    return True, f"ok:{len(offers)}_offers"


def validate_deals_catalog(
    catalog: object,
    *,
    now: datetime | str | None = None,
    previous_catalog: dict | None = None,
    max_drop_ratio: float = 0.6,
    allow_shrink: bool = False,
    min_baseline_for_drop_guard: int = 6,
) -> tuple[bool, str]:
    if not isinstance(catalog, dict) or catalog.get("version") != 1:
        return False, "invalid_catalog_version"
    try:
        checked_dt = instant(catalog.get("checkedAt") or "")
    except (ValueError, TypeError):
        return False, "invalid_checked_at"
    now_dt = instant(now) if isinstance(now, str) else (now or datetime.now(CN))
    if checked_dt > now_dt + timedelta(minutes=5):
        return False, "checked_at_in_future"

    offers = catalog.get("offers")
    if not isinstance(offers, list):
        return False, "offers_not_list"

    seen_origins: set[str] = set()
    seen_urls: set[str] = set()
    for idx, offer in enumerate(offers):
        if not isinstance(offer, dict):
            return False, f"non_object_offer:{idx}"
        if device_offer(offer):
            return False, f"excluded_device_offer:{offer.get('title', idx)}"
        if not safe_item(offer, now_dt):
            return False, f"unsafe_or_expired_deal:{offer.get('title', idx)}"
        try:
            rev_dt = instant(offer["reviewedAt"])
            until_dt = instant(offer["validUntil"])
        except (KeyError, ValueError, TypeError):
            return False, f"invalid_deal_timestamps:{offer.get('title', idx)}"
        if not (rev_dt < until_dt <= rev_dt + timedelta(days=7) and now_dt < until_dt):
            return False, f"deal_window_violation:{offer.get('title', idx)}"
        url = offer["url"]
        if url in seen_urls:
            return False, f"duplicate_deal_url:{url}"
        seen_urls.add(url)
        seen_origins.add(offer["origin"])

    cand_ok, cand_reason = _validate_candidates(
        catalog.get("candidates"), seen_origins, seen_urls, reject_devices=True
    )
    if not cand_ok:
        return False, cand_reason

    if not allow_shrink and isinstance(previous_catalog, dict) and isinstance(previous_catalog.get("offers"), list):
        prev_live = [
            o
            for o in previous_catalog["offers"]
            if isinstance(o, dict) and safe_item(o, now_dt)
        ]
        if len(prev_live) >= min_baseline_for_drop_guard:
            min_allowed = max(1, int(len(prev_live) * (1.0 - max_drop_ratio)))
            if len(offers) < min_allowed:
                return (
                    False,
                    f"circuit_breaker_drop:{len(offers)}_below_{min_allowed}_from_{len(prev_live)}",
                )

    return True, f"ok:{len(offers)}_offers"


_SHUTDOWN_REQUIRED_STRINGS = (
    "id",
    "productName",
    "category",
    "categoryLabel",
    "eventType",
    "statusLabel",
    "reason",
    "migration",
    "evidenceQuote",
    "evidenceUrl",
    "source",
    "sourceKind",
    "verification",
    "reviewedAt",
)
_SHUTDOWN_BUCKETS = (
    ("closedToday", "closed_today"),
    ("announcedToday", "announced_today"),
    ("upcomingSoon", "upcoming_soon"),
)


def validate_shutdowns_catalog(
    catalog: object,
    *,
    now: datetime | str | None = None,
) -> tuple[bool, str]:
    if not isinstance(catalog, dict) or catalog.get("version") != 1:
        return False, "invalid_catalog_version"
    target_day = parse_iso_date(catalog.get("date"))
    if target_day is None:
        return False, "invalid_catalog_date"
    if catalog.get("timezone") != "Asia/Shanghai":
        return False, "invalid_timezone"
    try:
        checked_dt = instant(catalog.get("checkedAt") or "")
        instant(catalog.get("collectedAt") or "")
    except (ValueError, TypeError):
        return False, "invalid_checked_at"
    now_dt = instant(now) if isinstance(now, str) else (now or datetime.now(CN))
    if checked_dt > now_dt + timedelta(minutes=5):
        return False, "checked_at_in_future"

    counts = catalog.get("counts")
    if not isinstance(counts, dict):
        return False, "missing_counts"

    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    total_verified = 0
    for bucket_name, expected_event in _SHUTDOWN_BUCKETS:
        items = catalog.get(bucket_name)
        if not isinstance(items, list):
            return False, f"bucket_not_list:{bucket_name}"
        if counts.get(bucket_name) != len(items):
            return False, f"count_mismatch:{bucket_name}"
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                return False, f"non_object_shutdown:{bucket_name}[{idx}]"
            for key in _SHUTDOWN_REQUIRED_STRINGS:
                val = item.get(key)
                if not isinstance(val, str) or not val.strip():
                    return False, f"missing_field:{bucket_name}[{idx}].{key}"
            if item["category"] not in VALID_CATEGORIES:
                return False, f"invalid_category:{item['id']}"
            if item["eventType"] != expected_event:
                return False, f"bucket_event_mismatch:{item['id']}"
            if type(item.get("severity")) is not int or not (1 <= item["severity"] <= 100):
                return False, f"invalid_severity:{item['id']}"
            sources = item.get("sources")
            if not isinstance(sources, list) or not sources or not all(isinstance(s, str) and s.strip() for s in sources):
                return False, f"invalid_sources:{item['id']}"
            if urlsplit(item["evidenceUrl"]).scheme != "https":
                return False, f"non_https_evidence:{item['id']}"
            eff = item.get("effectiveDate")
            ann = item.get("announcedDate")
            if eff is not None and parse_iso_date(eff) is None:
                return False, f"invalid_effective_date:{item['id']}"
            if ann is not None and parse_iso_date(ann) is None:
                return False, f"invalid_announced_date:{item['id']}"
            countdown = item.get("countdownDays")
            if expected_event == "closed_today":
                if eff != catalog["date"] or countdown != 0:
                    return False, f"closed_today_date_mismatch:{item['id']}"
            elif expected_event == "announced_today":
                if ann != catalog["date"]:
                    return False, f"announced_today_date_mismatch:{item['id']}"
            elif expected_event == "upcoming_soon":
                if type(countdown) is not int or countdown <= 0:
                    return False, f"upcoming_countdown_invalid:{item['id']}"
            if item["id"] in seen_ids:
                return False, f"duplicate_shutdown_id:{item['id']}"
            seen_ids.add(item["id"])
            seen_urls.add(item["evidenceUrl"])
            total_verified += 1

    candidates = catalog.get("candidates")
    if not isinstance(candidates, list):
        return False, "candidates_not_list"
    if counts.get("candidates") != len(candidates):
        return False, "count_mismatch:candidates"
    cand_ok, cand_reason = _validate_candidates(candidates, seen_ids, seen_urls, reject_devices=False)
    if not cand_ok:
        return False, cand_reason

    return True, f"ok:{total_verified}_verified_{len(candidates)}_candidates"


def validate_people_weekly_catalog(
    catalog: object,
    *,
    now: datetime | str | None = None,
    previous_catalog: dict | None = None,
    max_drop_ratio: float = 0.2,
    allow_shrink: bool = False,
    min_baseline_for_drop_guard: int = 10,
) -> tuple[bool, str]:
    if not isinstance(catalog, dict) or catalog.get("version") != 1:
        return False, "invalid_catalog_version"
    try:
        checked_dt = instant(catalog.get("checkedAt") or "")
    except (ValueError, TypeError):
        return False, "invalid_checked_at"
    now_dt = instant(now) if isinstance(now, str) else (now or datetime.now(CN))
    if checked_dt > now_dt + timedelta(minutes=5):
        return False, "checked_at_in_future"

    featured_limit = catalog.get("featuredLimit")
    if featured_limit != 100:
        return False, f"invalid_featured_limit:{featured_limit!r}"

    tags_by_slug = catalog.get("tagsBySlug")
    if not isinstance(tags_by_slug, dict):
        return False, "tags_by_slug_not_object"
    for slug, raw_tag in tags_by_slug.items():
        if not isinstance(slug, str) or not SLUG_RE.match(slug):
            return False, f"invalid_tag_slug:{slug!r}"
        ok, detail = validate_tag_bundle(raw_tag)
        if not ok:
            return False, f"invalid_tag_bundle:{slug}:{detail}"

    evicted_slugs = catalog.get("evictedSlugs")
    if (
        not isinstance(evicted_slugs, list)
        or any(not isinstance(s, str) or not SLUG_RE.match(s) for s in evicted_slugs)
        or evicted_slugs != sorted(set(evicted_slugs))
    ):
        return False, "invalid_evicted_slugs"

    active_slugs = set(tags_by_slug) - set(evicted_slugs)
    if len(active_slugs) > featured_limit:
        return False, f"featured_limit_exceeded:{len(active_slugs)}"

    dossiers = catalog.get("dossiers")
    if not isinstance(dossiers, list):
        return False, "dossiers_not_list"
    seen_dossier_slugs: set[str] = set()
    for idx, dossier in enumerate(dossiers):
        if not isinstance(dossier, dict):
            return False, f"dossier_not_object:{idx}"
        leaked = set(dossier) & _FORBIDDEN_CANDIDATE_KEYS
        if leaked:
            return False, f"dossier_leaked_fields:{sorted(leaked)}"
        dslug = dossier.get("slug")
        if dslug in seen_dossier_slugs:
            return False, f"duplicate_dossier_slug:{dslug}"
        ok, detail = validate_person_dossier(dossier, tags_by_slug.get(dslug))
        if not ok:
            return False, detail
        seen_dossier_slugs.add(dslug)

    watchlist = catalog.get("watchlist")
    if not isinstance(watchlist, list):
        return False, "watchlist_not_list"
    for idx, item in enumerate(watchlist):
        if not isinstance(item, dict):
            return False, f"watchlist_not_object:{idx}"
        leaked = set(item) & _FORBIDDEN_CANDIDATE_KEYS
        if leaked:
            return False, f"watchlist_leaked_fields:{sorted(leaked)}"
        wslug = item.get("slug")
        if not isinstance(wslug, str) or not SLUG_RE.match(wslug):
            return False, f"invalid_watchlist_slug:{wslug!r}"
        if wslug in active_slugs:
            return False, f"watchlist_overlaps_active:{wslug}"
        if not is_https_url(item.get("sourceUrl")) or not is_https_url(item.get("workUrl")):
            return False, f"watchlist_non_https_url:{wslug}"

    if (
        not allow_shrink
        and isinstance(previous_catalog, dict)
        and isinstance(previous_catalog.get("tagsBySlug"), dict)
    ):
        prev_tags = previous_catalog["tagsBySlug"]
        prev_evicted = set(previous_catalog.get("evictedSlugs") or [])
        prev_active = len(set(prev_tags) - prev_evicted)
        if prev_active >= min_baseline_for_drop_guard:
            min_allowed = max(1, int(prev_active * (1.0 - max_drop_ratio)))
            if len(active_slugs) < min_allowed:
                return (
                    False,
                    f"circuit_breaker_drop:{len(active_slugs)}_below_{min_allowed}_from_{prev_active}",
                )

    return True, f"ok:{len(active_slugs)}_active_{len(dossiers)}_dossiers"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate public JSON snapshots against consumer contracts")
    parser.add_argument("--kind", choices=("free-resources", "deals", "shutdowns", "people-weekly"), required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--providers", type=Path, default=None)
    parser.add_argument("--previous", type=Path, default=None)
    parser.add_argument("--allow-shrink", action="store_true")
    args = parser.parse_args(argv)

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    previous = (
        json.loads(args.previous.read_text(encoding="utf-8"))
        if args.previous and args.previous.is_file()
        else None
    )

    if args.kind == "free-resources":
        if not args.providers or not args.providers.is_file():
            print("[CONTRACT FAIL] --providers is required for free-resources validation", file=sys.stderr)
            return 1
        providers = json.loads(args.providers.read_text(encoding="utf-8"))
        ok, detail = validate_free_resources_catalog(
            catalog,
            providers,
            previous_catalog=previous,
            allow_shrink=args.allow_shrink,
        )
    elif args.kind == "deals":
        ok, detail = validate_deals_catalog(
            catalog,
            previous_catalog=previous,
            allow_shrink=args.allow_shrink,
        )
    elif args.kind == "people-weekly":
        ok, detail = validate_people_weekly_catalog(
            catalog,
            previous_catalog=previous,
            allow_shrink=args.allow_shrink,
        )
    else:
        ok, detail = validate_shutdowns_catalog(catalog)

    if not ok:
        print(f"[CONTRACT FAIL] {args.kind}: {detail}", file=sys.stderr)
        return 1
    print(f"[CONTRACT OK] {args.kind}: {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
