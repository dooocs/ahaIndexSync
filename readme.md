# ahaIndexSync

ahaIndexSync 是 Octopus 的 AI 日报消费者。Octopus 采集来源、正文、评论和媒体，保存原始观察记录。日报订阅将选定来源投影到 Supabase 的 `raw_items` 和 `items_content`。其他消费者可以独立选择来源和处理日期。

## 执行流程

1. 按业务日期确认 Octopus 已完成采集，按 `sync_daily_sources` 订阅读取共享原始记录。Sync 在一个数据库事务中写入日报输入和正文，并按回执里的条目加工。
2. 聚合同日推文，生成摘要，对候选内容去重。日报读取 Octopus 保存的链接状态、评论、GitHub 元数据和相关搜索结果。
3. 生成主题洞察、排序并核实归档，沿用现有官网发布入口。

## 配置表

| 表 | 用途 |
|---|---|
| `sync_daily_sources` | 日报订阅、来源名称和内容类型映射 |
| `octp_scrape_runs`、`octp_raw_item_observations` | 采集批次与各渠道的原始素材 |
| `prompt_templates` | 所有 Prompt 模板（含模型、温度等） |
| `rank_group_configs` | 精排分组定义 |
| `tag_slot_configs` | 特殊标签每日名额 |
| `pipeline_params` | 全局参数 KV |
| `display_metrics_configs` | 前端展示指标 |
| `pipeline_runs` | Pipeline 执行记录 |
| `item_enrichments` | 第二层增厚数据（社区反馈 / 竞品 / 历史） |
| `subjects` | 被追踪的事物（project/product/org/person/concept） |
| `subject_mentions` | item 与 subject 的多对多关联 |
| `subject_aliases` | 人工 slug 合并通道 |

### Enrich 相关参数（`pipeline_params`）

| key | 默认 | 说明 |
|---|---|---|
| `enrich_enabled` | `true` | 一键关闭 Enrich 阶段 |
| `enrich_timeout` | `3600` | Enrich 总体超时秒数 |
| `enrich_max_workers` | `5` | item 级并发线程数 |
| `coarse_filter_min_aha` | `0.25` | 粗排 aha_index 下限 |

## 本地运行

用 `.env.example` 配置 Supabase 和模型凭证。在日报后台调整订阅，在 Octopus 后台调整采集。测试与生产从同一批素材读取，分别写入各自的加工表。

```bash
pip install -r requirements.txt
python main.py --check-input --date YYYY-MM-DD
python main.py --mode test --suffix _test --date YYYY-MM-DD
```

定时任务最多等待采集 100 分钟，手动任务立即核对。部分渠道失败时记录渠道并加工可用素材。整批失败、缺少应采渠道或订阅为空时，处理在排序前终止。
