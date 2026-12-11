-- subscriber turns the morning email on or off from the cabinet
create or replace function public.my_set_email(sid bigint, on_ boolean) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.my_signup(sid);
  update signups set notify = coalesce(notify, '{}'::jsonb) || jsonb_build_object('email', on_) where id = sid;
end $$;
revoke all on function public.my_set_email(bigint, boolean) from public, anon;
grant execute on function public.my_set_email(bigint, boolean) to authenticated;
select 'ok' as result;
