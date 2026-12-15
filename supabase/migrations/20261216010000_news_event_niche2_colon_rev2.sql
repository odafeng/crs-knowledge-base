-- #547: revision 2 of the NICHE-2 Newsroom event 2026-12-14-09f12943a3.
--
-- Data only, nothing else. NICHE-2 enrolled dMMR colon cancer, so the three places where revision 1 calls the trial
-- population 大腸癌 / 大腸腺癌 now say 結腸癌 / 結腸腺癌 (the FOxTROT sentence and 大腸直腸外科團隊 stay), and the
-- evidence status moves from press_release to peer_reviewed because the results are published in The Lancet. The
-- Lancet DOI is added as a second source; the CancerNetwork source stays.
--
-- It does what newsroom/publisher.py revise does, as one statement: append revision 2 with the full new text and a
-- correction note, copy revision 1's claims onto it, point current_revision_id at it, set review_status 'revised',
-- clear display_title (it was checked against the old headline, ADR-0051), bump updated_at and write a 'revise' audit
-- row. Revision 1 is never modified. Unlike publisher.py it writes no app.publish_events row: nothing else reads it
-- except publisher.py's own idempotency check, and this statement is guarded by its own conditions instead.
--
-- Everything happens only when all of these hold, otherwise nothing changes: the event exists with evidence_status
-- press_release, its current revision is revision 1 with exactly the text below in all five fields, and it has no
-- other revision. The rev1 uuid is not public, so the match is on event id + revision_number 1 + the full current
-- text (exact equality). A second run finds revision 2 and does nothing. On a database without this event (a local or
-- CI database) it changes no rows and raises nothing. The event row is locked for the statement, so a concurrent
-- revise either finishes first (and this matches nothing) or waits.
--
-- Undo: docs/runbook-547-pr2-data-fixes.md, independent of 20261216010100_paper_domain_adage_adjuvant.sql.

