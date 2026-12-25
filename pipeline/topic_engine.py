"""Pluggable Proposition Engine (`TopicProcessor`) and SaaS Commercialization Opportunity Processor.

Consumes daily raw observations from Octopus without altering collection, runs the 5-stage funnel,
validates the cross-repo consumer contract, and persists structured daily topic reports.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

from stages.topic_saas_intel import enrich_github_snapshot, probe_external_commercial_intel
from stages.topic_saas_prompts import run_stage2_fast_triage, run_stage4_deep_evaluation
from stages.topic_saas_rules import (
    PLAYBOOK_LABELS,
    TOPIC_ID_SAAS,
    TOPIC_SUBTITLE_SAAS,
    TOPIC_TITLE_SAAS,
    detect_rolling_clusters,
    evaluate_stage1_hard_rules,
    parse_github_repo,
    should_skip_dedup,
    validate_daily_topic_report_contract,
)


class BaseTopicProcessor(ABC):
    topic_id: str
    topic_order: int
    topic_title: str
    topic_subtitle: str

    @abstractmethod
    def run(
        self,
        *,
        report_date: str,
        observations: list[dict],
        sb: Any | None = None,
        table_suffix: str = "",
        dry_run: bool = False,
        enable_network_probes: bool = True,
        max_deep_candidates: int = 12,
    ) -> dict:
        raise NotImplementedError


def _fetch_single_day_github_observations(sb: Any, target_date: str) -> list[dict]:
    """Read GitHub repo observations for one business date via RPC, falling back to direct table query."""
    try:
        resp = sb.rpc("sync_read_daily_github_repos", {"p_date": target_date}).execute()
        if isinstance(resp.data, list):
            return resp.data
    except Exception as exc:
        print(f"  ℹ️ RPC sync_read_daily_github_repos 不可用 ({type(exc).__name__})，回退直读 octp_raw_item_observations")

    resp = (
        sb.table("octp_raw_item_observations")
        .select("id,sub_source_type,item_type,title,url,content,metrics,extra,context_content,source_published_date")
        .eq("snapshot_date", target_date)
        .execute()
    )
    rows = resp.data or []
    shaped: list[dict] = []
    for row in rows:
        url = str(row.get("url") or "")
        if row.get("item_type") != "repo" and not parse_github_repo(url):
            continue
        ctx = row.get("context_content") if isinstance(row.get("context_content"), dict) else {}
        shaped.append({
            "observation_id": str(row.get("id") or ""),
            "sub_source_type": str(row.get("sub_source_type") or ""),
            "title": str(row.get("title") or ""),
            "url": url,
            "content": str(row.get("content") or "")[:8000],
            "metrics": row.get("metrics") if isinstance(row.get("metrics"), dict) else {},
            "extra": row.get("extra") if isinstance(row.get("extra"), dict) else {},
            "readme": str(ctx.get("readme") or "")[:12000],
            "related_repositories": ctx.get("related_repositories") if isinstance(ctx.get("related_repositories"), list) else [],
            "web_search": ctx.get("web_search") if isinstance(ctx.get("web_search"), dict) else {},
            "source_published_date": row.get("source_published_date"),
        })
    return shaped


def fetch_daily_github_observations(sb: Any, report_date: str, *, max_lookback_days: int = 3) -> list[dict]:
    """Read GitHub repo observations for `report_date`, looking back up to `max_lookback_days`
    if today's daily_sources batch has not completed yet (Stage 0 dedup prevents re-evaluating old repos).
    """
    rows = _fetch_single_day_github_observations(sb, report_date)
    if rows:
        return rows

    base_day = date.fromisoformat(report_date)
    for delta in range(1, max_lookback_days + 1):
        candidate_day = (base_day - timedelta(days=delta)).isoformat()
        fallback_rows = _fetch_single_day_github_observations(sb, candidate_day)
        if fallback_rows:
            print(f"  ℹ️ {report_date} 当日暂无 GitHub 观察记录，回溯消费最近已完成采集批次 {candidate_day} ({len(fallback_rows)} 条)")
            return fallback_rows
    return []


def render_saas_topic_markdown(report: dict) -> str:
    """Render a crisp Markdown decision briefing from a validated daily_topic_reports row."""
    stats = report.get("stats_summary") or {}
    lines = [
        f"# {report['topic_title']} ({report['report_date']})",
        "",
        f"> {report.get('topic_subtitle', '')}",
        f"> 漏斗统计：扫描 **{stats.get('total_scanned', 0)}** 个仓库 → "
        f"近60天去重 **{stats.get('dedup_skipped', 0)}** → "
        f"硬规则淘汰 **{stats.get('rule_filtered', 0)}** → "
        f"快筛淘汰 **{stats.get('triage_filtered', 0)}** → "
        f"深度研判 **{stats.get('deep_evaluated', 0)}** → "
        f"入选立项卡 **{len(report.get('featured_blueprints') or [])}** 个",
        "",
    ]

    blueprints = report.get("featured_blueprints") or []
    lines.append("## 一、今日高潜 SaaS 立项卡（S / A 级）")
    lines.append("")
    if not blueprints:
        lines.append(
            f"*今日共扫描 {stats.get('total_scanned', 0)} 个热门仓库（深度研判 {stats.get('deep_evaluated', 0)} 个），"
            "未发现满足高确定性立项标准的 S/A 级标的（宁缺毋滥），请重点查阅下方 B 级观察线索。*"
        )
        lines.append("")
    else:
        for idx, bp in enumerate(blueprints, start=1):
            tags = [bp.get("primary_playbook_label") or PLAYBOOK_LABELS.get(bp["primary_playbook"], bp["primary_playbook"])]
            tags.extend(bp.get("secondary_playbook_labels") or [])
            tag_str = " + ".join(f"`{t}`" for t in tags if t)
            facts = bp.get("external_facts_verified") or {}
            lines.extend([
                f"### {idx}. [{bp['repo_full_name']}]({bp['html_url']}) · `{bp['grade']} 级 ({bp['final_score']}分)`",
                f"- **商业剧本**：{tag_str} ｜ **协议**：`{bp.get('license_spdx', '')}` ({bp['license_tier']}) ｜ **Star**：⭐ {bp.get('stars_count', 0)}",
                f"- **一句话商业定位**：{bp['one_line_commercial_pitch']}",
                f"- **目标买单客户**：{bp.get('target_buyer_persona', '')}",
                f"- **为什么愿意付费**：{bp['why_they_pay']}",
                f"- **外部验证现状**：海外定价 `{facts.get('official_pricing_anchor', '无')}`；国内现状：{facts.get('china_market_status', '暂无')}",
                "- **MVP 云端必建清单**：",
            ])
            for feat in bp.get("must_build_cloud_features") or []:
                lines.append(f"  1. {feat}")
            lines.extend([
                f"- **定价与毛利策略**：{bp['pricing_strategy']}",
                f"- **冷启动获客切口**：{bp.get('gtm_cold_start', '')}",
                f"- **合规与二开避坑**：{bp.get('fatal_risks_and_pitfalls', '')}",
                "",
            ])

    watchlist = report.get("watchlist_items") or []
    lines.append("## 二、B 级商业灵感观察池")
    lines.append("")
    if not watchlist:
        lines.append("*今日无 B 级观察池项目。*")
        lines.append("")
    else:
        lines.append("| 仓库 | 评级/得分 | 主剧本 | 核心商业亮点 | 主要卡点/风险 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for item in watchlist:
            pb_label = item.get("primary_playbook_label") or PLAYBOOK_LABELS.get(item["primary_playbook"], item["primary_playbook"])
            lines.append(
                f"| [{item['repo_full_name']}]({item['html_url']}) (⭐{item.get('stars_count', 0)}) "
                f"| `{item.get('grade', 'B')} ({item.get('final_score', 0)})` "
                f"| {pb_label} "
                f"| {item.get('highlight', '').replace('|', '/')} "
                f"| {item.get('blocker', '').replace('|', '/')} |"
            )
        lines.append("")

    clusters = report.get("cluster_signals") or []
    if clusters:
        lines.append("## 三、近 7 日跨项目赛道聚簇信号")
        lines.append("")
        for cl in clusters:
            repo_links = "、".join(f"[{r['repo_full_name']}]({r['html_url']})" for r in (cl.get("sample_repos") or []))
            lines.append(f"- **【{cl['track_name']}】**（{cl['repo_count']} 个高潜项目，均分 {cl['avg_score']}）：{cl['signal_summary']} 代表项目：{repo_links}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


class SaasOpportunityProcessor(BaseTopicProcessor):
    topic_id = TOPIC_ID_SAAS
    topic_order = 1
    topic_title = TOPIC_TITLE_SAAS
    topic_subtitle = TOPIC_SUBTITLE_SAAS

    def _load_existing_evaluations(self, sb: Any | None, eval_table: str, repo_keys: list[str]) -> dict[str, dict]:
        if sb is None or not repo_keys:
            return {}
        try:
            resp = (
                sb.table(eval_table)
                .select("repo_key,snapshot_date,stage_reached,grade,final_score,stars_at_eval,homepage_at_eval,evaluated_at")
                .eq("topic_id", self.topic_id)
                .in_("repo_key", repo_keys)
                .execute()
            )
            return {row["repo_key"]: row for row in (resp.data or []) if row.get("repo_key")}
        except Exception as exc:
            print(f"  ⚠️ 读取历史评估去重表跳过 ({type(exc).__name__})")
            return {}

    def _load_rolling_evaluations(self, sb: Any | None, eval_table: str, report_date: str) -> list[dict]:
        if sb is None:
            return []
        start_day = (date.fromisoformat(report_date) - timedelta(days=6)).isoformat()
        try:
            resp = (
                sb.table(eval_table)
                .select("repo_full_name,snapshot_date,primary_playbook,final_score,grade,domain_tags,evaluation_payload")
                .eq("topic_id", self.topic_id)
                .eq("stage_reached", "EVALUATED")
                .gte("snapshot_date", start_day)
                .lte("snapshot_date", report_date)
                .gte("final_score", 60)
                .execute()
            )
            return resp.data or []
        except Exception:
            return []

    def run(
        self,
        *,
        report_date: str,
        observations: list[dict],
        sb: Any | None = None,
        table_suffix: str = "",
        dry_run: bool = False,
        enable_network_probes: bool = True,
        max_deep_candidates: int = 12,
    ) -> dict:
        if table_suffix not in ("", "_test"):
            raise ValueError(f"Unsupported table_suffix: {table_suffix!r}")

        snap_table = f"repo_snapshots{table_suffix}"
        eval_table = f"topic_repo_evaluations{table_suffix}"
        report_table = f"daily_topic_reports{table_suffix}"

        # Deduplicate raw observations within the same day by canonical owner/repo
        dedup_obs_by_key: dict[str, dict] = {}
        for obs in observations:
            parsed = parse_github_repo(str(obs.get("url") or "")) or parse_github_repo(str(obs.get("title") or ""))
            if not parsed:
                continue
            key = f"{parsed[0]}/{parsed[1]}".lower()
            if key not in dedup_obs_by_key:
                dedup_obs_by_key[key] = obs
            else:
                # Merge readme if a secondary channel captured richer context
                existing = dedup_obs_by_key[key]
                if not existing.get("readme") and obs.get("readme"):
                    existing["readme"] = obs["readme"]

        unique_keys = list(dedup_obs_by_key.keys())
        stats = {
            "total_scanned": len(unique_keys),
            "dedup_skipped": 0,
            "rule_filtered": 0,
            "triage_filtered": 0,
            "deep_evaluated": 0,
            "featured_count": 0,
            "watchlist_count": 0,
        }

        existing_evals = self._load_existing_evaluations(sb, eval_table, unique_keys)

        snapshots_to_upsert: list[dict] = []
        eval_rows_to_upsert: list[dict] = []
        stage2_survivors: list[tuple[dict, str, dict]] = []

        for repo_key, obs in dedup_obs_by_key.items():
            prelim_metrics = obs.get("metrics") if isinstance(obs.get("metrics"), dict) else {}
            prelim_extra = obs.get("extra") if isinstance(obs.get("extra"), dict) else {}
            prelim_stars = int(prelim_metrics.get("stars") or prelim_extra.get("stars") or 0)
            prelim_home = str(prelim_extra.get("homepage") or prelim_extra.get("homepage_url") or "")

            skip, _ = should_skip_dedup(
                existing_evals.get(repo_key),
                current_stars=prelim_stars,
                current_homepage=prelim_home,
                reference_date=report_date,
            )
            if skip:
                stats["dedup_skipped"] += 1
                continue

            snapshot = enrich_github_snapshot(
                obs,
                snapshot_date=report_date,
                fetch_github_api=enable_network_probes,
            )
            if not snapshot:
                continue

            # Re-check dedup after GitHub API completion in case homepage/stars changed
            skip_after_api, _ = should_skip_dedup(
                existing_evals.get(snapshot["repo_key"]),
                current_stars=snapshot["stars_count"],
                current_homepage=snapshot["homepage_url"],
                reference_date=report_date,
            )
            if skip_after_api:
                stats["dedup_skipped"] += 1
                continue

            snapshots_to_upsert.append(snapshot)

            passed_rule, reject_reason, license_tier = evaluate_stage1_hard_rules(
                snapshot,
                reference_date=report_date,
            )
            if not passed_rule:
                stats["rule_filtered"] += 1
                eval_rows_to_upsert.append({
                    "topic_id": self.topic_id,
                    "repo_key": snapshot["repo_key"],
                    "repo_full_name": snapshot["repo_full_name"],
                    "snapshot_date": report_date,
                    "stage_reached": "FILTERED_RULE",
                    "reject_reason": reject_reason,
                    "license_tier": license_tier,
                    "primary_playbook": None,
                    "secondary_playbooks": [],
                    "final_score": 0,
                    "grade": "C",
                    "domain_tags": [],
                    "evaluation_payload": {},
                    "stars_at_eval": snapshot["stars_count"],
                    "homepage_at_eval": snapshot["homepage_url"],
                })
                continue

            triage = run_stage2_fast_triage(snapshot)
            if not triage.get("is_saas_candidate"):
                stats["triage_filtered"] += 1
                eval_rows_to_upsert.append({
                    "topic_id": self.topic_id,
                    "repo_key": snapshot["repo_key"],
                    "repo_full_name": snapshot["repo_full_name"],
                    "snapshot_date": report_date,
                    "stage_reached": "FILTERED_TRIAGE",
                    "reject_reason": triage.get("triage_reject_reason") or "triage_rejected",
                    "license_tier": license_tier,
                    "primary_playbook": None,
                    "secondary_playbooks": [],
                    "final_score": 0,
                    "grade": "C",
                    "domain_tags": triage.get("domain_tags") or [],
                    "evaluation_payload": {"triage": triage},
                    "stars_at_eval": snapshot["stars_count"],
                    "homepage_at_eval": snapshot["homepage_url"],
                })
                continue

            stage2_survivors.append((snapshot, license_tier, triage))

        # Prioritize higher-star / faster-growing candidates if more than max_deep_candidates survive Stage 2
        stage2_survivors.sort(
            key=lambda tup: (
                1 if tup[1] == "GREEN" else 0,
                int(tup[0].get("stars_delta_24h") or 0),
                int(tup[0].get("stars_count") or 0),
            ),
            reverse=True,
        )

        evaluated_cards: list[dict] = []
        for snapshot, license_tier, triage in stage2_survivors[:max_deep_candidates]:
            intel = probe_external_commercial_intel(
                snapshot,
                triage,
                enable_network=enable_network_probes,
            )
            card = run_stage4_deep_evaluation(
                snapshot,
                triage,
                intel,
                license_tier=license_tier,
            )
            if not card:
                continue
            stats["deep_evaluated"] += 1
            evaluated_cards.append(card)
            eval_rows_to_upsert.append({
                "topic_id": self.topic_id,
                "repo_key": snapshot["repo_key"],
                "repo_full_name": snapshot["repo_full_name"],
                "snapshot_date": report_date,
                "stage_reached": "EVALUATED",
                "reject_reason": "",
                "license_tier": license_tier,
                "primary_playbook": card["primary_playbook"],
                "secondary_playbooks": card["secondary_playbooks"],
                "final_score": card["final_score"],
                "grade": card["grade"],
                "domain_tags": card["domain_tags"],
                "evaluation_payload": card,
                "stars_at_eval": snapshot["stars_count"],
                "homepage_at_eval": card["homepage_url"] or snapshot["homepage_url"],
            })

        evaluated_cards.sort(key=lambda c: c["final_score"], reverse=True)

        featured_blueprints = [
            c for c in evaluated_cards if c["grade"] in ("S", "A")
        ][:3]
        featured_keys = {c["repo_key"] for c in featured_blueprints}

        watchlist_items = [
            {
                "repo_full_name": c["repo_full_name"],
                "html_url": c["html_url"],
                "homepage_url": c["homepage_url"],
                "stars_count": c["stars_count"],
                "stars_delta_24h": c["stars_delta_24h"],
                "license_spdx": c["license_spdx"],
                "license_tier": c["license_tier"],
                "grade": c["grade"],
                "final_score": c["final_score"],
                "primary_playbook": c["primary_playbook"],
                "primary_playbook_label": c["primary_playbook_label"],
                "domain_tags": c["domain_tags"],
                "highlight": c["watchlist_highlight"],
                "blocker": c["watchlist_blocker"],
            }
            for c in evaluated_cards
            if c["repo_key"] not in featured_keys and c["grade"] in ("S", "A", "B")
        ][:10]

        stats["featured_count"] = len(featured_blueprints)
        stats["watchlist_count"] = len(watchlist_items)

        rolling_rows = self._load_rolling_evaluations(sb if not dry_run else None, eval_table, report_date)
        current_for_clusters = [
            r for r in eval_rows_to_upsert if r["stage_reached"] == "EVALUATED"
        ]
        cluster_signals = detect_rolling_clusters([*rolling_rows, *current_for_clusters])

        report_payload = {
            "report_date": report_date,
            "topic_id": self.topic_id,
            "topic_order": self.topic_order,
            "topic_title": self.topic_title,
            "topic_subtitle": self.topic_subtitle,
            "stats_summary": stats,
            "featured_blueprints": featured_blueprints,
            "watchlist_items": watchlist_items,
            "cluster_signals": cluster_signals,
            "published": table_suffix == "",
        }

        ok, contract_reason = validate_daily_topic_report_contract(report_payload)
        if not ok:
            raise RuntimeError(f"Topic report failed consumer contract validation: {contract_reason}")

        report_payload["markdown_digest"] = render_saas_topic_markdown(report_payload)

        if sb is not None and not dry_run:
            db_snapshots = [
                {
                    k: v
                    for k, v in snap.items()
                    if k not in ("tree_checked", "octopus_web_search")
                }
                for snap in snapshots_to_upsert
            ]
            if db_snapshots:
                sb.table(snap_table).upsert(db_snapshots, on_conflict="repo_key").execute()
            if eval_rows_to_upsert:
                sb.table(eval_table).upsert(eval_rows_to_upsert, on_conflict="topic_id,repo_key").execute()
            sb.table(report_table).upsert(report_payload, on_conflict="report_date,topic_id").execute()
            print(
                f"  ✅ 已写入 {report_table} [{report_date}]: "
                f"S/A 立项卡={len(featured_blueprints)}, B 级观察池={len(watchlist_items)}, "
                f"赛道聚簇={len(cluster_signals)}"
            )

        return report_payload


TOPIC_PROCESSORS: list[BaseTopicProcessor] = [
    SaasOpportunityProcessor(),
]


def run_all_topics(
    *,
    report_date: str,
    sb: Any | None = None,
    observations: list[dict] | None = None,
    table_suffix: str = "",
    dry_run: bool = False,
    enable_network_probes: bool = True,
    max_deep_candidates: int = 12,
    output_dir: Path | None = None,
) -> list[dict]:
    if observations is None:
        if sb is None:
            raise ValueError("Either `sb` or `observations` must be provided")
        observations = fetch_daily_github_observations(sb, report_date)

    print(f"📡 命题研判引擎启动 | date={report_date} | 候选 GitHub 观察记录={len(observations)} 条")

    reports: list[dict] = []
    for processor in TOPIC_PROCESSORS:
        print(f"\n── 执行 [{processor.topic_title}] ──")
        report = processor.run(
            report_date=report_date,
            observations=observations,
            sb=sb,
            table_suffix=table_suffix,
            dry_run=dry_run,
            enable_network_probes=enable_network_probes,
            max_deep_candidates=max_deep_candidates,
        )
        reports.append(report)

        if output_dir is not None:
            output_dir.mkdir(parents=True, exist_ok=True)
            stem = f"{report_date}_{processor.topic_id}"
            (output_dir / f"{stem}.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            (output_dir / f"{stem}.md").write_text(
                report["markdown_digest"],
                encoding="utf-8",
            )

    return reports
