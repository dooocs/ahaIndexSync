-- Proposition-driven daily report storage (Topic 01: SaaS Commercialization Opportunities).
-- Keeps Octopus raw collection untouched; owned by ahaIndexSync and read by ahaIndex2 SSG builds via service_role.
begin;

-- 1. Shared standardized GitHub repository metadata snapshot cache across propositions.
create table if not exists public.repo_snapshots (
  repo_key text primary key check (repo_key = lower(repo_key) and repo_key ~ '^[^/\s]+/[^/\s]+$'),
  repo_full_name text not null check (repo_full_name ~ '^[^/\s]+/[^/\s]+$'),
  html_url text not null,
  homepage_url text not null default '',
  description text not null default '',
  topics jsonb not null default '[]'::jsonb check (jsonb_typeof(topics) = 'array'),
  license_spdx text not null default '',
  primary_language text not null default '',
  repo_size_kb integer not null default 0 check (repo_size_kb >= 0),
  stars_count integer not null default 0 check (stars_count >= 0),
  stars_delta_24h integer not null default 0,
  forks_count integer not null default 0 check (forks_count >= 0),
  open_issues_count integer not null default 0 check (open_issues_count >= 0),
  is_archived boolean not null default false,
  is_fork boolean not null default false,
  pushed_at timestamptz,
  file_tree_summary jsonb not null default '[]'::jsonb check (jsonb_typeof(file_tree_summary) = 'array'),
  code_file_count integer not null default 0 check (code_file_count >= 0),
  readme_excerpt text not null default '',
  related_repositories jsonb not null default '[]'::jsonb check (jsonb_typeof(related_repositories) = 'array'),
  source_channels jsonb not null default '[]'::jsonb check (jsonb_typeof(source_channels) = 'array'),
  last_snapshot_date date,
  fetched_at timestamptz not null default now()
);

create index if not exists idx_repo_snapshots_last_date
  on public.repo_snapshots (last_snapshot_date desc);

-- 2. Per-proposition evaluation ledger & 60-day deduplication / anomaly re-evaluation state.
create table if not exists public.topic_repo_evaluations (
  topic_id text not null check (btrim(topic_id) <> ''),
  repo_key text not null references public.repo_snapshots(repo_key) on delete cascade,
  repo_full_name text not null,
  snapshot_date date not null,
  stage_reached text not null check (stage_reached in ('FILTERED_RULE', 'FILTERED_TRIAGE', 'EVALUATED')),
  reject_reason text not null default '',
  license_tier text not null check (license_tier in ('GREEN', 'YELLOW_STRICT', 'RED_RESTRICTED')),
  primary_playbook text check (
    primary_playbook is null
    or primary_playbook in ('CHINA_ARBITRAGE', 'AI_REBUILD', 'AGENT_INFRA', 'CLASSIC_CLOUD')
  ),
  secondary_playbooks jsonb not null default '[]'::jsonb check (jsonb_typeof(secondary_playbooks) = 'array'),
  final_score numeric(5, 2) not null default 0 check (final_score >= 0 and final_score <= 100),
  grade text not null default 'C' check (grade in ('S', 'A', 'B', 'C')),
  domain_tags jsonb not null default '[]'::jsonb check (jsonb_typeof(domain_tags) = 'array'),
  evaluation_payload jsonb not null default '{}'::jsonb check (jsonb_typeof(evaluation_payload) = 'object'),
  stars_at_eval integer not null default 0 check (stars_at_eval >= 0),
  homepage_at_eval text not null default '',
  evaluated_at timestamptz not null default now(),
  primary key (topic_id, repo_key)
);

create index if not exists idx_topic_repo_evals_date
  on public.topic_repo_evaluations (topic_id, snapshot_date desc, final_score desc);

create index if not exists idx_topic_repo_evals_cluster_window
  on public.topic_repo_evaluations (topic_id, grade, snapshot_date desc);

-- 3. Daily proposition report editions rendered by ahaIndex2.
create table if not exists public.daily_topic_reports (
  report_date date not null,
  topic_id text not null check (btrim(topic_id) <> ''),
  topic_order integer not null default 1 check (topic_order >= 1),
  topic_title text not null check (btrim(topic_title) <> ''),
  topic_subtitle text not null default '',
  stats_summary jsonb not null default '{}'::jsonb check (jsonb_typeof(stats_summary) = 'object'),
  featured_blueprints jsonb not null default '[]'::jsonb check (jsonb_typeof(featured_blueprints) = 'array'),
  watchlist_items jsonb not null default '[]'::jsonb check (jsonb_typeof(watchlist_items) = 'array'),
  cluster_signals jsonb not null default '[]'::jsonb check (jsonb_typeof(cluster_signals) = 'array'),
  markdown_digest text not null default '',
  published boolean not null default true,
  updated_at timestamptz not null default now(),
  primary key (report_date, topic_id)
);

