-- #550: app.news.search_text joins headline segments the way the page shows them.
--
-- app.news_search_text() (20261124010000_search_trgm.sql) joined the segments with nothing between them, so "oxaliplatin"
-- + "grade 3-5" was stored as "oxaliplatingrade 3-5" and a search for the title as displayed found nothing. The rule is
-- now the one of contracts/plain-headline-cases.json (#547): null and empty segments are dropped, and one space goes
-- between two segments only when the character before and the character after it are both an ASCII letter or digit.
-- dek and body are joined as before. A headline that reads the same under both rules keeps its search_text.
--
-- create or replace keeps the function's owner and grants, the trigger news_search_text_sync and the GIN index. To undo,
-- restore the old function body and run the same update again, in a new migration.

create or replace function app.news_search_text(
  p_headline jsonb,
  p_dek text,
  p_body jsonb
) returns text
language sql stable set search_path = '' as $$
  select lower(concat_ws(
    ' ',
    (select string_agg(
       case when right(kept.prev, 1) ~ '^[A-Za-z0-9]$' and left(kept.part, 1) ~ '^[A-Za-z0-9]$'
         then ' ' || kept.part else kept.part end,
       '' order by kept.ord)
     from (
       select h.part, h.ord, lag(h.part) over (order by h.ord) as prev
       from jsonb_array_elements_text(p_headline) with ordinality h(part, ord)
       where h.part is not null and h.part <> ''
     ) kept),
    p_dek,
    (select string_agg(s->>'text', ' ') from jsonb_array_elements(p_body) s)
  ));
$$;

-- Only the rows whose text changes are written. The trigger fires on headline, dek and body, not on this column.
update app.news n
set search_text = app.news_search_text(n.headline, n.dek, n.body)
where n.search_text is distinct from app.news_search_text(n.headline, n.dek, n.body);
