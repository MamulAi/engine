-- Topic of a mention: 'decl' = about the person's asset declaration, property or income.
alter table public.mentions add column if not exists topic text;
create index if not exists mentions_topic_idx on public.mentions (topic) where topic is not null;
select count(*) filter (where topic is not null) as tagged, count(*) as total from public.mentions;
