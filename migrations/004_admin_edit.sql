-- admin edits a subscriber's contacts and plan from admin.html (the update policy already limits this to is_admin())
grant update (email, phone, plan, period, auth_ready) on signups to authenticated;
select 'ok' as result;
