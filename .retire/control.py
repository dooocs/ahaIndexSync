"""Single scoped maintenance. No credentials, private identifiers or traffic leave the runner."""
from pathlib import Path
import os
import sys

def bind(sql, migration, opening):
    parts = []
    for name, signature in (('daily_owner_action','uuid,text,jsonb'), ('daily_release','uuid,text')):
        i = migration.index('create function public.'+name+'(')
        raw = migration[i:migration.index('end $$;', i)+len('end $$;')]
        stmt = raw.replace('create function public.', 'create or replace function public.', 1)
        if name=='daily_owner_action':
            before = "a.first_public>(r.report->>'end')::date-28 or a.last_click >=(r.report->>'start')::date"
            after = f"""(({before}) and not coalesce((
           r.id='REVIEW_BINDING'::uuid and r.day=date '2026-12-13' and choice='standard'
           and r.report#>'{{paper_retirement,papers}}' ? a.pid
           and not (r.report->'paper_retirement' ? 'closed_at')),false))"""
            guard = """if r.id='REVIEW_BINDING'::uuid and (choice is distinct from 'standard'
    or r.report#>'{paper_retirement,selection}' is distinct from to_jsonb(picked)
    or cardinality(empty_days)<>0 or exists(select 1 from lifecycle.batches where review=r.id)
    or not exists(select from public.sync_daily_sources s join public.octp_scraper_configs c using(sub_source_type)
      where s.sub_source_type='huggingface_papers' and not s.enabled and not c.enabled))
    then raise exception 'invalid single release'; end if;
  """
            cut = 'if exists(select from unnest(picked)'
        else:
            before = "last_click>=(r.report->>'start')::date"
            after = f"""({before} and not coalesce((
          r.id='REVIEW_BINDING'::uuid and r.day=date '2026-12-13' and b.choice='standard'
          and r.report#>'{{paper_retirement,papers}}' ? pid
          and not (r.report->'paper_retirement' ? 'closed_at')),false))"""
            guard = """if r.id='REVIEW_BINDING'::uuid and (b.choice is distinct from 'standard' or cardinality(b.empty_days)<>0
    or r.report#>'{paper_retirement,selection}' is distinct from to_jsonb(b.ids)
    or exists(select from public.display_items d where d.processed_item_id::text=any(b.ids)
       and (r.report#>'{paper_retirement,papers}' ? d.processed_item_id::text)
       and (d.source_name is distinct from 'HuggingFace Papers' or lower(d.content_type) is distinct from 'hf_papers'))
    or not exists(select from public.sync_daily_sources s join public.octp_scraper_configs c using(sub_source_type)
       where s.sub_source_type='huggingface_papers' and not s.enabled and not c.enabled))
    then raise exception 'retirement scope changed'; end if;
  """
            cut = "if r.id<>b.review or r.state<>'ready'"
        if stmt.count(before)!=1 or stmt.count(cut)!=1:
            raise RuntimeError('unexpected routine')
        limited=stmt.replace(cut,guard+cut).replace(before,after)
        old,new = (stmt,limited) if opening else (limited,stmt)
        for idx,target in enumerate((old,new)):
            body=target.split('$$')[1]
            parts.append(f"""if (select prosrc from pg_catalog.pg_proc where oid='public.{name}({signature})'::regprocedure)
   is distinct from replace($source${body}$source$,'REVIEW_BINDING',r.id::text) then raise exception 'routine changed'; end if;""")
            if idx==0:
                parts.append(f"execute replace($ddl${new}$ddl$,'REVIEW_BINDING',r.id::text);")
    if sql.count('-- BIND_REVIEW')!=1:raise RuntimeError('unbound phase')
    return sql.replace('-- BIND_REVIEW','\n '.join(parts))

def main():
    import requests
    folder = Path(__file__).resolve().parent
    run=os.environ['GITHUB_RUN_ID']
    base=os.environ['BASE'].rstrip('/')
    if not run.isdigit() or base!='https://spb-bp1i9c0v2h0d8a82.supabase.opentrust.net':
        return 1
    migration=(folder.parent/'supabase/migrations/20261213060000_daily_lifecycle.sql').read_text()
    path,=folder.glob('*.sql')
    if path.name not in ('prepare.sql','close.sql'):return 1
    sql=bind(path.read_text().replace('RUN_ID',run),migration,path.name=='prepare.sql')
    resp=requests.post(base+'/pg/query',json={'query':sql},headers={'apikey':os.environ['KEY']},allow_redirects=False,timeout=80)
    print("Transaction HTTP",resp.status_code)
    if resp.status_code!=200:
        for value in ('routine changed','review preflight failed','source inventory mismatch','candidate list changed',
                      'visible articles touched','protection or scope conflict','review changed','pending release',
                      'unresolved batch','release verification failed','permission denied','syntax error','read-only transaction',
                      'ambiguous','does not exist','must be owner','timed out','not allowed','invalid input'):
            if value in resp.text.lower():print("Check",value)
        return 1
    print("Checked transaction complete")
    return 0

if __name__=='__main__':
    try:
        raise SystemExit(main())
    except Exception as err:
        print('Transaction stopped',type(err).__name__)
        sys.exit(1)
