# 日报搜索表现

`Google Search Console page performance` 每天北京时间 18:35 计划运行。它取 Google 太平洋时间的前一天，首次回填最近 28 天，此后重查窗口内所有未定稿日期。任务和日报加工独立运行。默认分支收到新的定稿日后，使用现有 GH_PAT 触发网站增量发布。

## 接入

1. 在网站使用的阿里云 Supabase 执行 `supabase/migrations/20261210063627_search_console_page_performance.sql`。
2. 在 Google Cloud 启用 Google Search Console API，在 Search Console 的 `sc-domain:amazingindex.com` 资源为服务账号邮箱授予读取效果报告的权限。
3. 在本仓库的 GitHub Actions Secrets 中设置 `GSC_SERVICE_ACCOUNT_JSON`，值为该服务账号的完整 JSON。任务使用只读 OAuth 范围，以及已有的阿里云 Supabase URL 和服务端密钥。使用网址前缀资源时可用 Actions Variable `GSC_SITE_URL` 指定其原样资源名。
4. 在 Actions 中运行一次工作流，确认最新日期状态。也可以指定以某个过去日期结束的 28 天，回补缺失的窗口。

## 查看结果

在统一后台以站主身份登录，打开「展示 → Google 搜索表现」。昨日标签按 Google 太平洋时间显示初步或定稿数据，近 28 天标签显示已定稿日期和页面结论。顶部指标汇总本期有记录的页面，列表可按结论筛选。后台使用现有站主登录和只读函数 `gsc_owner_page_report`，Google 凭据只配置在本仓库。函数依赖官网已经建立的站主记录 `public.site_owner`。

以下查询可在数据库的 SQL Editor 中运行。

```sql
select * from public.gsc_yesterday_report order by clicks desc nulls last, impressions desc;
select * from public.gsc_page_performance order by clicks desc, impressions desc;
```

`pending` 表示还没有页面明细，`partial` 表示 Google 仍在处理，`final` 表示已定稿。缺失数值保留为空。单日初判达到 3 次点击记为 good；有至少 100 次曝光、平均排名在前十且零点击记为 weak；其余 observe。为保护低样本的新内容，驱动日报交互的 28 天结论只用定稿行。good 还需要至少两个不同日期有点击；weak 至少需要七个有曝光的日期。平均排名按曝光加权。

`daily_card_overrides` 可按 `processed_item_id` 指定 `link` 或 `inline`。link 可填写已发布的站内专题路径，留空会使用文章详情。指定值优先于搜索表现。原始数据和报告仅供服务端和管理者访问。工作流只打印日期和同步状态。
