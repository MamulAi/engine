-- info@mamulai.am becomes a second admin (same rights as santayour818@gmail.com)
create or replace function public.is_admin() returns boolean
language sql stable security definer set search_path to '' as $function$
  select coalesce(lower(auth.jwt() ->> 'email') in ('santayour818@gmail.com', 'info@mamulai.am'), false)
$function$;
grant execute on function public.is_admin() to authenticated;
select 'ok' as result,
  (select count(*) from pg_policies where qual ilike '%santayour%' or with_check ilike '%santayour%') as policies_with_hardcoded_email;
