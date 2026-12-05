"""Interpret related articles collected by Octopus for the daily briefing."""

from __future__ import annotations

import json
import time

from enrichers.base import BaseEnricher, EnrichmentResult
from enrichers.registry import register
from infra.llm import call_llm


@register("web_search")
class WebSearchEnricher(BaseEnricher):
    enrichment_type = "web_context"

    def applies_to(self, item: dict) -> bool:
        ct = item.get("content_type", "")
        return ct in ("article", "hf_papers")

    def run(self, item: dict) -> EnrichmentResult | None:
        title = item.get("processed_title") or item.get("raw_title") or ""
        extra = item.get("extra") or {}
        if isinstance(extra, str):
            extra = json.loads(extra)
        context = extra.get("web_search") or {}
        query = context.get("query") or title
        results = context.get("results") or []
        if not results:
            return None

        # 格式化搜索结果供 LLM 分析
        results_text = "\n\n".join(
            f"[{i+1}] {r.get('title', '')}\nURL: {r.get('url', '')}\n{r.get('content', '')[:300]}"
            for i, r in enumerate(results)
        )

        prompt_cfg = self.config.get_prompt("enrich_web_search")
        if not prompt_cfg or not self.api_key:
            # 无 LLM：直接返回原始搜索结果
            return EnrichmentResult(
                enrichment_type=self.enrichment_type,
                enricher_name=self.name,
                data={
                    "search_query": query,
                    "related_articles": [
                        {"title": r.get("title", ""), "url": r.get("url", ""), "snippet": (r.get("content") or "")[:200]}
                        for r in results[:5]
                    ],
                    "key_discussions": [],
                    "llm_skipped": True,
                },
            )

        prompt = prompt_cfg.render(
            title=title,
            source_name=item.get("source_name", ""),
            results_text=results_text,
        )

        ai = call_llm(prompt, prompt_cfg, system_prompt="You only output JSON.", api_key=self.api_key)
        if not ai:
            return None

        time.sleep(prompt_cfg.request_interval)

        return EnrichmentResult(
            enrichment_type=self.enrichment_type,
            enricher_name=self.name,
            data={
                "search_query": query,
                "related_articles": ai.get("related_articles") or [],
                "key_discussions": ai.get("key_discussions") or [],
            },
        )
