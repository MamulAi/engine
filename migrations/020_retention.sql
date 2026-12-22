-- 020: retention as promised in privacy.html
-- article text is cleared after 90 days (title, link and mentions stay), chat Q&A deleted after 90 days
create extension if not exists pg_cron;

create or replace function public.purge_old_data() returns text
language plpgsql security definer set search_path = public as $$
declare a int; c int;
begin
  update articles set body = '' where fetched_at < now() - interval '90 days' and coalesce(body, '') <> '';
  get diagnostics a = row_count;
  delete from chat_log where created_at < now() - interval '90 days';
  get diagnostics c = row_count;
  return format('articles cleared: %s, chat rows deleted: %s', a, c);
end $$;
revoke all on function public.purge_old_data() from public, anon, authenticated;

-- every night at 03:30 Yerevan (23:30 UTC)
select cron.unschedule(jobid) from cron.job where jobname = 'mamulai-retention';
select cron.schedule('mamulai-retention', '30 23 * * *', 'select public.purge_old_data()');

select jobname, schedule, active from cron.job where jobname = 'mamulai-retention';
