-- name_check: words must stand next to each other (any Armenian ending, either order for two words),
-- so "Էդգար Ղազարյան" no longer counts an Edgar and a different Ghazaryan in the same article.
create or replace function public.name_check(q text)
returns json language plpgsql stable security definer set search_path = public as $$
declare
  words text[];
  rx text;
  res json;
begin
  q := btrim(regexp_replace(coalesce(q, ''), '\s+', ' ', 'g'));
  if length(q) < 3 or length(q) > 60 then
    return json_build_object('error', 'length');
  end if;
  -- letters, digits and hyphens only: nothing in the pattern can be a regex operator
  select array_agg(w) into words from (
    select regexp_replace(x, '[^[:alnum:]Ա-և-]', '', 'g') w from unnest(string_to_array(q, ' ')) x) t
   where length(w) >= 2;
  if words is null or array_length(words, 1) > 4 then
    return json_build_object('error', 'words');
  end if;
  rx := array_to_string(words, '\S*\s+');
  if array_length(words, 1) = 2 then
    rx := '(' || rx || '|' || words[2] || '\S*\s+' || words[1] || ')';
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
     and (a.title || ' ' || coalesce(a.body, '')) ~* rx;
  return res;
end $$;

select public.name_check('Էդգար Ղազարյան') as edgar, public.name_check('Նիկոլ Փաշինյան') as nikol, public.name_check('Ամերիաբանկ') as bank;
