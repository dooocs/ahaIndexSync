"""Use the collected GitHub metadata and related repositories to analyse a project."""

from __future__ import annotations

import json
import time


from enrichers.base import BaseEnricher, EnrichmentResult, SubjectCandidate
from enrichers.registry import register
from enrichers._utils import github_slug, primary_github_repo_for_item, parse_github_repo
from infra.llm import call_llm

@register("github_ecosystem")
class GithubEcosystemEnricher(BaseEnricher):
    enrichment_type = "ecosystem"

    def applies_to(self, item: dict) -> bool:
        if item.get("content_type") != "repo":
            return False
        return primary_github_repo_for_item(item) is not None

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
        readme_excerpt = (repo_info.get("readme_excerpt") or "")[:800]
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
                subject_candidates=[],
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
        subject_candidates: list[SubjectCandidate] = []
        for comp in competitors:
            if not isinstance(comp, dict):
                continue
            name = (comp.get("name") or "").strip().strip("/")
            if not name or "/" not in name:
                continue
            parts = name.split("/")
            c_owner, c_repo = parts[0], parts[1]
            if not c_owner or not c_repo:
                continue
            slug = github_slug(c_owner, c_repo)
            subject_candidates.append(SubjectCandidate(
                slug=slug,
                type="project",
                display_name=f"{c_owner}/{c_repo}",
                description=comp.get("comparison") or f"{full_name} 的竞品",
                metadata={
                    "repo_full_name": f"{c_owner}/{c_repo}",
                    "stars": comp.get("stars"),
                },
                role="mentioned",
                context=f"{full_name} 的生态竞品",
            ))

        data = {
            "repo_full_name": full_name,
            "stars": metrics.get("stars"),
            "topics": topics,
            "competitors": competitors,
            "ecosystem_position": ai.get("ecosystem_position"),
            "maturity": ai.get("maturity"),
            "unique_value": ai.get("unique_value"),
        }

        time.sleep(prompt_cfg.request_interval)

        return EnrichmentResult(
            enrichment_type=self.enrichment_type,
            enricher_name=self.name,
            data=data,
            subject_candidates=subject_candidates,
        )
