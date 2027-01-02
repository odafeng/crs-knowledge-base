-- #630: drop 「首次」 from the takeaway of paper cmda-2026-mixed-constipation-consensus.
--
-- Data only, nothing else. The paper's summary.takeaway (the one-line finding on /papers, the paper page, the home
-- page and the daily briefing) says the consensus is China's first for mixed constipation. The abstract does not
-- support "first", so the line keeps everything else and loses that claim. bottom_line has no 首次 and is unchanged.
--
-- The change happens only when the paper exists and its takeaway is exactly the old text below; jsonb_set replaces
-- that one key and leaves the rest of summary as it is. A second run finds the new text and does nothing. On a
-- database without this paper (a local or CI database) it changes no rows and raises nothing. search_text does not
-- include summary, so the papers_search_text_sync trigger has nothing to refresh.
--
-- After it runs, revalidate the site (tag guthub-content) so the cached pages pick up the new line.
--
-- Undo (same guard, reversed):
--   update app.papers
--   set summary = jsonb_set(summary, '{takeaway}', to_jsonb('中國首次針對混合型便秘，以 GRADE 訂出診斷與手術治療共識（2026 年版）'::text))
--   where slug = 'cmda-2026-mixed-constipation-consensus'
--     and summary->>'takeaway' = '中國以 GRADE 訂出混合型便秘的診斷與手術治療共識（2026 年版）';

update app.papers
set summary = jsonb_set(summary, '{takeaway}', to_jsonb('中國以 GRADE 訂出混合型便秘的診斷與手術治療共識（2026 年版）'::text))
where slug = 'cmda-2026-mixed-constipation-consensus'
  and summary->>'takeaway' = '中國首次針對混合型便秘，以 GRADE 訂出診斷與手術治療共識（2026 年版）';
