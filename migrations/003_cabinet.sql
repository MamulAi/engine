-- v2 step 2: subscriber cabinet (M3)
-- A subscriber signs in by magic link with the email of an approved sign-up.
-- Reads go through RLS by that email; every change goes through the my_* functions below,
-- so a subscriber can never touch status, plan or paid_until.

alter table signups add column if not exists auth_ready boolean not null default false;
alter table name_changes add column if not exists notified boolean not null default false;
update name_changes set notified = true where notified = false;

create table if not exists user_feedback (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  signup_id bigint not null references signups(id) on delete cascade,
  mention_id bigint references mentions(id) on delete set null,
  kind text not null default 'not_me',
  note text
);
alter table user_feedback enable row level security;
drop policy if exists admin_feedback on user_feedback;
create policy admin_feedback on user_feedback for select to authenticated using (public.is_admin());

create or replace function public.my_email() returns text language sql stable as $$
  select lower(coalesce(auth.jwt() ->> 'email', ''))
$$;

drop policy if exists own_signups on signups;
create policy own_signups on signups for select to authenticated
  using (lower(email) = public.my_email() and status = 'approved');

drop policy if exists own_mentions on mentions;
create policy own_mentions on mentions for select to authenticated
  using (signup_id in (select id from signups where lower(email) = public.my_email() and status = 'approved'));

drop policy if exists own_articles on articles;
create policy own_articles on articles for select to authenticated
  using (exists (select 1 from mentions m join signups s on s.id = m.signup_id
                 where m.article_id = articles.id and lower(s.email) = public.my_email() and s.status = 'approved'));

drop policy if exists own_changes on name_changes;
create policy own_changes on name_changes for select to authenticated
  using (signup_id in (select id from signups where lower(email) = public.my_email() and status = 'approved'));

grant select on signups, mentions, articles, name_changes to authenticated;

-- the caller's approved sign-up, or an error
create or replace function public.my_signup(sid bigint) returns signups
language plpgsql stable security definer set search_path = public as $$
declare s signups;
begin
  select * into s from signups where id = sid and lower(email) = public.my_email() and status = 'approved';
  if s.id is null then raise exception 'not_yours'; end if;
  return s;
end $$;

create or replace function public.my_set_alerts(sid bigint, on_ boolean) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.my_signup(sid);
  update signups set notify = coalesce(notify, '{}'::jsonb) || jsonb_build_object('instant', on_) where id = sid;
end $$;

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
  lim := case s.plan when 'individual' then 1 when 'team' then 3 else 10 end;
  select count(*) into pend from name_changes where signup_id = sid and status = 'pending' and action = 'add';
  if act = 'add' and jsonb_array_length(s.names) + pend >= lim then raise exception 'plan_limit'; end if;
  insert into name_changes(signup_id, action, idx, name)
  values (sid, act, case when act = 'fix' then pos end, jsonb_build_object('name', nm, 'type', typ, 'details', det));
end $$;

create or replace function public.my_remove_name(sid bigint, pos int) returns void
language plpgsql security definer set search_path = public as $$
declare s signups;
begin
  s := public.my_signup(sid);
  if jsonb_array_length(s.names) < 2 then raise exception 'last_name'; end if;
  if pos < 1 or pos > jsonb_array_length(s.names) then raise exception 'bad_index'; end if;
  update signups set names = names - (pos - 1) where id = sid;
end $$;

create or replace function public.my_not_me(mid bigint) returns void
language plpgsql security definer set search_path = public as $$
declare sid bigint;
begin
  select m.signup_id into sid from mentions m join signups s on s.id = m.signup_id
   where m.id = mid and lower(s.email) = public.my_email() and s.status = 'approved';
  if sid is null then raise exception 'not_yours'; end if;
  update mentions set relevant = false where id = mid;
  insert into user_feedback(signup_id, mention_id, kind) values (sid, mid, 'not_me');
end $$;

revoke all on function public.my_signup(bigint), public.my_set_alerts(bigint, boolean),
  public.my_request_name(bigint, text, int, text, text, text), public.my_remove_name(bigint, int),
  public.my_not_me(bigint) from public, anon;
grant execute on function public.my_set_alerts(bigint, boolean), public.my_request_name(bigint, text, int, text, text, text),
  public.my_remove_name(bigint, int), public.my_not_me(bigint) to authenticated;

select 'ok' as result;
