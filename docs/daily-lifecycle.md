# 日报清理与恢复

默认只做预演。合并代码不会自动下线文章。搜索统计、打标、影响计算都在 Sync 内完成。前台只消费发布状态。

## 部署顺序

1. 在隔离库应用 ahaIndex2 的站主绑定和本仓库的 `supabase/migrations/20261213060000_daily_lifecycle.sql`。目标是同一个已整合的阿里云实例，需要 `site_owner`、`site_admin_authorize` 和 `display_items`。本功能独立于 #52 的 28 天搜索表现报表。迁移不会改写原始日报，私有表放在 lifecycle schema，公开的构建视图和 RPC 仅供 service_role 使用。
2. 核对初始可见清单、重复 ID、Hacker News 排序和已部署 sitemap。先部署数据库，再部署 ahaIndex2 的 meet-api 更新和站点代码。前台的 main 合并会触发构建。未安装视图时构建应失败。后台 ahaAdmin 的「展示 → 日报清理」最后上线。
3. 配置或核实现有 Actions 变量 CONSOLIDATED_SUPABASE_URL 与密钥 CONSOLIDATED_SUPABASE_SERVICE_ROLE_KEY。设置两个独立的个人只读 OAuth Secret `GSC_OAUTH_JSON` 和 `GA4_OAUTH_JSON`，分别使用 webmasters.readonly 和 analytics.readonly。变量 `GA4_PROPERTY_ID` 使用 AmazingIndex 对应的数字 ID。使用 Python 3.12，凭据只在采集步骤读取。
4. 在默认分支手动运行「日报文章下线预演」，正常后设置 Actions 变量 DAILY_LIFECYCLE=preview 启用北京时间 18:35 的计划。每天重新请求 90 个已定稿自然日，前两天只能预览，重跑不增加天数。每周复核最近一份报告。任务不触发站点发布。
5. 首批核对文章、日期、保护期、历史点击和发布数量。确认清单后，单独点击发布此批。正式执行共用前台生产发布锁，只接受当天有效审批及匹配的清单。恢复按原批次或单篇生成单独待发布清单，恢复后人工保留。已批准未发布的下线批次会在下次同步时失效。

## 放行条件

- 以太平洋时间 D−89 至 D 计点击，有点击保留，搜索无点击时还要校验下述两路阅读信号。首次公开证据使用已部署 sitemap 的首次观测日或已定稿网页曝光的较早日期。无法证明已公开 28 个完整日的文章先保护。仅有旧快照日期不能证明已经公开。
- 分别对齐昨天、前天和此前可信批次的相交日期。单篇或总点击减少、整站异常、快照缺失、日期截断、身份或清单不匹配时不放行。站点地图短时不一致可等发布和缓存更新后再采集。按页查询缺失的 URL 经分组复查仍为空时单列，默认不入选。
- 首次与后续批次都要站主确认。单批 5%、滚动 30 天 10%、90 天 20% 是复核提醒，不能据此绕过人工确认。文章和日期分别计算，恢复不会清掉历史下线计数。禁止全部下线，硬性拦截不能通过人工确认跳过。
- 新快照生成中或失败时旧报告不能用于新审批。查看 GitHub Actions 的失败阶段和后台差异。审批及恢复均需站主令牌、服务端身份验证和 SQL 绑定校验。密钥不可写进前端环境或日志。

## 三路数据的阅读保护

- Search Console 使用已验证的网址前缀 `https://www.amazingindex.com/`，仅查询 web、final。用最新有定稿数据的太平洋日期 D 定位 90 个连续自然日。规则版本变更后，之前其他规则的报告不作为新规则的连续基线。
- GA4 读取 www 主机下 /article/ 详情页的浏览量和互动会话。基于 GA4 返回的媒体资源时区，按小时转换到太平洋时间。只要出现过互动会话就保留。跨小时的同一会话可能重复，因此仅保存是否有互动，不对会话数求和。单独的网页浏览量仅作参考。
- 本站通过已有 Supabase REST 接口查询 user_events，依据 created_at 过滤半开时间区间，覆盖夏令时切换。snapshot_date 仅代表日报日期。只读取文章 ID、事件时间和类型，按时间与文章排序并核对分页总数。click 为打开文章，click_original 为点击原文，两者任一发生均保留。impression 只用于检查数据覆盖。
- 文章记录中的 clicks、impressions 和 last_click 保留原有搜索含义。ga4_views、ga4_engaged、site_clicks 和 original_clicks 分别记录其他来源。三路数据存在重叠，使用并集。无搜索记录的文章同样适用阅读保护。保护不代表排除了所有机器人活动。
- 任一来源查询失败、采样、受阈值限制、天数不全、重复或截断时停止预演。连续预演比较相交日期；已观察到的互动或站内点击丢失会阻止审批。两个候选范围都不会将有阅读信号的文章列为下线候选。
- 使用 `python -m pipeline.traffic_audit` 仅查询并交叉验证，按需附加 `--csv <新文件路径>` 导出文章汇总，无需运行写入数据库的预演。只读检查使用与预演相同的环境变量，在对照表中只统计 Search Console 返回过的文章。仅凭没观察到阅读信号不能判断文章可下线。

## 不落库的预演

已部署迁移后，可以运行 `python -m pipeline.traffic_audit --preview`，或在默认分支手动运行 Verify article readership 并勾选 preview。它通过 GET 读取 daily_review_context，复用预演的三路查询、站点地图核验、逐组复查、历史对比和影响计算。可用 `--csv <新文件路径>` 在本机保存逐篇判断。未部署迁移或读不到清单时中止。公开工作流仅打印状态和日期，不输出逐篇清单或统计数量。

此检查不会启动或保存批次，不取消审批，不积累连续预演天数，也不能用于批准下线。warming 表示缺少前两天中的至少一份同规则快照，blocked 表示核验存在异常，两种状态下候选都只能用于检查。常规日报预演会写入预演记录，启动时会使此前待执行的下线审批失效。

## 核验

运行 `python -m unittest tests.test_daily_lifecycle tests.test_article_traffic`。SQL 集成用例仅可在一次性测试库执行，运行 tests/sql/daily_lifecycle.sql 前必须准备隔离的虚拟站主和五条指定测试数据，详见测试夹具。不得在生产执行测试 SQL。发布中断时优先按 ahaIndex2 的 docs/daily-release.md 核对事务和备份，确认前不得解除发布锁。
