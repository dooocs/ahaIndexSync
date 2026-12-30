# ahaIndexSync — 核验与合成引擎 (Verification & Synthesis Layer)

`ahaIndexSync` 是 AmazingIndex（向上研究所）的数据核验、两级推理评估与跨仓快照发布层，位于原始采集仓 [`dooocs/octopus`](https://github.com/dooocs/octopus) 与 Astro 6 SSG 主站 [`dooocs/ahaIndex2`](https://github.com/dooocs/ahaIndex2) 之间。

## 核心职责与自治流水线

1. **中国大陆免费资源核验 (`stages/free_*.py` · `.github/workflows/free-resources.yml`)**
   - 每日 `09:16`（北京时间）抓取一手官方定价页、实名准入条款与国内接入点文档，严格校验三份同源官方 HTTPS 证据，30 小时 TTL 不滚动续期。
   - 经过跨仓消费契约与异常跌落熔断门禁（`stages/public_contract_guard.py`）校验通过后，自动发布至 `ahaIndex2/src/data/free-resources.json`。
2. **开发者工具与学生权益深查 (`stages/deal_*.py` · `.github/workflows/verify-daily-deals.yml`)**
   - 每日 `08:27`、`19:27` 消费 Octopus 最新优惠采集批次，执行确定性预筛（永久排除 Mac/iPad 整机优惠、过期与境外限定项）与两级 LLM 推理核验。
   - 正向推荐强制命中官方网页连续原文引证（`stages.deal_analyst.valid_vote`），契约与熔断校验通过后发布至 `ahaIndex2/src/data/deals.json`（同时驱动主站 `/deals`、`/llms.txt` 与 `/api/v1/verified-deals.json`）。
3. **每日产品关闭核验 (`stages/shutdown_*.py` · `pipeline/shutdown_catalog.py` · `.github/workflows/verify-daily-shutdowns.yml`)**
   - 消费 Octopus `shutdown_sources.yml` 全品类停服采集批次（消费 App、游戏、国内大厂业务、AI/SaaS、开发工具与硬件），同时追踪「今日正式关停 (`closedToday`)」与「今日新宣布停服 (`announcedToday`)」及未来 14 天倒计时预警，执行确定性噪声排除、L1/L2 原文引证核验、跨源去重与 `public_contract_guard --kind shutdowns` 校验，输出 `shutdowns.json`、`decisions.json` 与 `summary.md`（不写主站 UI；Cloudflare Scheduler 默认暂停，按需在 D1 开启 `shutdowns`）。
4. **两级 LLM 路由 (`infra/llm.py`)**
   - **L1 高吞吐初筛 (`fast`)**：默认 `deepseek-flash`（关闭 `thinking`），负责大批量粗筛与摘要聚合。
   - **L2 深度推理复核 (`reasoning`)**：默认 `deepseek-reasoner`（可通过 `AHA_REASONING_MODEL` 切换），负责官方条款核对与多维评分；按目标域名物理隔离 API 密钥。
5. **GSC / GA4 私有迁移审计导出 (`pipeline/seo_migration_export.py` · `.github/workflows/seo-migration-export.yml`)**
   - 聚合 Search Console、GA4 与站内事件指标并推送至私有主控仓 `dooocs/aha-seo-migration`（严禁在公开日志打印明细点击数据）。
6. **Cloudflare 分钟级统一调度 (`cloudflare/scheduler/`)**
   - Cloudflare Worker + D1 统一派发跨三仓 57 次日度核验与站点证书/密钥维护任务，并预留 D1 门控的 `shutdowns` 定时槽位（详见 [`cloudflare/scheduler/README.md`](cloudflare/scheduler/README.md)）。
7. **历史 AI 日报管线（已默认暂停）**
   - `daily.yml` 仅在显式开启 `DAILY_EDITION_ENABLED=true` 或手动 `force=true` 时运行。

## Evals-First 本地验证门禁

任何过滤规则、条款解析、Prompt 路由或跨仓输出结构变更，必须先补充 [`tests/evals/golden_cases.jsonl`](tests/evals/golden_cases.jsonl) 并在本地跑通 100% Golden Evals（由 `.github/workflows/ci-evals.yml` 在每次 PR 强制拦截）：

```bash
python3 -m compileall -q infra pipeline stages enrichers tests main.py
python3 -m pipeline.eval_harness
python3 -m unittest discover tests
node --test cloudflare/scheduler/worker.test.mjs
```

详细工程约束参见 [AGENTS.md](AGENTS.md) 与 [docs/deal-research.md](docs/deal-research.md)。
