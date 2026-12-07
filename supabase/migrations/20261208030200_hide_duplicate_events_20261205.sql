-- ADR-0048: hide the two duplicate Newsroom events published on 2026-12-05.
--
-- Data only, nothing else. It sets hidden_at on exactly these two ids so they leave every public read path; the
-- rows, revisions, sources and audit trail stay. Undo with `update ... set hidden_at = null` on the same ids.
-- Already hidden rows are left as they are, so running it twice changes nothing. On a database without these
-- ids (a local or CI database) it updates no rows.

update app.news_events
set hidden_at = now(), updated_at = now()
where id in ('2026-12-05-e84096b661', '2026-12-05-5b083cef3a')
  and hidden_at is null;
