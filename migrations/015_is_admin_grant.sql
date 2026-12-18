-- let the admin page check, for the signed-in user only, whether they are the admin
grant execute on function public.is_admin() to authenticated;
select 'ok' as result;
