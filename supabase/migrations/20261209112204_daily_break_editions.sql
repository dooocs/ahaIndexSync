begin;

create table public.sync_break_jokes (
  body text not null check (length(trim(body)) between 4 and 220),
  id text generated always as (md5(body)) stored primary key
);
create table public.sync_break_editions (
  edition_date date not null, revision integer not null check (revision>0),
  portrait_id text not null references public.octp_break_assets(id),
  pet_id text not null references public.octp_break_assets(id),
  joke_id text not null references public.sync_break_jokes(id),
  is_current boolean not null default true, hidden boolean not null default false,
  created_at timestamptz not null default now(), verified_at timestamptz,
  primary key(edition_date, revision)
);
create unique index sync_one_current_break on public.sync_break_editions(edition_date) where is_current;
create unique index sync_one_portrait_date on public.sync_break_editions(portrait_id) where is_current;
create unique index sync_one_pet_date on public.sync_break_editions(pet_id) where is_current;
create unique index sync_one_joke_date on public.sync_break_editions(joke_id) where is_current;

alter table public.sync_break_editions enable row level security;
alter table public.sync_break_jokes enable row level security;
revoke all on public.sync_break_editions,public.sync_break_jokes from public,anon,authenticated;
grant select on public.sync_break_editions,public.sync_break_jokes to authenticated;
grant insert(body) on public.sync_break_jokes to authenticated;
grant select,insert,update on public.sync_break_editions,public.sync_break_jokes to service_role;
create policy break_owner_read on public.sync_break_editions for select to authenticated
  using ((select auth.uid())='e3bffb6b-3a56-4c40-b47f-8bcb2de7916a'::uuid);
create policy joke_owner_read on public.sync_break_jokes for select to authenticated
  using ((select auth.uid())='e3bffb6b-3a56-4c40-b47f-8bcb2de7916a'::uuid);
create policy joke_owner_add on public.sync_break_jokes for insert to authenticated
  with check ((select auth.uid())='e3bffb6b-3a56-4c40-b47f-8bcb2de7916a'::uuid);

create view public.sync_break_available with (security_invoker=true) as
  select a.kind,a.id,a.caption as label,a.src from public.octp_break_assets a
   where withdrawn_at is null and not exists (
     select from public.sync_break_editions e where (e.is_current or e.verified_at is not null) and
        (e.portrait_id=a.id or e.pet_id=a.id))
  union all
  select 'joke',j.id,j.body,null::text from public.sync_break_jokes j where not exists (
    select from public.sync_break_editions e where (e.is_current or e.verified_at is not null) and e.joke_id=j.id);

create view public.sync_break_calendar with (security_invoker=true) as
  select e.edition_date,e.revision,e.hidden,e.verified_at,
    not e.hidden and p.withdrawn_at is null and t.withdrawn_at is null as ready,
    jsonb_build_object('edition_date',e.edition_date,'revision',e.revision,'template_key','daily_break_v1',
      'portrait',jsonb_build_object('id',p.id,'src',p.src,'caption',p.caption,'credit',p.credit,
        'license',p.license,'license_url',p.license_url,'source_url',p.source_url),
      'pet',jsonb_build_object('id',t.id,'src',t.src,'caption',t.caption,'credit',t.credit,
        'license',t.license,'license_url',t.license_url,'source_url',t.source_url),
      'joke',jsonb_build_object('id',j.id,'text',j.body)) as payload
  from public.sync_break_editions e join public.octp_break_assets p on p.id=e.portrait_id
    join public.octp_break_assets t on t.id=e.pet_id join public.sync_break_jokes j on j.id=e.joke_id
  where e.is_current;

revoke all on public.sync_break_available,public.sync_break_calendar from public,anon,authenticated;
grant select on public.sync_break_available,public.sync_break_calendar to authenticated,service_role;

-- The site has exactly one public read method. Future issues, stock, and editorial data stay private.
create function public.sync_today_break() returns jsonb language sql stable security definer set search_path='' as $$
  select payload from public.sync_break_calendar where ready and edition_date=(now() at time zone 'Asia/Shanghai')::date
$$;
revoke all on function public.sync_today_break() from public;
grant execute on function public.sync_today_break() to anon,authenticated,service_role;

