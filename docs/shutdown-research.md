# 今日产品关闭追踪与核验 (`verify-daily-shutdowns.yml`)

独立工作流 `.github/workflows/verify-daily-shutdowns.yml` 消费 `dooocs/octopus` 的 `shutdown_sources.yml` 采集批次（`extra.source_tag = "产品关闭"`），覆盖全品类互联网产品与服务停服（消费 App、游戏、国内大厂业务、AI / SaaS、开发者工具与智能硬件）。本流水线独立运行，不修改主站 `ahaIndex2` 页面，也不影响日报或福利清单。

## 双口径与输出结构

以北京时间（`Asia/Shanghai`）为准，同时追踪两类停服事件并输出 `reviewed-shutdowns/shutdowns.json`、`decisions.json` 与 `summary.md`：

1. **`closedToday`（今日正式关停）**：`effectiveDate == today`，`countdownDays == 0`；若当天突然宣布并当天关停，额外标记 `sameDayAnnouncement: true`。
2. **`announcedToday`（今日新宣布停服）**：`announcedDate == today` 且尚未到正式关停日（或同日披露已关停），给出精确 `countdownDays`（未知关停日时为 `null`）。
3. **`upcomingSoon`（未来 14 天即将关停预警）**：`today < effectiveDate <= today + 14 天`，帮助提前安排数据导出与迁移。
4. **`candidates`（待人工核验线索）**：未获官方确认的社区传闻、缺少有效原文引证或缺少明确日期的线索，不混入已核验清单，也不泄漏内部分数或原始上下文。

## 两级核验与反幻觉门禁

- **确定性噪声过滤 (`stages/shutdown_rules.py`)**：在进入 LLM 前直接排除游戏例行停服维护（如“停服维护 2 小时”）、线下门店/股市收盘/道路封闭等非互联网产品新闻、系统设置关闭教程。
- **两级 LLM 路由 (`stages/shutdown_analyst.py`)**：L1 `deepseek-flash`（关闭 `thinking`）高吞吐初筛；L2 `deepseek-reasoner` 深度核验并提取结构化日期、影响度与迁移建议，异常时优雅回退至 L1。
- **强制原文引证 (`valid_shutdown_vote`)**：任何正向停服判定（`isShutdown: true`）都必须从输入 `evidence` 原样连续复制 6–120 字原文片段，严禁模型改写或捏造日期。
- **跨源去重**：同一产品被多家来源报道时自动按归一化产品名合并 `sources[]`，优先保留更高可信源（`official > registry > media > community`）的主证据。
- **契约与 Golden Evals 门禁**：输出必须通过 `stages/public_contract_guard.py --kind shutdowns` 与 `pipeline/eval_harness.py`（100% Golden Eval 通过率）。

## 本地运行与定时开启

直接基于 Octopus 导出的 JSONL 本地运行（可离线确定性模式或联网 LLM 模式）：

```bash
python3 -m pipeline.shutdown_catalog \
  --input-jsonl ../octopus/outputs/shutdowns/raw_items.jsonl \
  --output reviewed-shutdowns \
  --no-llm
python3 -m stages.public_contract_guard --kind shutdowns --catalog reviewed-shutdowns/shutdowns.json
```

定时调度已写入 `cloudflare/scheduler/worker.mjs`（北京时间 07:37 采集，08:47 / 19:47 核验），默认关闭；如需开启自动运行，在 Cloudflare D1 控制台执行：

```sql
INSERT OR IGNORE INTO enabled VALUES ('shutdowns', unixepoch());
```
