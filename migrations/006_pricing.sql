-- new plans: Team up to 4 names; launch price for the first 25 subscribers, kept while they stay subscribed
alter table signups add column if not exists launch_price boolean not null default false;

create or replace function public.launch_spots_left() returns int
language sql stable security definer set search_path = public as $$
  select greatest(0, 25 - count(*))::int from signups where launch_price
$$;
revoke all on function public.launch_spots_left() from public;
grant execute on function public.launch_spots_left() to anon, authenticated;

-- every new sign-up takes a launch place while places remain (rejected ones give it back)
create or replace function public.take_launch_spot() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if (select count(*) from signups where launch_price) < 25 then new.launch_price := true; end if;
  return new;
end $$;
drop trigger if exists signups_launch on signups;
create trigger signups_launch before insert on signups for each row execute function public.take_launch_spot();

create or replace function public.release_launch_spot() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if new.status = 'rejected' and old.status <> 'rejected' then new.launch_price := false; end if;
  return new;
end $$;
drop trigger if exists signups_launch_release on signups;
create trigger signups_launch_release before update of status on signups for each row execute function public.release_launch_spot();

update signups set launch_price = true where status <> 'rejected';

-- the cabinet's name limit follows the new Team size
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
  lim := case s.plan when 'individual' then 1 when 'team' then 4 else 10 end;
  select count(*) into pend from name_changes where signup_id = sid and status = 'pending' and action = 'add';
  if act = 'add' and jsonb_array_length(s.names) + pend >= lim then raise exception 'plan_limit'; end if;
  insert into name_changes(signup_id, action, idx, name)
  values (sid, act, case when act = 'fix' then pos end, jsonb_build_object('name', nm, 'type', typ, 'details', det));
end $$;

select public.launch_spots_left() as spots_left;
