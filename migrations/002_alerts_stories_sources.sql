-- v2 step 1: AI role/confidence, instant alerts, source health for the admin page
alter table mentions add column if not exists role text check (role in ('main','secondary','list'));
alter table mentions add column if not exists confidence int;
alter table mentions add column if not exists alerted boolean not null default false;
update mentions set alerted = true where alerted = false;  -- no alerts for what already went out
alter table signups add column if not exists notify jsonb not null default '{"instant": true}'::jsonb;

create or replace function public.admin_sources()
returns table(source text, n24 bigint, last_fetched timestamptz)
language sql security definer set search_path = public as $$
  select a.source, count(*) filter (where a.fetched_at > now() - interval '24 hours'), max(a.fetched_at)
  from articles a where public.is_admin() group by a.source
$$;
revoke all on function public.admin_sources() from public, anon;
grant execute on function public.admin_sources() to authenticated;

select count(*) as mentions_total from mentions;