with rev1 as (
  select r.id, r.model_name
  from app.news_events e
  join app.news_revisions r on r.id = e.current_revision_id
  where e.id = '2026-12-14-09f12943a3'
    and e.evidence_status = 'press_release'
    and r.event_id = '2026-12-14-09f12943a3'
    and r.revision_number = 1
    and r.headline = 'NICHE-2 長期追蹤：術前 ipilimumab 加 nivolumab 用於局部晚期 dMMR 大腸癌，3 年無病存活率與 5 年整體存活率均為 100%'
    and r.what_happened = '發表於 The Lancet 的第 2 期 NICHE-2 試驗長期結果顯示，在 111 位符合計畫書（per-protocol）族群的局部晚期錯配修復缺陷（dMMR）大腸癌病人中，術後追蹤中位數 58.7 個月時無人復發或死亡。3 年無病存活率（DFS）為 100%，超過預設的 93% 成功門檻；5 年整體存活率（OS）為探索性事後分析終點，亦為 100%。納入 4 位被排除病人的事後意向治療分析，3 年 DFS 為 99%。病理反應率 98%（109/111），其中主要病理反應 95%、病理完全反應 68%，所有病人皆達 R0 切除。治療方式為第 1 天給予一劑 ipilimumab 1 mg/kg，第 1 與第 15 天各給予一劑 nivolumab 3 mg/kg，並於 6 週內手術。第 3 或 4 級治療相關不良事件發生率為 4%。'
    and r.why_it_matters = '此試驗收錄的病人中 64% 為臨床 T4 腫瘤，屬於局部晚期族群；短療程術前免疫治療後，在約 5 年的追蹤期間內符合計畫書族群無復發或死亡。作者群認為結果支持將術前免疫檢查點阻斷納入標準治療的一部分，並指出 NICHE-2 做法已被納入荷蘭的治療指引，且已取得數個國家級的法規核准。報導亦引述其他試驗作為對照背景：FOxTROT 試驗中 dMMR 大腸癌病人對術前化療的病理反應率為 7%、3 年復發率為 21%，但作者提醒跨試驗比較受分期與設計差異所限。'
    and r.clinical_relevance = '對大腸直腸外科團隊而言，本研究的適用對象為未曾治療、無轉移、可切除、經免疫組織化學染色確認為 dMMR 的臨床第 2 或第 3 期大腸腺癌。術前療程短，手術於 6 週內進行，且所有病人均達 R0 切除。ctDNA 方面，以 tumor-informed 的 Signatera 檢測，基線可偵測到 ctDNA 的病人中有 82% 於術前清除，術後 3 週所有病人皆為 ctDNA 陰性；但術前 ctDNA 對殘存病理病灶的特異度為 93%、敏感度僅 35%，作者指出可能漏掉相當比例仍有殘存病灶的病人，因此依本報導資料，術前 ctDNA 陰性不宜單獨作為判定無殘存腫瘤的依據。'
    and r.evidence_limitations = 'NICHE-2 為單臂、第 2 期試驗，於荷蘭 6 家醫院進行，作者自承缺乏對照組為其限制。主要存活數據來自 111 位符合計畫書族群；5 年 OS 為探索性事後分析終點，意向治療分析亦為事後分析。與 FOxTROT、ATOMIC 的比較屬跨試驗比較，受分期與設計差異所限。此外，本短訊依據的是 CancerNetwork 的新聞報導，而非 The Lancet 原始論文全文；報導未列出核准國家或各國核准的具體範圍，也未提供詳細的不良事件分項。'
    and not exists (
      select 1 from app.news_revisions later
      where later.event_id = '2026-12-14-09f12943a3' and later.revision_number > 1
    )
  for update of e
),
rev2 as (
  insert into app.news_revisions
    (event_id, revision_number, headline, what_happened, why_it_matters, clinical_relevance, evidence_limitations,
     correction_note, model_name, created_by)
  select
    '2026-12-14-09f12943a3',
    2,
    'NICHE-2 長期追蹤：術前 ipilimumab 加 nivolumab 用於局部晚期 dMMR 結腸癌，3 年無病存活率與 5 年整體存活率均為 100%',
    '發表於 The Lancet 的第 2 期 NICHE-2 試驗長期結果顯示，在 111 位符合計畫書（per-protocol）族群的局部晚期錯配修復缺陷（dMMR）結腸癌病人中，術後追蹤中位數 58.7 個月時無人復發或死亡。3 年無病存活率（DFS）為 100%，超過預設的 93% 成功門檻；5 年整體存活率（OS）為探索性事後分析終點，亦為 100%。納入 4 位被排除病人的事後意向治療分析，3 年 DFS 為 99%。病理反應率 98%（109/111），其中主要病理反應 95%、病理完全反應 68%，所有病人皆達 R0 切除。治療方式為第 1 天給予一劑 ipilimumab 1 mg/kg，第 1 與第 15 天各給予一劑 nivolumab 3 mg/kg，並於 6 週內手術。第 3 或 4 級治療相關不良事件發生率為 4%。',
    '此試驗收錄的病人中 64% 為臨床 T4 腫瘤，屬於局部晚期族群；短療程術前免疫治療後，在約 5 年的追蹤期間內符合計畫書族群無復發或死亡。作者群認為結果支持將術前免疫檢查點阻斷納入標準治療的一部分，並指出 NICHE-2 做法已被納入荷蘭的治療指引，且已取得數個國家級的法規核准。報導亦引述其他試驗作為對照背景：FOxTROT 試驗中 dMMR 大腸癌病人對術前化療的病理反應率為 7%、3 年復發率為 21%，但作者提醒跨試驗比較受分期與設計差異所限。',
    '對大腸直腸外科團隊而言，本研究的適用對象為未曾治療、無轉移、可切除、經免疫組織化學染色確認為 dMMR 的臨床第 2 或第 3 期結腸腺癌。術前療程短，手術於 6 週內進行，且所有病人均達 R0 切除。ctDNA 方面，以 tumor-informed 的 Signatera 檢測，基線可偵測到 ctDNA 的病人中有 82% 於術前清除，術後 3 週所有病人皆為 ctDNA 陰性；但術前 ctDNA 對殘存病理病灶的特異度為 93%、敏感度僅 35%，作者指出可能漏掉相當比例仍有殘存病灶的病人，因此依本報導資料，術前 ctDNA 陰性不宜單獨作為判定無殘存腫瘤的依據。',
    'NICHE-2 為單臂、第 2 期試驗，於荷蘭 6 家醫院進行，作者自承缺乏對照組為其限制。主要存活數據來自 111 位符合計畫書族群；5 年 OS 為探索性事後分析終點，意向治療分析亦為事後分析。與 FOxTROT、ATOMIC 的比較屬跨試驗比較，受分期與設計差異所限。此外，本短訊依據的是 CancerNetwork 的新聞報導，而非 The Lancet 原始論文全文；報導未列出核准國家或各國核准的具體範圍，也未提供詳細的不良事件分項。',
    '內容依 CancerNetwork 報導與 Lancet 摘要，未核對全文',
    rev1.model_name,
    'migration:#547'
  from rev1
  returning id
),
claims as (
  -- The same copy publisher.py revise makes when no explicit claims are given.
  insert into app.news_claims (revision_id, claim_text, evidence_quote, source_url, verified)
  select rev2.id, c.claim_text, c.evidence_quote, c.source_url, c.verified
  from rev1
  cross join rev2
  join app.news_claims c on c.revision_id = rev1.id
  order by c.created_at, c.id
  returning id
),
moved as (
  update app.news_events e
  set current_revision_id = rev2.id,
      evidence_status = 'peer_reviewed',
      review_status = 'revised',
      display_title = null,
      updated_at = now()
  from rev1, rev2
  where e.id = '2026-12-14-09f12943a3'
    and e.current_revision_id = rev1.id
    and e.evidence_status = 'press_release'
  returning e.id
),
audit as (
  insert into app.news_review_actions (event_id, revision_id, actor_label, action, reason)
  select
    '2026-12-14-09f12943a3',
    rev2.id,
    'migration:#547',
    'revise',
    '#547：NICHE-2 試驗族群用詞改為 dMMR 結腸癌；證據狀態 press_release 改為 peer_reviewed；加 The Lancet DOI 來源'
  from rev2
  returning id
),
lancet as (
  insert into app.news_event_sources (event_id, url, title, publisher, source_kind, published_at)
  select
    '2026-12-14-09f12943a3',
    'https://doi.org/10.1016/S0140-6736(26)01602-8',
    'NICHE-2 試驗長期結果（The Lancet，DOI 10.1016/S0140-6736(26)01602-8）',
    'The Lancet',
    'related',
    null
  from rev2
  on conflict (event_id, url) do nothing
  returning id
)
select
  (select count(*) from rev2) as revisions,
  (select count(*) from claims) as claims,
  (select count(*) from moved) as events,
  (select count(*) from audit) as audit_rows,
  (select count(*) from lancet) as sources;
