"""Back up the retired heatmap in the production database and verify before clearing."""
import json
import os
import urllib.error
import urllib.request

url = os.environ["SUPABASE_URL"]
if url != "https://spb-bp1i9c0v2h0d8a82.supabase.opentrust.net" or os.environ["AHA_DB_TARGET"] != "consolidated":
    raise SystemExit("Unexpected target")

def query(sql):
    request = urllib.request.Request(
        url + "/pg/query", data=json.dumps({"query": sql}).encode(),
        headers={"apikey": os.environ["SUPABASE_KEY"], "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=150) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        message = error.read(1500).decode(errors="replace").replace(os.environ["SUPABASE_KEY"], "***")
        raise RuntimeError(f"Database API returned HTTP {error.code}: {message}") from None

print("Source", query("select count(*) as rows, min(snapshot_date) as first_date, max(snapshot_date) as last_date from public.project_heatmap_data"), flush=True)
# CTAS preserves all column values, types, order and IDs. Keep the public table
# itself so existing constraints and grants survive the retirement.
query("""
do $backup$
begin
  perform set_config('lock_timeout', '5s', true);
  lock table public.project_heatmap_data in share mode;
  if to_regclass('archive_heatmap_20261130.project_heatmap_data') is null then
    if not exists (select 1 from public.project_heatmap_data) then
      raise exception 'Refusing to create an empty backup';
    end if;
    create schema if not exists archive_heatmap_20261130;
    revoke all on schema archive_heatmap_20261130 from public, anon, authenticated;
    create table archive_heatmap_20261130.project_heatmap_data as table public.project_heatmap_data;
    alter table archive_heatmap_20261130.project_heatmap_data add primary key (id);
    alter table archive_heatmap_20261130.project_heatmap_data enable row level security;
    revoke all on archive_heatmap_20261130.project_heatmap_data from public, anon, authenticated;
    comment on table archive_heatmap_20261130.project_heatmap_data is
      'Pre-retirement backup. To restore into the original empty table: INSERT INTO public.project_heatmap_data SELECT * FROM archive_heatmap_20261130.project_heatmap_data';
  end if;
end $backup$;
""")
print("Backup", query("""
select count(*) as rows, min(snapshot_date) as first_date, max(snapshot_date) as last_date,
       has_schema_privilege('anon', 'archive_heatmap_20261130', 'usage') as anon_usage,
       has_schema_privilege('authenticated', 'archive_heatmap_20261130', 'usage') as authenticated_usage
from archive_heatmap_20261130.project_heatmap_data
"""), flush=True)
query("""
do $retire$
begin
  perform set_config('lock_timeout', '5s', true);
  lock table public.project_heatmap_data in access exclusive mode;
  lock table archive_heatmap_20261130.project_heatmap_data in share mode;
  if has_schema_privilege('anon', 'archive_heatmap_20261130', 'usage')
     or has_schema_privilege('authenticated', 'archive_heatmap_20261130', 'usage')
     or not exists (select 1 from archive_heatmap_20261130.project_heatmap_data) then
    raise exception 'Backup visibility or contents failed verification';
  end if;
  if exists (select 1 from public.project_heatmap_data) then
    if exists (
      select 1 from public.project_heatmap_data s
      full join archive_heatmap_20261130.project_heatmap_data b using (id)
      where s.id is null or b.id is null or row(s.*) is distinct from row(b.*)
    ) then
      raise exception 'Source and backup differ; leaving source intact';
    end if;
    truncate table only public.project_heatmap_data;
  end if;
end $retire$;
""")
rows = query("""
select (select count(*) from public.project_heatmap_data) as online_rows,
       (select count(*) from archive_heatmap_20261130.project_heatmap_data) as backup_rows
""")
print("Verified", rows, flush=True)
if not isinstance(rows,list) or len(rows)!=1 or int(rows[0]["online_rows"]) != 0 or int(rows[0]["backup_rows"]) == 0:
    raise SystemExit("Post-retirement row counts failed verification")
