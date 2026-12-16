-- 固定プロトコル 1 件。更新は revision による楽観ロック。
begin;
create table public.group_runs (
    protocol text primary key check(protocol = 'group-v1'),
    revision bigint not null default 0 check(revision >= 0),
    payload jsonb not null default '{}'::jsonb check(jsonb_typeof(payload)='object')
);
alter table public.group_runs enable row level security;
revoke all on public.group_runs from public, anon, authenticated, service_role;
grant select, update(revision,payload) on public.group_runs to service_role;
insert into public.group_runs(protocol) values ('group-v1');
commit;
