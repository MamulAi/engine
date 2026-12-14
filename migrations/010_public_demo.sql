-- Public landing-page demo: counts only, never article lists. Callable without login.

-- "Check your name": how many collected items in the last 7 days mention every word of the query.
create or replace function public.name_check(q text)
returns json language plpgsql stable security definer set search_path = public as $$
declare
  words text[];
  res json;
begin
  q := btrim(regexp_replace(coalesce(q, ''), '\s+', ' ', 'g'));
  if length(q) < 3 or length(q) > 60 then
    return json_build_object('error', 'length');
  end if;
  select array_agg(replace(replace(replace(x, '\', ''), '%', ''), '_', '')) into words
    from unnest(string_to_array(q, ' ')) x where length(x) >= 2;
  if words is null or array_length(words, 1) > 4 then
    return json_build_object('error', 'words');
  end if;
  select json_build_object(
           'articles', count(*),
           'sources', count(distinct a.source),
           'sites', count(*) filter (where a.source not like 't.me/%' and a.source not like 'youtube:%'),
           'telegram', count(*) filter (where a.source like 't.me/%'),
           'youtube', count(*) filter (where a.source like 'youtube:%'),
           'last', max(coalesce(a.published_at, a.fetched_at)))
    into res
    from articles a
   where a.fetched_at >= now() - interval '7 days'
     and (select bool_and((a.title || ' ' || coalesce(a.body, '')) ilike '%' || w || '%') from unnest(words) w);
  return res;
end $$;

-- Live counters for the landing page.
create or replace function public.public_stats()
returns json language sql stable security definer set search_path = public as $$
  select json_build_object(
    'today', (select count(*) from articles
               where fetched_at >= (date_trunc('day', now() at time zone 'Asia/Yerevan') at time zone 'Asia/Yerevan')),
    'week', (select count(*) from articles where fetched_at >= now() - interval '7 days'));
$$;

revoke all on function public.name_check(text) from public;
revoke all on function public.public_stats() from public;
grant execute on function public.name_check(text) to anon, authenticated;
grant execute on function public.public_stats() to anon, authenticated;

select public.public_stats() as stats, public.name_check('Նիկոլ Փաշինյան') as demo;
