-- free trial: the admin grants or extends it from admin.html; approval starts a 7-day trial automatically
alter table signups add column if not exists trial_until date;
grant update (trial_until) on signups to authenticated;
update signups set trial_until = (activated_at at time zone 'Asia/Yerevan')::date + 7
 where status = 'approved' and trial_until is null and paid_until is null and activated_at is not null;
select id, trial_until from signups order by id;
