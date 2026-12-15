-- Push notifications for the installed personal page.
create table if not exists public.push_subs (
  id bigserial primary key,
  signup_id bigint not null references public.signups(id) on delete cascade,
  endpoint text not null unique,
  p256dh text not null,
  auth text not null,
  ua text,
  created_at timestamptz not null default now()
);
alter table public.push_subs enable row level security;  -- no policies: only the engine (secret key) and the functions below

create or replace function public.vapid_public() returns text
language sql stable security definer set search_path = public as $$
  select value from settings where key = 'vapid_public'
$$;

create or replace function public.my_add_push(p_endpoint text, p_p256dh text, p_auth text, p_ua text default null) returns boolean
language plpgsql security definer set search_path = public as $$
declare sid bigint;
begin
  if p_endpoint !~ '^https://' or length(p_endpoint) > 1000 or length(p_p256dh) > 200 or length(p_auth) > 100 then
    return false;
  end if;
  select id into sid from signups where lower(email) = public.my_email() and status = 'approved' order by id desc limit 1;
  if sid is null then return false; end if;
  insert into push_subs (signup_id, endpoint, p256dh, auth, ua)
  values (sid, p_endpoint, p_p256dh, p_auth, left(p_ua, 200))
  on conflict (endpoint) do update set signup_id = excluded.signup_id, p256dh = excluded.p256dh, auth = excluded.auth, ua = excluded.ua;
  return true;
end $$;

create or replace function public.my_remove_push(p_endpoint text) returns boolean
language plpgsql security definer set search_path = public as $$
begin
  delete from push_subs where endpoint = p_endpoint
     and signup_id in (select id from signups where lower(email) = public.my_email());
  return found;
end $$;

revoke all on function public.vapid_public() from public;
revoke all on function public.my_add_push(text, text, text, text) from public;
revoke all on function public.my_remove_push(text) from public;
grant execute on function public.vapid_public() to anon, authenticated;
grant execute on function public.my_add_push(text, text, text, text) to authenticated;
grant execute on function public.my_remove_push(text) to authenticated;

select count(*) as push_subs from push_subs;
