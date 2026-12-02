begin;
alter table public.experiment_sessions
  add column participant_code text check (participant_code ~ '^[A-Za-z0-9_-]{1,32}$'),
  add column condition_name text check (char_length(btrim(condition_name)) between 1 and 120),
  add column adaptation_seconds integer not null default 0 check (adaptation_seconds between 0 and 3600),
  add column canceled boolean not null default false;
alter table public.measurements
  add column claimed_session_id uuid,
  add column association_reason text check (association_reason in ('missing_session', 'session_unavailable'));

create or replace function public.associate_measurement_session() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  new.session_id := null;
  new.association_reason := 'missing_session';
  if new.schema_version = 2 and new.claimed_session_id is not null then
    perform pg_advisory_xact_lock(hashtextextended('experiment:' || new.device_id, 0));
    select id into new.session_id from public.experiment_sessions
      where id = new.claimed_session_id and device_id = new.device_id and not canceled
      and participant_code is not null and condition_name is not null
      and started_at + adaptation_seconds * interval '1 second' <= new.received_at
      and ended_at is null;
    new.association_reason := case when new.session_id is null then 'session_unavailable' end;
  end if;
  return new;
end;
$$;

create or replace view public.experiment_progress with (security_invoker = true) as
select s.id, s.experiment_id, s.device_id, s.started_at, s.ended_at,
       (select count(*) from public.measurements m where m.session_id = s.id
         and m.claimed_session_id = s.id and not s.canceled) as completed,
       s.participant_code, s.condition_name, s.adaptation_seconds, s.canceled
from public.experiment_sessions s;

create view public.verified_measurements with (security_invoker = true) as
select m.*, s.participant_code, s.condition_name from public.measurements m join public.experiment_sessions s
  on s.id = m.session_id and s.id = m.claimed_session_id
where not s.canceled;
create view public.measurement_review with (security_invoker = true) as
select m.*, s.participant_code, s.condition_name from public.measurements m left join public.experiment_sessions s on s.id = m.session_id
where m.session_id is null or m.claimed_session_id is distinct from m.session_id or s.canceled;
revoke all on public.verified_measurements, public.measurement_review from public, anon, authenticated, service_role;
grant select on public.verified_measurements, public.measurement_review to service_role;
grant update (canceled) on public.experiment_sessions to service_role;
notify pgrst, 'reload schema';
commit;