create index if not exists idx_daily_topic_reports_published_date
  on public.daily_topic_reports (report_date desc, topic_order asc)
  where published = true;

-- 4. Isolated _test tables for safe `--mode test --suffix _test` runs.
create table if not exists public.repo_snapshots_test (like public.repo_snapshots including all);
create table if not exists public.topic_repo_evaluations_test (like public.topic_repo_evaluations including all);
create table if not exists public.daily_topic_reports_test (like public.daily_topic_reports including all);

-- 5. Published view consumed by ahaIndex2 build-time queries.
create or replace view public.published_daily_topic_reports with (security_invoker = true) as
select
  report_date,
  topic_id,
  topic_order,
  topic_title,
  topic_subtitle,
  stats_summary,
  featured_blueprints,
  watchlist_items,
  cluster_signals,
  updated_at
from public.daily_topic_reports
where published = true;

-- 6. Read GitHub repository observations collected by Octopus for a business date without modifying Octopus.
create or replace function public.sync_read_daily_github_repos(p_date date)
returns table (
  observation_id text,
  sub_source_type text,
  title text,
  url text,
  content text,
  metrics jsonb,
  extra jsonb,
  readme text,
  related_repositories jsonb,
  web_search jsonb,
  source_published_date timestamptz
)
language sql
stable
security invoker
set search_path = ''
as $$
  select
    o.id::text as observation_id,
    o.sub_source_type::text as sub_source_type,
    coalesce(o.title, '')::text as title,
    coalesce(o.url, '')::text as url,
    left(coalesce(o.content, ''), 8000)::text as content,
    coalesce(o.metrics, '{}'::jsonb) as metrics,
    coalesce(o.extra, '{}'::jsonb) as extra,
    left(coalesce(o.context_content->>'readme', ''), 12000)::text as readme,
    case
      when jsonb_typeof(o.context_content->'related_repositories') = 'array'
      then o.context_content->'related_repositories'
      else '[]'::jsonb
    end as related_repositories,
    case
      when jsonb_typeof(o.context_content->'web_search') = 'object'
      then o.context_content->'web_search'
      else '{}'::jsonb
    end as web_search,
    o.source_published_date
  from public.octp_raw_item_observations o
  left join public.octp_scraper_configs c using (sub_source_type)
  where o.snapshot_date = p_date
    and (c.sub_source_type is null or c.archived_at is null)
    and (
      o.item_type = 'repo'
      or o.url ~* '^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?(?:[#?].*)?$'
    )
  order by
    case when o.item_type = 'repo' then 0 else 1 end,
    coalesce((o.metrics->>'stars')::int, 0) desc,
    o.id asc
$$;

-- 7. Security & RLS lockdown (service_role exclusive, matching daily_lifecycle & sync_daily_input).
alter table public.repo_snapshots enable row level security;
alter table public.topic_repo_evaluations enable row level security;
alter table public.daily_topic_reports enable row level security;
alter table public.repo_snapshots_test enable row level security;
alter table public.topic_repo_evaluations_test enable row level security;
alter table public.daily_topic_reports_test enable row level security;

revoke all on
  public.repo_snapshots,
  public.topic_repo_evaluations,
  public.daily_topic_reports,
  public.repo_snapshots_test,
  public.topic_repo_evaluations_test,
  public.daily_topic_reports_test,
  public.published_daily_topic_reports
from public, anon, authenticated;

grant select, insert, update, delete on
  public.repo_snapshots,
  public.topic_repo_evaluations,
  public.daily_topic_reports,
  public.repo_snapshots_test,
  public.topic_repo_evaluations_test,
  public.daily_topic_reports_test
to service_role;

grant select on public.published_daily_topic_reports to service_role;

revoke all on function public.sync_read_daily_github_repos(date) from public, anon, authenticated;
grant execute on function public.sync_read_daily_github_repos(date) to service_role;

notify pgrst, 'reload schema';
commit;
