-- 021: start news collection exactly every 30 minutes from the database clock
-- (GitHub's own schedule is often late or skipped). Needs the Vault secret github_dispatch_token:
-- a fine-grained GitHub token with Actions read/write on MamulAi/engine only.
create extension if not exists pg_net;

create or replace function public.dispatch_collect() returns bigint
language plpgsql security definer set search_path = public as $$
declare tok text;
begin
  select decrypted_secret into tok from vault.decrypted_secrets where name = 'github_dispatch_token' limit 1;
  if tok is null then
    raise notice 'github_dispatch_token missing';
    return null;
  end if;
  return net.http_post(
    url := 'https://api.github.com/repos/MamulAi/engine/actions/workflows/engine.yml/dispatches',
    body := '{"ref":"main","inputs":{"mode":"collect"}}'::jsonb,
    headers := jsonb_build_object(
      'Authorization', 'Bearer ' || tok,
      'Accept', 'application/vnd.github+json',
      'X-GitHub-Api-Version', '2022-11-28',
      'User-Agent', 'mamulai-cron',
      'Content-Type', 'application/json'),
    timeout_milliseconds := 10000);
end $$;
revoke all on function public.dispatch_collect() from public, anon, authenticated;

select cron.unschedule(jobid) from cron.job where jobname = 'mamulai-collect';
select cron.schedule('mamulai-collect', '*/30 * * * *', 'select public.dispatch_collect()');

select jobname, schedule, active from cron.job order by jobname;