create function public.sync_plan_break_week(p_start date) returns jsonb
language plpgsql security invoker set search_path='' as $$
declare
  d date; portrait text; pet text; joke text; result jsonb:='[]';
begin
  if p_start is null then raise exception 'Expected a start date'; end if;
  perform pg_advisory_xact_lock(81736,1);
  for i in 0..6 loop
    d:=p_start+i;
    if exists(select from public.sync_break_editions where edition_date=d and is_current) then
      result:=result||jsonb_build_object('date',d,'status','retained'); continue;
    end if;
    select id into portrait from public.sync_break_available where kind='portrait' order by md5(d::text||id),id limit 1;
    select id into pet from public.sync_break_available where kind='pet' order by md5(d::text||id),id limit 1;
    select id into joke from public.sync_break_available where kind='joke' order by md5(d::text||id),id limit 1;
    if portrait is null or pet is null or joke is null then
      result:=result||jsonb_build_object('date',d,'status','shortage','missing',
        array_remove(array[case when portrait is null then 'portrait' end,
        case when pet is null then 'pet' end,case when joke is null then 'joke' end],null));
    else
      insert into public.sync_break_editions(edition_date,revision,portrait_id,pet_id,joke_id)
        values(d,1,portrait,pet,joke);
      result:=result||jsonb_build_object('date',d,'status','planned');
    end if;
  end loop;
  return result;
end $$;
revoke all on function public.sync_plan_break_week(date) from public,anon,authenticated;
grant execute on function public.sync_plan_break_week(date) to service_role;

-- Admins submit one optimistic edit. Table writes and version selection happen in the same transaction.
create function public.sync_edit_break(p_date date,p_revision integer,p_slot text,p_id text default null)
returns integer language plpgsql security definer set search_path='' as $$
declare
  old public.sync_break_editions%rowtype;
begin
  if (select auth.uid()) is distinct from 'e3bffb6b-3a56-4c40-b47f-8bcb2de7916a'::uuid then
    raise exception 'Not an editor' using errcode='42501';
  end if;
  perform pg_advisory_xact_lock(81736,1);
  select * into strict old from public.sync_break_editions where edition_date=p_date and is_current for update;
  if old.revision is distinct from p_revision then raise exception '排期已更新，请刷新' using errcode='40001'; end if;
  if p_slot in ('portrait','pet','joke') then
    if not exists(select from public.sync_break_available where kind=p_slot and id=p_id) then
      raise exception '所选素材已被占用或撤回';
    end if;
    if p_slot='portrait' then old.portrait_id:=p_id;
    elsif p_slot='pet' then old.pet_id:=p_id;
    else old.joke_id:=p_id; end if;
  elsif p_slot in ('hide','show') then
    old.hidden:=p_slot='hide';
  else raise exception 'Unknown slot'; end if;
  update public.sync_break_editions set is_current=false where edition_date=p_date and revision=p_revision;
  insert into public.sync_break_editions(edition_date,revision,portrait_id,pet_id,joke_id,hidden)
    values(p_date,p_revision+1,old.portrait_id,old.pet_id,old.joke_id,old.hidden);
  return p_revision+1;
end $$;
revoke all on function public.sync_edit_break(date,integer,text,text) from public,anon;
grant execute on function public.sync_edit_break(date,integer,text,text) to authenticated;

-- Publishability changes immediately for every edition referencing a withdrawn photograph.
create function public.sync_withdraw_break_photo(p_id text) returns date[]
language plpgsql security definer set search_path='' as $$
declare affected date[];
begin
  if (select auth.uid()) is distinct from 'e3bffb6b-3a56-4c40-b47f-8bcb2de7916a'::uuid then
    raise exception 'Not an editor' using errcode='42501';
  end if;
  perform pg_advisory_xact_lock(81736,1);
  update public.octp_break_assets set withdrawn_at=coalesce(withdrawn_at,now()) where id=p_id;
  if not found then raise exception '素材不存在'; end if;
  select coalesce(array_agg(edition_date order by edition_date),'{}'::date[]) into affected
    from public.sync_break_editions where is_current and p_id in (portrait_id,pet_id);
  return affected;
