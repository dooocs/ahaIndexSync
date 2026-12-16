# ahaIndexSync

ahaIndexSync 是 Octopus 的 AI 日报消费者。Octopus 采集来源、正文、评论和媒体，保存原始观察记录。日报订阅将选定来源投影到 Supabase 的 `raw_items` 和 `items_content`。其他消费者可以独立选择来源和处理日期。

## 执行流程

1. 按业务日期确认 Octopus 已完成采集，按 `sync_daily_sources` 订阅读取共享原始记录。Sync 在一个数据库事务中写入日报输入和正文，并按回执里的条目加工。
2. 聚合同日推文，生成摘要，对候选内容去重。日报读取 Octopus 保存的链接状态、评论、GitHub 元数据和相关搜索结果。
3. 对候选内容做二层增厚（HN 评论、GitHub 生态、Web 搜索）、精排并核实归档，沿用现有官网发布入口。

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
| `item_enrichments` | 第二层增厚数据（HN 评论 / GitHub 生态 / Web 搜索） |

Process、Enrich、Rank 和月度归档摘要使用 DeepSeek V4.1 Flash。在 GitHub Actions 的 Repository secrets 中设置 `DEEPSEEK_API_KEY`，本地运行使用同名环境变量。启用模板的 `model` 填 `deepseek-flash`，`model_base_url` 填 `https://api.deepseek.com`。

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

[Cloudflare 定时调度](cloudflare/scheduler/)的生产日报任务最多等待采集 100 分钟，手动任务立即核对。部分渠道失败时记录渠道并加工可用素材。整批失败、缺少应采渠道或订阅为空时，处理在排序前终止。

### 日报选题与精排 v3

先部署兼容的读取代码，再在目标环境应用 [六份编辑与评分模板](supabase/migrations/20261217010000_daily_editorial_v3.sql)。迁移要求六份模板都已启用且为版本 1，或已与目标内容相同。它保留模型、温度、接口及其他栏目配置。升级前请保存这六行模板及版本，回滚时先整体恢复模板，再回退代码。仅部署代码会继续使用原评分方式。

编辑和精排都读取本期的原始材料，正文最多取前 1200 字符。精排另外参考前三个自然日的标题，将原始材料与生成稿分开。禁止根据上榜、下载或收录时间推断首发。事件标识供同一期跨批次去重，往期相似事件仍依赖模型判断。

精排按时效 25 分、证据 25 分、影响 20 分、行动价值 20 分和读者匹配 10 分计算，另扣营销、重复及政治内容分。默认总分至少 50 分（可用 `pipeline_params.rank_min_score` 调节），证据至少 12 分，时效至少 8 分。原文只有标题或模型未通过的候选不补位。各组和特殊标签名额是上限，以全局分数定序。前三条同组时，若其他组的入选稿与第三名相差不超过 8 分，可提到第三位。福利继续单独发布，论文详情排在可见稿件之后。

兼容模式由 `rank_candidate` 开头的 `daily-rank-v3` 标记切换。修改模板时保留此标记、字段和占位符。新模板下的 `rank_detail` 会保存分项、decision、event_key、comment 和最终 selection。余额不足、结构错误重试耗尽或没有可发布稿件时停止发布，保留原展示。内容过滤批次单独跳过并告警。

执行 `python3 -m unittest discover -s tests` 可在无模型和数据库凭证的环境检查提示词渲染、评分响应校验、去重、排序、审计与失败保护。评估模型时应固定输入、分批顺序、增厚资料和历史标题，分别盲评事实一致性与阅读价值，避免用模型自己的平均分判断优劣。
