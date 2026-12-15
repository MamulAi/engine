-- new plan sizes: Individual 1, Team 5, Organization 15 (names and recipients)
create or replace function public.my_request_name(sid bigint, act text, pos int, nm text, typ text, det text) returns void
language plpgsql security definer set search_path = public as $$
declare s signups; lim int; pend int;
begin
  s := public.my_signup(sid);
  nm := btrim(coalesce(nm, '')); det := left(btrim(coalesce(det, '')), 160);
  if length(nm) < 3 or length(nm) > 120 then raise exception 'bad_name'; end if;
  if typ not in ('person', 'org') then raise exception 'bad_type'; end if;
  if act not in ('add', 'fix') then raise exception 'bad_action'; end if;
  if act = 'fix' and (pos is null or pos < 1 or pos > jsonb_array_length(s.names)) then raise exception 'bad_index'; end if;
  lim := case s.plan when 'individual' then 1 when 'team' then 5 else 15 end;
  select count(*) into pend from name_changes where signup_id = sid and status = 'pending' and action = 'add';
  if act = 'add' and jsonb_array_length(s.names) + pend >= lim then raise exception 'plan_limit'; end if;
  insert into name_changes(signup_id, action, idx, name)
  values (sid, act, case when act = 'fix' then pos end, jsonb_build_object('name', nm, 'type', typ, 'details', det));
end $$;

create or replace function public.my_add_recipient(sid bigint, nm text, em text) returns text
language plpgsql security definer set search_path = public as $$
declare s signups; lim int; c text;
begin
  s := public.my_signup(sid);
  lim := case s.plan when 'individual' then 1 when 'team' then 5 else 15 end;
  if jsonb_array_length(s.recipients) + 1 >= lim then raise exception 'recipient_limit'; end if;
  nm := left(btrim(coalesce(nm, '')), 60); em := lower(btrim(coalesce(em, '')));
  if length(nm) < 2 then raise exception 'bad_name'; end if;
  if em <> '' and em !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' then raise exception 'bad_email'; end if;
  c := substr(md5(random()::text || clock_timestamp()::text), 1, 10);
  update signups set recipients = recipients || jsonb_build_array(jsonb_build_object('code', c, 'name', nm, 'email', nullif(em, ''))) where id = sid;
  return c;
end $$;
select 'ok' as result;
