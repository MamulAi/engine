-- 022: warning signs about how a story is written (sensational headline, claims without a source, opinion piece)
alter table public.mentions add column if not exists flags text[] not null default '{}';
select count(*) as mentions from public.mentions;
