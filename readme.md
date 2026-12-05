# ahaIndexSync

ahaIndexSync 是 Octopus 的 AI 日报消费者。Octopus 采集来源、正文、评论和媒体，保存原始观察记录。日报订阅将选定来源投影到 Supabase 的 `raw_items` 和 `items_content`。其他消费者可以独立选择来源和处理日期。

## 执行流程

1. 按业务日期读取 `aha_daily_handoff` 的交接记录，核对条目数、ID 摘要及对应正文行。
2. 聚合同日推文，生成摘要，对候选内容去重。日报读取 Octopus 保存的链接状态、评论、GitHub 元数据和相关搜索结果。
3. 生成主题洞察、排序并核实归档，沿用现有官网发布入口。

## 配置表

| 表 | 用途 |
|---|---|
| `octp_pipelines`、`octp_pipeline_runs` | 日报订阅与交接记录 |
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

用 `.env.example` 配置 Supabase 和模型凭证。在 Octopus 的 **Project daily input** 中选择日期与 `test`，完成交接后执行以下命令。生产日报使用独立的生产交接记录。

```bash
pip install -r requirements.txt
python main.py --mode test --suffix _test --date YYYY-MM-DD
```

定时任务最多等待交接一小时。手动运行立即检查交接状态。缺失、失败或输入 ID 不匹配时，处理会在排序前终止。
