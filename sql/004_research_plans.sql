begin;
create table public.research_plans (
  experiment_id uuid primary key references public.experiments(id),
  configuration jsonb not null check (jsonb_typeof(configuration) = 'object'),
  version integer not null check (version > 0),
  seed uuid,
  frozen_at timestamptz,
  check ((seed is null) = (frozen_at is null))
);
create table public.research_slots (
  id uuid primary key default gen_random_uuid(),
  experiment_id uuid not null references public.research_plans(experiment_id),
  participant_code text not null,
  ordinal integer not null check (ordinal > 0),
  temperature numeric not null,
  brightness text not null,
  repeat integer not null check (repeat > 0),
  unique (experiment_id, participant_code, ordinal),
  unique (experiment_id, participant_code, temperature, brightness, repeat)
);
alter table public.experiment_sessions add column slot_id uuid references public.research_slots(id);
create index experiment_sessions_slot_history on public.experiment_sessions(slot_id, started_at desc, id desc);
create unique index experiment_sessions_active_slot on public.experiment_sessions(slot_id)
  where slot_id is not null and ended_at is null;

create view public.research_slot_progress with (security_invoker=true) as
select slot.*, latest.id as session_id, case
  when latest.id is null then 'pending'
  when latest.ended_at is null then 'active'
  when latest.canceled or not exists(select 1 from public.verified_measurements m where m.session_id=latest.id) then 'invalid'
  else 'complete' end as status
from public.research_slots slot
left join lateral (select s.id,s.ended_at,s.canceled from public.experiment_sessions s
  where s.slot_id=slot.id order by s.started_at desc,s.id desc limit 1) latest on true;

create or replace function public.associate_measurement_session() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  new.session_id := null;
  new.association_reason := 'missing_session';
  if new.schema_version = 2 and new.claimed_session_id is not null then
    perform pg_advisory_xact_lock(hashtextextended('experiment:' || new.device_id, 0));
    select s.id into new.session_id from public.experiment_sessions s
      where s.id = new.claimed_session_id and s.device_id = new.device_id and not s.canceled
      and s.participant_code is not null and s.condition_name is not null
      and s.started_at + s.adaptation_seconds * interval '1 second' <= new.received_at
      and s.ended_at is null
      and (s.slot_id is null or not exists(select 1 from public.measurements m where m.session_id=s.id));
    new.association_reason := case when new.session_id is null then 'session_unavailable' end;
  end if;
  return new;
end;
$$;

create function public.change_research_plan(p_action text, p_data jsonb)
returns setof jsonb language plpgsql security definer set search_path = pg_catalog, public as $$
declare
  e uuid := (p_data->>'experiment_id')::uuid;
  p public.research_plans%rowtype;
  experiment public.experiments%rowtype;
  slot public.research_slot_progress%rowtype;
  next_id uuid;
  total integer;
begin
  select * into experiment from public.experiments where id=e for update;
  if not found then raise sqlstate 'PT409' using message='experiment not found'; end if;
  select * into p from public.research_plans where experiment_id=e;
  if p_action='save' then
    if p.frozen_at is not null or coalesce(p.version,0) <> (p_data->>'version')::integer then
      raise sqlstate 'PT409' using message='plan changed or frozen';
    end if;
    if exists(select 1 from public.experiment_sessions where experiment_id=e and slot_id is null) then
      raise sqlstate 'PT409' using message='use a new experiment for the formal plan';
    end if;
    insert into public.research_plans(experiment_id,configuration,version)
    values(e,p_data->'config',coalesce(p.version,0)+1)
    on conflict(experiment_id) do update set configuration=excluded.configuration, version=excluded.version;
    return query select jsonb_build_object('version',coalesce(p.version,0)+1);
  elsif p_action='freeze' then
    if p.version is null or p.frozen_at is not null or p.version <> (p_data->>'version')::integer then
      raise sqlstate 'PT409' using message='plan changed or frozen';
    end if;
    insert into public.research_slots(experiment_id,participant_code,ordinal,temperature,brightness,repeat)
    select e,x.participant_code,x.ordinal,x.temperature,x.brightness,x.repeat
    from jsonb_to_recordset(p_data->'slots') x(participant_code text,ordinal integer,temperature numeric,brightness text,repeat integer);
    get diagnostics total = row_count;
    if total not between 1 and 10000 then raise sqlstate 'PT409' using message='invalid slot count'; end if;
    update public.experiments set target=total where id=e;
    update public.research_plans set frozen_at=clock_timestamp(), seed=(p_data->>'seed')::uuid where experiment_id=e;
    return query select jsonb_build_object('total',total);
  elsif p_action='start' then
    if p.frozen_at is null then raise sqlstate 'PT409' using message='plan not frozen'; end if;
    select * into slot from public.research_slot_progress
      where id=(p_data->>'slot_id')::uuid and experiment_id=e;
    if not found then raise sqlstate 'PT409' using message='slot not found'; end if;
    select id into next_id from public.research_slot_progress
      where experiment_id=e and participant_code=slot.participant_code and status<>'complete'
      order by ordinal limit 1;
    if next_id is distinct from slot.id or slot.status not in ('pending','invalid') then
      raise sqlstate 'PT409' using message='slot no longer recommended';
    end if;
    insert into public.experiment_sessions(id,experiment_id,device_id,participant_code,condition_name,adaptation_seconds,slot_id)
    values((p_data->>'session_id')::uuid,e,p_data->>'device_id',slot.participant_code,
           format('%s ℃ / 明るさ %s / 反復 %s',slot.temperature,slot.brightness,slot.repeat),
           (p_data->>'adaptation_seconds')::integer,slot.id);
    return query select jsonb_build_object('id',p_data->>'session_id');
  else
    raise sqlstate 'PT409' using message='unknown action';
  end if;
end;
$$;

-- 通常セッション API を経由した計画実験への登録を防ぐ。
create function public.guard_research_session() returns trigger
language plpgsql security definer set search_path = pg_catalog, public as $$
begin
  perform 1 from public.experiments where id=new.experiment_id for update;
  if new.slot_id is null and exists(select 1 from public.research_plans where experiment_id=new.experiment_id) then
    raise sqlstate 'PT409' using message='use the saved research slot';
  end if;
  return new;
end;
$$;
-- 既存の端末ロック取得より前に実行し、ロック順序を合わせる。
create trigger a_research_session_guard before insert on public.experiment_sessions
for each row execute function public.guard_research_session();

alter table public.research_plans enable row level security;
alter table public.research_slots enable row level security;
revoke all on public.research_plans, public.research_slots, public.research_slot_progress from public, anon, authenticated, service_role;
grant select on public.research_plans, public.research_slots, public.research_slot_progress to service_role;
revoke all on function public.change_research_plan(text,jsonb), public.guard_research_session() from public, anon, authenticated;
grant execute on function public.change_research_plan(text,jsonb) to service_role;
notify pgrst, 'reload schema';
commit;
