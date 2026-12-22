-- 019: room for real sign-ups during campaigns; count visits to /ru/ and /en/ pages too
create or replace function public.signup_throttle() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if (select count(*) from signups where created_at > now() - interval '10 minutes') >= 30
     or (select count(*) from signups where created_at > now() - interval '1 day') >= 300 then
    raise exception 'too_many_signups' using errcode = 'P0001';
  end if;
  if exists (select 1 from signups where lower(email) = lower(new.email) and status = 'new') then
    raise exception 'duplicate_signup' using errcode = 'P0001';
  end if;
  return new;
end $$;

create or replace function public.track_view(p text, r text) returns void
language sql security definer set search_path = public as $$
  insert into page_views(day, path, ref, n)
  select current_date, left(coalesce(nullif(p, ''), '/'), 40), left(coalesce(r, ''), 60), 1
  where coalesce(p, '/') ~ '^/([a-z]{2}/)?[a-z0-9._-]*$'
  on conflict (day, path, ref) do update set n = page_views.n + 1;
$$;
revoke all on function public.track_view(text, text) from public;
grant execute on function public.track_view(text, text) to anon, authenticated;

select 'ok' as result;
