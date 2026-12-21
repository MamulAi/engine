-- 018: questions asked to the site assistant (no IP, only a one-way hash used for rate limits)
create table if not exists public.chat_log (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  who text not null,
  q text not null,
  a text
);
create index if not exists chat_log_who_time on public.chat_log (who, created_at desc);
create index if not exists chat_log_time on public.chat_log (created_at desc);
alter table public.chat_log enable row level security;
revoke all on public.chat_log from anon, authenticated;

-- the admin page reads the last 30 days of questions
create or replace function public.admin_chat_log() returns table(created_at timestamptz, q text, a text)
language sql stable security definer set search_path = public as $$
  select c.created_at, c.q, c.a from chat_log c
  where public.is_admin() and c.created_at > now() - interval '30 days'
  order by c.created_at desc limit 300;
$$;
revoke all on function public.admin_chat_log() from public, anon;
grant execute on function public.admin_chat_log() to authenticated;

select 'ok' as result;
