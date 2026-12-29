"""Use the collected GitHub metadata and related repositories to analyse a project."""

from __future__ import annotations

import json
import time


from enrichers.base import BaseEnricher, EnrichmentResult
from enrichers.registry import register
from enrichers._utils import clean_body_for_llm, primary_github_repo_for_item, split_body_and_comments
from infra.db import table_names
from infra.llm import call_llm

@register("github_ecosystem")
class GithubEcosystemEnricher(BaseEnricher):
    enrichment_type = "ecosystem"

    def __init__(self, sb, config, api_key: str = "", table_suffix: str = ""):
        super().__init__(sb, config, api_key, table_suffix)
        self._readme_cache: dict[str, str] = {}

    def applies_to(self, item: dict) -> bool:
        if item.get("content_type") != "repo":
            return False
        return primary_github_repo_for_item(item) is not None

    def preload(self, items: list[dict], snapshot_date: str) -> None:
        self._readme_cache = {}
        if not self.api_key or not self.config.get_prompt("enrich_github_ecosystem"):
            return
        repo_ids = [
            str(it["item_id"])
            for it in items
            if it.get("item_id") and self.applies_to(it)
        ]
        if not repo_ids:
            return
        _, _, _, content_table = table_names(self.table_suffix)
        for i in range(0, len(repo_ids), 100):
            chunk = repo_ids[i : i + 100]
            try:
                rows = (
                    self.sb.table(content_table)
                    .select("item_id, raw_body, enriched_body")
                    .in_("item_id", chunk)
                    .execute()
                    .data
                    or []
                )
            except Exception as exc:
                print(f"  ⚠️ [github_ecosystem] preload {content_table} 失败: {exc}")
                return
            for row in rows:
                iid = str(row.get("item_id") or "")
                body_src = row.get("enriched_body") or row.get("raw_body") or ""
                primary, _ = split_body_and_comments(body_src)
                cleaned = clean_body_for_llm(primary, max_chars=3500)
                if iid and cleaned:
                    self._readme_cache[iid] = cleaned

    def run(self, item: dict) -> EnrichmentResult | None:
        repo_tuple = primary_github_repo_for_item(item)
        if not repo_tuple:
            return None
        owner, repo = repo_tuple
        full_name = f"{owner}/{repo}"

        repo_info = item.get("extra") or {}
        if isinstance(repo_info, str):
            repo_info = json.loads(repo_info)
        metrics = item.get("raw_metrics") or {}
        topics = repo_info.get("topics") or []
        candidates = repo_info.get("related_repositories") or []
        item_id = str(item.get("item_id") or "")
        readme_excerpt = self._readme_cache.get(item_id) or clean_body_for_llm(
            repo_info.get("readme_excerpt") or "", max_chars=3500
        )
        if not readme_excerpt:
            readme_excerpt = (item.get("summary") or "")[:500]

        candidates_text = "\n".join(
            f"- {c['full_name']} (⭐{c['stargazers_count']}) — {(c.get('description') or '')[:120]}"
            for c in candidates
        ) or "（未搜索到相关 repo）"

        prompt_cfg = self.config.get_prompt("enrich_github_ecosystem")
        if not prompt_cfg or not self.api_key:
            return EnrichmentResult(
                enrichment_type=self.enrichment_type,
                enricher_name=self.name,
                data={
                    "repo_full_name": full_name,
                    "topics": topics,
                    "stars": metrics.get("stars"),
                    "candidates_raw": [{"name": c["full_name"], "stars": c["stargazers_count"]} for c in candidates],
                    "llm_skipped": True,
                },
            )

        prompt = prompt_cfg.render(
            repo_full_name=full_name,
            stars=str(metrics.get("stars") or 0),
            topics=", ".join(topics) if topics else "（无）",
            description=repo_info.get("description") or "",
            readme_excerpt=readme_excerpt,
            candidates_text=candidates_text,
        )

        ai = call_llm(prompt, prompt_cfg, system_prompt="You only output JSON.", api_key=self.api_key)
        if not ai:
            return None

        competitors = ai.get("competitors") or []
        saas_potential = ai.get("saas_potential")
        if saas_potential not in ("high", "medium", "low"):
            saas_potential = None
        saas_angle = (ai.get("saas_angle") or "").strip()[:60] or None
        data = {
            "repo_full_name": full_name,
            "stars": metrics.get("stars"),
            "topics": topics,
            "competitors": competitors,
            "ecosystem_position": ai.get("ecosystem_position"),
            "maturity": ai.get("maturity"),
            "unique_value": ai.get("unique_value"),
        }
        if saas_potential:
            data["saas_potential"] = saas_potential
        if saas_angle:
            data["saas_angle"] = saas_angle

        time.sleep(prompt_cfg.request_interval)

        return EnrichmentResult(
            enrichment_type=self.enrichment_type,
            enricher_name=self.name,
            data=data,
        )
