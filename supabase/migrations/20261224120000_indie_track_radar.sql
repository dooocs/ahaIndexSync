-- Consolidated Supabase. Owned by ahaIndexSync (indie track radar).
-- Stores daily per-item classification judgments and daily rollups against the 42-track taxonomy.
begin;
set local lock_timeout = '5s';

create table if not exists public.indie_track_observations (
  snapshot_date date not null,
  sub_source_type text not null check (btrim(sub_source_type) <> ''),
  observation_id text not null check (btrim(observation_id) <> ''),
  source_type text not null default '',
  item_type text not null default '',
  title text not null,
  url text not null default '',
  taxonomy_version text not null check (btrim(taxonomy_version) <> ''),
  is_product_or_idea boolean not null,
  in_taxonomy boolean not null,
  primary_track text,
  secondary_tracks jsonb not null default '[]'::jsonb
    check (jsonb_typeof(secondary_tracks) = 'array' and jsonb_array_length(secondary_tracks) <= 2),
  unmatched_topic text,
  product_name text,
  confidence numeric(4, 3) not null check (confidence >= 0 and confidence <= 1),
  market_scope text not null default 'unknown'
    check (market_scope in ('cn', 'global', 'both', 'unknown')),
  evidence_quote text not null default '',
  reason text not null default '',
  method text not null default 'llm',
  model text not null default 'unknown',
  classified_at timestamptz not null default clock_timestamp(),
  primary key (snapshot_date, sub_source_type, observation_id),
  constraint indie_track_consistency check (
    (in_taxonomy = true and is_product_or_idea = true and primary_track is not null and btrim(primary_track) <> '')
    or (in_taxonomy = false and primary_track is null and jsonb_array_length(secondary_tracks) = 0)
  )
);

create index if not exists indie_track_obs_primary_idx
  on public.indie_track_observations (primary_track, snapshot_date desc)
  where primary_track is not null;

create index if not exists indie_track_obs_in_taxonomy_idx
  on public.indie_track_observations (snapshot_date desc, is_product_or_idea, in_taxonomy);

alter table public.indie_track_observations enable row level security;
revoke all on public.indie_track_observations from public, anon, authenticated;
grant select, insert, update on public.indie_track_observations to service_role;

create table if not exists public.indie_track_daily_summaries (
  snapshot_date date primary key,
  taxonomy_version text not null check (btrim(taxonomy_version) <> ''),
  observed_count integer not null default 0 check (observed_count >= 0),
  product_count integer not null default 0 check (product_count >= 0),
  in_taxonomy_count integer not null default 0 check (in_taxonomy_count >= 0),
  out_of_taxonomy_product_count integer not null default 0 check (out_of_taxonomy_product_count >= 0),
  non_product_count integer not null default 0 check (non_product_count >= 0),
  track_breakdown jsonb not null default '[]'::jsonb check (jsonb_typeof(track_breakdown) = 'array'),
  unmatched_topics jsonb not null default '[]'::jsonb check (jsonb_typeof(unmatched_topics) = 'array'),
  source_counts jsonb not null default '{}'::jsonb check (jsonb_typeof(source_counts) = 'object'),
  generated_at timestamptz not null default clock_timestamp()
);

alter table public.indie_track_daily_summaries enable row level security;
revoke all on public.indie_track_daily_summaries from public, anon, authenticated;
grant select, insert, update on public.indie_track_daily_summaries to service_role;

notify pgrst, 'reload schema';
commit;
