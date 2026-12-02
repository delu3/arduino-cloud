begin;
create table public.experiments (
  id uuid primary key,
  name text not null check (char_length(btrim(name)) between 1 and 120),
  target integer not null check (target between 1 and 10000),
  created_at timestamptz not null default clock_timestamp()
);
create table public.experiment_sessions (
  id uuid primary key,
  experiment_id uuid not null references public.experiments(id),
  device_id text not null check (device_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  started_at timestamptz not null default clock_timestamp(),
  ended_at timestamptz check (ended_at >= started_at)
);
create unique index experiment_sessions_active on public.experiment_sessions(device_id) where ended_at is null;
create index experiment_sessions_experiment on public.experiment_sessions(experiment_id);
alter table public.measurements add column session_id uuid references public.experiment_sessions(id);
create index measurements_session on public.measurements(session_id, received_at desc) where session_id is not null;

create function public.stamp_experiment_session() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  perform pg_advisory_xact_lock(hashtextextended('experiment:' || new.device_id, 0));
  if tg_op = 'INSERT' then
    new.started_at := clock_timestamp();
  else
    new.ended_at := clock_timestamp();
  end if;
  return new;
end;
$$;
create trigger experiment_session_boundary before insert or update of ended_at on public.experiment_sessions
for each row execute function public.stamp_experiment_session();

create function public.associate_measurement_session() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  new.session_id := null;
  if new.schema_version = 2 then
    perform pg_advisory_xact_lock(hashtextextended('experiment:' || new.device_id, 0));
    select id into new.session_id from public.experiment_sessions
      where device_id = new.device_id and started_at <= new.received_at
      and (ended_at is null or ended_at > new.received_at)
      order by started_at desc limit 1;
  end if;
  return new;
end;
$$;
create trigger measurement_session before insert on public.measurements
for each row execute function public.associate_measurement_session();

create view public.experiment_progress with (security_invoker = true) as
select s.id, s.experiment_id, s.device_id, s.started_at, s.ended_at,
       (select count(*) from public.measurements m where m.session_id = s.id) as completed
from public.experiment_sessions s;
alter table public.experiments enable row level security;
alter table public.experiment_sessions enable row level security;
revoke all on public.experiments, public.experiment_sessions, public.experiment_progress from public, anon, authenticated, service_role;
grant select, insert on public.experiments, public.experiment_sessions to service_role;
grant update (ended_at) on public.experiment_sessions to service_role;
grant select on public.experiment_progress to service_role;
revoke all on function public.associate_measurement_session(), public.stamp_experiment_session() from public, anon, authenticated;
notify pgrst, 'reload schema';
commit;