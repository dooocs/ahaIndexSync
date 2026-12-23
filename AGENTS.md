# ahaIndexSync Agent Guide

This guide applies to the `ahaIndexSync` repository. Run git, unit tests, and
Golden Evals from this repository root.

## Project Shape

- `infra/llm.py`: Two-tier LLM client & provider router:
  - **L1 Fast Tier (`fast`)**: Defaults to `deepseek-flash` (`thinking: disabled`)
    for high-volume coarse screening, deduplication, and tagging.
  - **L2 Reasoning Tier (`reasoning`)**: Defaults to `deepseek-reasoner` (or
    `AHA_REASONING_MODEL` on a trusted HTTPS `AHA_REASONING_BASE_URL` allowlist)
    for deep terms verification (`stages/deal_analyst.py` `DEEP` pass) and
    high-precision synthesis, with graceful fallback to L1 on transient errors.
- `stages/quality_gates.py` & `stages/coarse_filter.py`: Deterministic pre-LLM
  hygiene gates (URL newline/`%20` sanitization, stale-date rejection, low-star
  HackerNews GitHub repo filtering, bare video & paywall filtering).
- `stages/deal_*` & `stages/free_*`: Official-evidence verification pipelines
  for Mainland China developer free tiers (`free-resources.json`) and deals
  (`deals.json`).
  - **Mandatory Verbatim Quote Rule (`valid_vote`)**: Every positive LLM deal
    recommendation MUST quote an exact contiguous substring of the official
    `evidence` text. Never relax `valid_vote` or allow model-invented URLs.
  - **Hardware Exclusion (`stages/deal_devices.py`)**: Mac and iPad whole-device
    promotions are permanently excluded (`device_offer`), while preserving apps,
    accessories, and developer tools.
- `pipeline/seo_migration_export.py`: Exports sanitized GSC/GA4 migration
  snapshots to the private `dooocs/aha-seo-migration` repository. Never print
  raw traffic tables or credentials to public GitHub Actions logs.
- `cloudflare/scheduler/`: Central Cloudflare Worker (`worker.mjs`) and D1
  dispatch schema for active verification and site maintenance workflows.

## Evals-First Workflow (Mandatory)

Do NOT add ad-hoc hardcoded patches without regression coverage. Whenever a bad
item leaks through or a valid item is wrongly rejected:

1. Append a labeled fixture to `tests/evals/golden_cases.jsonl`.
2. Run the Golden Eval suite and unit tests:

```bash
python3 -m compileall -q infra pipeline stages enrichers tests main.py
python3 -m pipeline.eval_harness
python3 -m unittest discover tests
node --test cloudflare/scheduler/worker.test.mjs
```

3. Verify `100.0%` Golden Eval pass rate before opening a PR.

## Database & Secrets

- Consolidated Supabase instance: Alibaba Cloud Hangzhou (`spb-bp1i9c0v2h0d8a82`).
  `octp_*` tables belong to `dooocs/octopus`; verification and sync tables
  belong to `ahaIndexSync/supabase/migrations/`.
- Never commit API keys, `SUPABASE_SERVICE_ROLE_KEY`, OAuth tokens, or PATs in
  code, comments, or git commit metadata.
- Use `codex/<description>` branches and `gh` CLI for pull requests.
