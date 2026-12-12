-- extra recipients for Team (4) and Organization (10) plans; the subscriber is recipient no. 1
-- each: {"code": "...", "name": "...", "email": "...", "tg": <telegram chat id once linked>}
alter table signups add column if not exists recipients jsonb not null default '[]'::jsonb;

create or replace function public.my_add_recipient(sid bigint, nm text, em text) returns text
language plpgsql security definer set search_path = public as $$
declare s signups; lim int; c text;
begin
  s := public.my_signup(sid);
  lim := case s.plan when 'individual' then 1 when 'team' then 4 else 10 end;
  if jsonb_array_length(s.recipients) + 1 >= lim then raise exception 'recipient_limit'; end if;
  nm := left(btrim(coalesce(nm, '')), 60); em := lower(btrim(coalesce(em, '')));
  if length(nm) < 2 then raise exception 'bad_name'; end if;
  if em <> '' and em !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' then raise exception 'bad_email'; end if;
  c := substr(md5(random()::text || clock_timestamp()::text), 1, 10);
  update signups set recipients = recipients || jsonb_build_array(jsonb_build_object('code', c, 'name', nm, 'email', nullif(em, ''))) where id = sid;
  return c;
end $$;

create or replace function public.my_remove_recipient(sid bigint, c text) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.my_signup(sid);
  update signups set recipients = coalesce((select jsonb_agg(r) from jsonb_array_elements(recipients) r where r->>'code' <> c), '[]'::jsonb)
  where id = sid;
end $$;

revoke all on function public.my_add_recipient(bigint, text, text), public.my_remove_recipient(bigint, text) from public, anon;
grant execute on function public.my_add_recipient(bigint, text, text), public.my_remove_recipient(bigint, text) to authenticated;
select 'ok' as result;