end $$;
revoke all on function public.sync_withdraw_break_photo(text) from public,anon,authenticated;
grant execute on function public.sync_withdraw_break_photo(text) to authenticated;

create function public.sync_ack_break(p_date date,p_revision integer) returns boolean
language plpgsql security invoker set search_path='' as $$
begin
  update public.sync_break_editions e set verified_at=coalesce(verified_at,now())
  where e.edition_date=p_date and e.revision=p_revision and is_current and not hidden
    and p_date=(now() at time zone 'Asia/Shanghai')::date and exists
      (select from public.sync_break_calendar c where c.edition_date=p_date and c.revision=p_revision and c.ready);
  return found;
end $$;
revoke all on function public.sync_ack_break(date,integer) from public,anon,authenticated;
grant execute on function public.sync_ack_break(date,integer) to service_role;

insert into public.sync_break_jokes(body) values
('今天决定早点睡。为了表示诚意，我已经提前打了三个哈欠。'),
('我的待办清单终于变短了。我换了一支更细的笔。'),
('我问同事怎么做到收件箱清零。他说：“我点的是未读数，不是邮件数。”'),
('给绿萝装了一个喝水提醒。现在家里最自律的是我的手机。'),
('冰箱门上贴着一张纸：想好再开。我每次都想好了——先看看再说。'),
('今天跑步破了纪录：从发现公交车进站，到刷上卡，只用了八秒。'),
('给文件起名“最终版”的那一刻，我就知道它还有续集。'),
('我的运动手表建议我站起来。我站起来给它插上了充电器。'),
('我说周末要去看海，朋友问有没有计划。有，先把工作日熬成周末。'),
('咖啡师问我想加几份浓缩。我看了一眼日历：你们有按会议数卖的吗？'),
('我给闹钟起名“再睡五分钟”。现在每天早上，我都很尊重它的意见。'),
('为了减少屏幕时间，我把字体调大了。现在每页只能看半屏。'),
('今天打算断舍离。先把“明天再断舍离”这个念头留下来备用。'),
('我做了一个自动浇花器。第一条通知是：请手动加水。'),
('地铁到站前，我已把出站路线规划了三遍。走错的是上车方向。'),
('菜谱说盐少许。我很欣赏这位作者，把决定权和责任都交给了我。'),
('我的新爱好是拼图。目前最拿手的是把盒盖拼回盒子上。'),
('同事问我的桌面为什么这么干净。我说：摄像头只拍得到这一块。'),
('我准备写一本时间管理指南。目录已经有了，第一章暂定“改天动笔”。'),
('我给厨房买了个计时器。现在面还会煮软，但至少能准时知道。'),
('我买了本教人专注的书。书签很漂亮，我研究了半个小时。'),
('跑前我把路线缩短一半，理由很充分：还得留半程体力庆祝。'),
('新买的笔写起来特别顺。顺到我本来只想签个名，结果把午饭也点了。'),
('我把“整理照片”拆成小任务。今天完成了第一步：又拍了一张。'),
('朋友说好习惯要从小事做起。我把健身房的地址加入了常用地点。'),
('程序提醒我当前进度百分之九十九。我知道了，剩下的是文学创作时间。'),
('我试着给每个抽屉贴标签。一直找不到标签纸，说明这个项目确实有必要。'),
('周日晚上写好下周菜单，周一执行得很顺利：准确找到了写菜单的那张纸。'),
('我在书架上空出一格放待读的书。书店老板很快帮我解决了空间浪费的问题。'),
('我做饭一向讲究两菜一汤：一道正在做，一道想做，汤先用热水占位。'),
('旅行前我只收拾真正用得上的东西。那个“万一呢”单独装满了一包。'),
('今天的午休很有层次：先找合适的枕头，再找舒服的姿势，最后找闹钟。'),
('我的日历终于出现一小时空档。我赶紧安排了一场讨论怎么减少会议的会。'),
('我给备忘录建了个“灵感”文件夹。到目前为止，最有灵感的是文件夹名字。'),
('我决定少做选择题。奶茶店员问几分糖，我突然意识到这是门实践课。')
on conflict do nothing;
notify pgrst, 'reload schema';
commit;
