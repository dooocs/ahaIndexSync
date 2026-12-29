"""Full-text original content reconstruction enricher for non-V2EX briefing items."""

from __future__ import annotations

from typing import Any

from enrichers.base import BaseEnricher, EnrichmentResult
from enrichers.registry import register
from infra.db import table_names
from infra.llm import call_llm, resolve_tier_endpoint
from pipeline.config_loader import PromptConfig
from stages.content_digest_rules import (
    DEFAULT_CONTENT_DIGEST_PROMPT_TEMPLATE,
    extract_digest_inputs,
    is_v2ex_item_dict,
    sanitize_content_digest,
)


@register("content_digest")
class ContentDigestEnricher(BaseEnricher):
    enrichment_type = "content_digest"

    def __init__(self, sb, config, api_key: str = "", table_suffix: str = ""):
        super().__init__(sb, config, api_key, table_suffix)
        self._body_cache: dict[str, str] = {}

    def applies_to(self, item: dict[str, Any]) -> bool:
        ctype = str(item.get("content_type") or "").strip().lower()
        if ctype == "tweet_digest":
            return False
        if is_v2ex_item_dict(item):
            return False
        return True

    def preload(self, items: list[dict[str, Any]], snapshot_date: str) -> None:
        self._body_cache = {}
        if not self.api_key:
            return
        item_ids = [
            str(it.get("item_id") or it.get("processed_item_id") or "")
            for it in items
            if (it.get("item_id") or it.get("processed_item_id")) and self.applies_to(it)
        ]
        item_ids = [iid for iid in dict.fromkeys(item_ids) if iid]
        if not item_ids:
            return

        _, _, _, content_table = table_names(self.table_suffix)
        for i in range(0, len(item_ids), 100):
            chunk = item_ids[i : i + 100]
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
                print(f"  ⚠️ [content_digest] preload {content_table} 失败: {exc}")
                return
            for row in rows:
                iid = str(row.get("item_id") or "")
                body = row.get("enriched_body") or row.get("raw_body") or ""
                if iid and body:
                    self._body_cache[iid] = body

    def _resolve_prompt_cfg(self) -> PromptConfig:
        configured = self.config.get_prompt("enrich_content_digest")
        if configured:
            return configured
        ref = self.config.get_prompt("enrich_v2ex_discussion") or self.config.get_prompt("process_main")
        if ref:
            model = ref.model
            base_url = ref.model_base_url
        else:
            model, base_url, _ = resolve_tier_endpoint("fast")
        return PromptConfig(
            name="enrich_content_digest",
            stage="enrich",
            template=DEFAULT_CONTENT_DIGEST_PROMPT_TEMPLATE,
            model=model,
            model_base_url=base_url,
            temperature=0.25,
            max_retries=2,
            request_interval=0.2,
            version=1,
        )

    def run(self, item: dict[str, Any]) -> EnrichmentResult | None:
        if not self.api_key:
            return None
        item_id = str(item.get("item_id") or item.get("processed_item_id") or "")
        raw_body = self._body_cache.get(item_id, "")
        inputs = extract_digest_inputs(item, raw_body)

        if not inputs["has_substantive_body"] and not inputs["has_comments"]:
            return None

        prompt_cfg = self._resolve_prompt_cfg()
        prompt = prompt_cfg.render(
            title=inputs["title"],
            processed_title=inputs["processed_title"],
            source_name=inputs["source_name"],
            content_type=inputs["content_type"],
            body_status=inputs["body_status"],
            primary_body=inputs["primary_body"],
            comments_text=inputs["comments_text"],
        )

        ai = call_llm(prompt, prompt_cfg, system_prompt="You only output JSON.", api_key=self.api_key)
        sanitized = sanitize_content_digest(
            ai,
            primary_body=inputs["primary_body"] if inputs["has_substantive_body"] else "",
            title=inputs["title"],
            has_comments=inputs["has_comments"],
        )
        if not sanitized:
            return None

        return EnrichmentResult(
            enrichment_type=self.enrichment_type,
            enricher_name=self.name,
            data=sanitized,
        )
