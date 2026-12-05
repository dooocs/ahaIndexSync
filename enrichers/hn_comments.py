"""Analyse the Hacker News comments collected with a story."""

from __future__ import annotations

import json
import time


from enrichers.base import BaseEnricher, EnrichmentResult, SubjectCandidate
from enrichers.registry import register
from enrichers._utils import github_slug
from infra.llm import call_llm

def _strip_html(text: str) -> str:
    import re
    text = re.sub(r"<p>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&#x27;", "'").replace("&quot;", '"').replace("&gt;", ">").replace("&lt;", "<").replace("&amp;", "&")
    return text.strip()


@register("hn_comments")
class HNCommentsEnricher(BaseEnricher):
    enrichment_type = "comments"

    def applies_to(self, item: dict) -> bool:
        if item.get("source_name") != "HackerNews":
            return False
        metrics = item.get("raw_metrics") or {}
        if isinstance(metrics, str):
            try:
                metrics = json.loads(metrics)
            except Exception:
                metrics = {}
        return bool(metrics.get("hn_id"))

    def run(self, item: dict) -> EnrichmentResult | None:
        metrics = item.get("raw_metrics") or {}
        if isinstance(metrics, str):
            try:
                metrics = json.loads(metrics)
            except Exception:
                metrics = {}
        hn_id = metrics.get("hn_id")
        if not hn_id:
            return None

        context = item.get("extra") or {}
        if isinstance(context, str):
            context = json.loads(context)
        comments = [c for c in context.get("top_comments", []) if isinstance(c, dict) and c.get("text")]
        if not comments:
            return None
        top = comments[:20]

        comments_text = "\n\n".join(
            f"[{c.get('points', 0)}] {c.get('author', '')}: {_strip_html(c['text'])[:400]}"
            for c in top
        )

        prompt_cfg = self.config.get_prompt("enrich_hn_comments")
        if not prompt_cfg or not self.api_key:
            return EnrichmentResult(
                enrichment_type=self.enrichment_type,
                enricher_name=self.name,
                data={
                    "hn_id": hn_id,
                    "comment_count": len(comments),
                    "top_comments_raw": [
                        {"points": c.get("points", 0), "author": c.get("author", ""), "text": _strip_html(c["text"])[:300]}
                        for c in top[:3]
                    ],
                    "llm_skipped": True,
                },
                subject_candidates=[],
            )

        prompt = prompt_cfg.render(
            title=item.get("processed_title") or item.get("raw_title") or "",
            summary=item.get("summary") or "",
            comments_text=comments_text,
        )

        ai = call_llm(prompt, prompt_cfg, system_prompt="You only output JSON.", api_key=self.api_key)
        if not ai:
            return None

        alternative_repos = ai.get("alternative_repos") or []
        subject_candidates: list[SubjectCandidate] = []
        seen_slugs: set[str] = set()
        for full in alternative_repos:
            if not isinstance(full, str) or "/" not in full:
                continue
            full = full.strip().strip("/")
            parts = full.split("/")
            if len(parts) < 2:
                continue
            owner, repo = parts[0], parts[1]
            if not owner or not repo:
                continue
            slug = github_slug(owner, repo)
            if slug in seen_slugs:
                continue
            seen_slugs.add(slug)
            subject_candidates.append(SubjectCandidate(
                slug=slug,
                type="project",
                display_name=f"{owner}/{repo}",
                description=f"HN 评论中提到的替代方案（{item.get('processed_title', '')[:30]}）",
                metadata={"repo_full_name": f"{owner}/{repo}"},
                role="mentioned",
                context="HN 评论提及",
            ))

        data = {
            "hn_id": hn_id,
            "comment_count": len(comments),
            "analyzed_top_n": len(top),
            "sentiment": ai.get("sentiment"),
            "core_debate": ai.get("core_debate"),
            "top_insights": ai.get("top_insights") or [],
            "top_comments_raw": [
                {"points": c.get("points", 0), "author": c.get("author", ""), "text": _strip_html(c["text"])[:300]}
                for c in top[:3]
            ],
            "alternatives": ai.get("alternatives") or [],
            "alternative_repos": alternative_repos,
            "valuable_links": ai.get("valuable_links") or [],
        }

        time.sleep(prompt_cfg.request_interval)

        return EnrichmentResult(
            enrichment_type=self.enrichment_type,
            enricher_name=self.name,
            data=data,
            subject_candidates=subject_candidates,
        )
