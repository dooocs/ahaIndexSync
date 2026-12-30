# AmazingIndex 定时调度

Cloudflare Worker `amazingindex-scheduler` 使用一个 UTC Cron Trigger `* * * * *`。它通过 [workflow_dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event) 向 `dooocs` 下的三个仓库发起运行，分支固定为 `main`。采集、构建、密钥、人工补跑、并发组和事件触发仍由原 GitHub Actions 管理。手动触发时沿用原来的输入默认值。数据库内的 pg_cron 独立运行。

## 北京时间表

| 仓库 | 工作流 | 时间 | 输入 |
| --- | --- | --- | --- |
| octopus | daily_sources.yml | 00:40 | write=true |
| octopus | deal_sources.yml | 07:17 | write_supabase=true |
| octopus | feed_collect.yml | 05:30、09:30、12:30、21:30 | write_supabase=true，include_disabled=false |
| octopus | shutdown_sources.yml | 07:37（需 D1 开启 `shutdowns`） | write_supabase=true |
| ahaIndexSync | free-resources.yml | 09:16 | 默认，在 main 核验发布 |
| ahaIndexSync | daily.yml | 02:00 | scheduled=true，等待采集完成后更新首页情报列表并触发构建 |
| ahaIndexSync | daily-lifecycle.yml | 18:35 | scheduled=true，受 DAILY_LIFECYCLE=preview 控制，只预演 |
| ahaIndexSync | track-radar.yml | 02:15（需 D1 开启 `track-radar`） | scheduled=true, write_supabase=true，判断当日抓取内容是否在 42 个独立开发赛道内 |
| ahaIndexSync | verify-daily-deals.yml | 08:27、19:27 | publish=true，无指定日期 |
| ahaIndexSync | verify-daily-shutdowns.yml | 08:47、19:47（需 D1 开启 `shutdowns`） | 默认（核验并生成每日报告，不写主站） |
| ahaIndexSync | weekly-people.yml | 每周一 06:25 | publish=true，自动核验并发布每周人物名录（去旧迎新） |
| ahaIndex2 | feed-deploy.yml | 05:50、09:50、12:50、21:50 | 默认，保留 feed-updated 事件即时发布 |
| ahaIndex2 | google-login-keys.yml | 每小时 13 分和 43 分 | 默认 |
| ahaIndex2 | https-expiry.yml | 11:47、23:47 | drill=false |
| ahaIndex2 | people-avatars.yml | 05:30 | dry_run=false |
| ahaIndex2 | renew-https.yml | 10:17 | mode=auto |

平日基础计划共 67 次日度派发（每周一额外运行 1 次每周人物名录自动核验与去旧迎新；保留每日采集、首页情报生产及每日 4 班动态消费与发布）；在 D1 开启 `shutdowns` 门控后每日增加 3 次，开启 `track-radar` 门控后每日增加 1 次。未计入手动、push、repository_dispatch 和下游触发。原有 pipeline-done 会继续独立触发网站和证书任务。实际执行时间取决于 GitHub 排队情况。

## 部署与切换

1. 在 Cloudflare 创建 D1 `amazingindex-scheduler`，执行 `schema.sql`。其中只存仓库开关和派发记录。空表默认暂停。把数据库作为 `DB` 绑定到同名 Worker。
2. 配置仅允许上述三个仓库、Actions 读写和必需 Metadata 读取的专用 GitHub fine-grained token。仅在 Worker 的加密 Secret `GH_DISPATCH_TOKEN` 中存储。轮换时先写入新版本并演练，验证后再撤销旧凭据。到期、撤销或组织未批准都会阻断定时运行。不要上传本机 gh 的登录凭据。
3. 以模块模式部署 `worker.mjs`，兼容日期 2026-05-01，开启 Workers Logs，关闭 workers.dev、预览 URL 和 HTTP 路由。添加上述每分钟 Cron Trigger。添加或修改后需等待[调度传播](https://developers.cloudflare.com/workers/configuration/cron-triggers/)，最多可能要 15 分钟。只用一个配置来源维护 Cron。
4. 运行下面的演练，确认 D1、GitHub 运行 ID 以及两个域名的演练步骤。分别在时间空档移除仓库的 on.schedule，再按仓库打开 D1 开关。检查切换点是否有旧任务排队，避免手动重复运行。不要让新旧定时器同时负责同一个时段。

在 Cloudflare D1 控制台运行演练，切换前即可使用。演练在下一次 tick 运行一次真实的 HTTPS 检测，启用模拟阈值和独立缓存，不续签证书。

```sql
INSERT OR REPLACE INTO enabled VALUES ('probe',unixepoch());
SELECT datetime(slot,'unixepoch'), repo, file, state, attempts, status, run_id
FROM dispatches ORDER BY slot DESC LIMIT 20;
-- 记录确认后清掉演练开关
DELETE FROM enabled WHERE repo='probe';
```

每个仓库切换时单独执行对应的语句。时间戳之前的任务不会回放。

```sql
INSERT OR IGNORE INTO enabled VALUES ('octopus',unixepoch());
INSERT OR IGNORE INTO enabled VALUES ('ahaIndexSync',unixepoch());
INSERT OR IGNORE INTO enabled VALUES ('ahaIndex2',unixepoch());
-- 按需开启「今日产品关闭」定时采集与核验（默认关闭）
INSERT OR IGNORE INTO enabled VALUES ('shutdowns',unixepoch());
```

## 监控与恢复

- 每分钟检查最近 10 分钟。按计划 UTC 分钟、仓库、工作流唯一占位。GitHub 明确限流时按 Retry-After 或配额重置时间等待，至少等一分钟，窗口内总共最多尝试三次。超出窗口需人工核对。派发记录保留约 90 天。
- `accepted` 只表明 GitHub 已接收。用 `run_id` 查看 Actions 的步骤和业务日志。若 GitHub 返回 204 无 ID，按仓库、文件、workflow_dispatch 和时间查找。运行失败仍由 GitHub Actions 通知设置决定是否发邮件。
- 每次派发失败会把本次 Worker 调用标为失败。关注 Workers Logs、Cron Events、D1 中的 `limited` 和 `rejected`。如果记录停在 `sending` 或 `unknown`，包括网络超时和服务端 5xx，先检查 Actions 是否已创建运行，再按表格的原始输入补跑。不要盲目重放生产日报。
- 如果 Worker、D1、GitHub API 或凭据不可用，GitHub 可能没有运行记录，也不会发 Actions 失败通知。单靠 Worker 本身无法发现整条定时链路停摆。每次轮换后检查演练和下一趟正常运行。
- 暂停单仓库可执行 `DELETE FROM enabled WHERE repo='octopus'`，按需替换名称。已经发出的运行继续执行。回滚时先暂停对应仓库，确认无在途派发，恢复该仓库迁移前的工作流及其 schedule 条件，再检查下一次执行。不要还原同期其他业务改动。

## 本地验证

使用 Node.js 22.13 或更新版本运行 `node --test worker.test.mjs`。使用内存 SQLite 和模拟 GitHub 响应，无生产写入。修改计划时同时更新上表、测试与工作流参数，保持手动运行默认值不变。
