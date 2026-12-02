-- 専用テストプロジェクトで実行。末尾の ROLLBACK で検証データを永続化しない。
begin;
create temporary table restore_probe (like public.measurements including all);
alter table restore_probe enable row level security;
insert into restore_probe
select row.* from migration_verification.backup backup
cross join lateral jsonb_populate_recordset(null::public.measurements, backup.payload) row;

do $$
begin
  assert (select count(*) from restore_probe) = 1, 'backup row count';
  assert (select jsonb_agg(to_jsonb(r) - array['session_id','claimed_session_id','association_reason']
    order by event_id) from restore_probe r) = (select payload from migration_verification.backup),
    'backup restore equality';
  assert not has_table_privilege('anon','public.verified_measurements','select'), 'anon data access';
  assert not has_function_privilege('anon','public.associate_measurement_session()','execute'), 'anon function access';
end;
$$;

insert into public.experiments (id,name,target)
values ('00000000-0000-4000-8000-000000000020','TEST ONLY SQL verification',2);
insert into public.experiment_sessions (id,experiment_id,device_id,participant_code,condition_name,adaptation_seconds)
values ('00000000-0000-4000-8000-000000000021','00000000-0000-4000-8000-000000000020',
        'staging-sql','TEST1','TEST condition A',60);
set local role service_role;
insert into public.measurements (event_id,device_id,schema_version,temperature,humidity,light,comfort,thermal,brightness,claimed_session_id,received_at)
values ('00000000-0000-4000-8000-000000000022','staging-sql',2,25,50,200,3,3,3,'00000000-0000-4000-8000-000000000021',clock_timestamp()),
       ('00000000-0000-4000-8000-000000000023','staging-sql',2,25,50,200,3,3,3,'00000000-0000-4000-8000-000000000021',clock_timestamp()+interval '61 seconds'),
       ('00000000-0000-4000-8000-000000000024','staging-sql',2,25,50,200,3,3,3,null,clock_timestamp()+interval '61 seconds');
do $$
begin
  assert (select count(*) from public.verified_measurements where device_id='staging-sql') = 1, 'explicit session/adaptation';
  assert (select count(*) from public.measurement_review where device_id='staging-sql') = 2, 'review scope';
end;
$$;
reset role;
alter table public.measurements disable trigger measurement_session;
set local role service_role;
insert into public.measurements (event_id,device_id,schema_version,temperature,humidity,light,comfort,thermal,brightness,claimed_session_id,received_at)
values ('00000000-0000-4000-8000-000000000025','staging-sql',2,25,50,200,3,3,3,'00000000-0000-4000-8000-000000000021',clock_timestamp()+interval '61 seconds');
reset role;
alter table public.measurements enable trigger measurement_session;
set local role service_role;
insert into public.measurements (event_id,device_id,schema_version,temperature,humidity,light,comfort,thermal,brightness,claimed_session_id,received_at)
values ('00000000-0000-4000-8000-000000000026','staging-sql',2,25,50,200,3,3,3,'00000000-0000-4000-8000-000000000021',clock_timestamp()+interval '61 seconds');
do $$
begin
  assert (select completed from public.experiment_progress where device_id='staging-sql') = 2, 'pause/resume';
end;
$$;
update public.experiment_sessions set canceled=true, ended_at=clock_timestamp() where device_id='staging-sql';
do $$
begin
  assert (select completed from public.experiment_progress where device_id='staging-sql') = 0, 'canceled progress';
  assert (select count(*) from public.measurement_review where device_id='staging-sql') = 5, 'canceled audit retention';
end;
$$;
select 'PASS: backup restore, grants, adaptation, review, pause/resume and cancellation' as result;
rollback;