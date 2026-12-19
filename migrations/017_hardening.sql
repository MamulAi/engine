-- 017: signup anti-spam, admins kept in a private table, cookie-free visit counter

-- 1) a launch-price place is taken when the admin approves a signup, not when the form is sent,
--    so fake signups can no longer use up the 25 places
create or replace function public.take_launch_spot() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  new.launch_price := false;
  return new;
end $$;

create or replace function public.release_launch_spot() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if new.status = 'approved' and old.status is distinct from 'approved' and not coalesce(new.launch_price, false)
     and (select count(*) from signups where launch_price) < 25 then
    new.launch_price := true;
  end if;
  if new.status = 'rejected' and old.status <> 'rejected' then
    new.launch_price := false;
  end if;
  return new;
end $$;

-- 2) at most 5 signups in 10 minutes and 30 a day from the whole site; one pending signup per email
create or replace function public.signup_throttle() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if (select count(*) from signups where created_at > now() - interval '10 minutes') >= 5
     or (select count(*) from signups where created_at > now() - interval '1 day') >= 30 then
    raise exception 'too_many_signups' using errcode = 'P0001';
  end if;
  if exists (select 1 from signups where lower(email) = lower(new.email) and status = 'new') then
    raise exception 'duplicate_signup' using errcode = 'P0001';
  end if;
  return new;
end $$;
drop trigger if exists signups_throttle on signups;
create trigger signups_throttle before insert on signups for each row execute function public.signup_throttle();

-- 3) admin emails live in a table no client can read; add them in the SQL editor, not in this file:
--    insert into public.admins(email) values ('...');
create table if not exists public.admins (email text primary key check (email = lower(email)));
alter table public.admins enable row level security;
revoke all on public.admins from anon, authenticated;

create or replace function public.is_admin() returns boolean
language sql stable security definer set search_path to '' as $function$
  select exists (select 1 from public.admins a where a.email = lower(coalesce(auth.jwt() ->> 'email', '')))
$function$;
grant execute on function public.is_admin() to authenticated;

-- 4) visit counter: page and referring site per day, no cookies, no IP, no personal data
create table if not exists public.page_views (
  day date not null default current_date,
  path text not null,
  ref text not null default '',
  n int not null default 0,
  primary key (day, path, ref)
);
alter table public.page_views enable row level security;
revoke all on public.page_views from anon, authenticated;

create or replace function public.track_view(p text, r text) returns void
language sql security definer set search_path = public as $$
  insert into page_views(day, path, ref, n)
  select current_date, left(coalesce(nullif(p, ''), '/'), 40), left(coalesce(r, ''), 60), 1
  where coalesce(p, '/') ~ '^/[a-z0-9._-]*$'
  on conflict (day, path, ref) do update set n = page_views.n + 1;
$$;
revoke all on function public.track_view(text, text) from public;
grant execute on function public.track_view(text, text) to anon, authenticated;

create or replace function public.admin_views() returns table(day date, path text, ref text, n int)
language sql stable security definer set search_path = public as $$
  select v.day, v.path, v.ref, v.n from page_views v
  where public.is_admin() and v.day > current_date - 30
  order by v.day desc, v.n desc;
$$;
revoke all on function public.admin_views() from public, anon;
grant execute on function public.admin_views() to authenticated;

select 'ok' as result;
