-- Supabase SQL Editor で手動実行する。既存テーブルの破壊的変更は行わない。
create table if not exists public.measurements (
  event_id uuid primary key,
  received_at timestamptz not null default now(),
  device_id text not null check (device_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  schema_version smallint not null check (schema_version in (1,2)),
  temperature double precision not null check (temperature between -40 and 80),
  humidity double precision not null check (humidity between 0 and 100),
  light integer not null check (light between 0 and 1023),
  comfort smallint not null check (comfort between 1 and 5),
  thermal smallint check (thermal between 1 and 5),
  brightness smallint check (brightness between 1 and 5),
  check ((schema_version=1 and thermal is null and brightness is null)
      or (schema_version=2 and thermal is not null and brightness is not null))
);
create index if not exists measurements_time on public.measurements(received_at desc, event_id desc);
create index if not exists measurements_device_time on public.measurements(device_id, received_at desc);
alter table public.measurements enable row level security;
revoke all on public.measurements from anon, authenticated;
grant select, insert on public.measurements to service_role;
comment on column public.measurements.light is 'GL5549 ADC raw 10-bit value, NOT calibrated lux';
comment on column public.measurements.received_at is 'Server receive time UTC; not sensor measurement time';
