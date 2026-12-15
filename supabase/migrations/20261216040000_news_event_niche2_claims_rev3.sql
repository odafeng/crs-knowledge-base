-- #556: revision 3 of the NICHE-2 Newsroom event 2026-12-14-09f12943a3, claims only.
--
-- Data only, nothing else. #547 (20261216010000) fixed the five text fields in revision 2 but copied the claims of
-- revision 1 verbatim, so two rev2 claims still say 大腸癌. The scope was narrowed to ONE claim: the claim about the
-- NICHE-2 trial population (it names NICHE-2 and dMMR and no other trial) changes 大腸癌 to 結腸癌. The other claim
-- with the term compares against FOxTROT / ATOMIC; it stays word for word and is tracked in #563 for a clinical
-- decision. No evidence_quote changes.
--
-- Patterns, all on rev2 claims. A "term claim" has claim_text like '%大腸癌%'. The target is the term claim with
--   claim_text like '%大腸癌%'
--   and (length(claim_text) - length(replace(claim_text,'大腸癌',''))) / 3 = 1
--   and claim_text ~* 'niche[- ]?2([^0-9]|$)'
--   and not (claim_text ~* '(foxtrot|atomic)')
--   and claim_text ~* 'dmmr'
-- (the term exactly once; NICHE-2 / NICHE 2 / NICHE2 in any case but not NICHE-20; no FOxTROT or ATOMIC; dMMR).
--
-- It does what newsroom/publisher.py revise does: append revision 3 with rev2's five fields, correction_note and
-- model_name unchanged, copy every rev2 claim onto it (order by created_at, id; only the target's claim_text
-- changes), move current_revision_id from rev2 to rev3 by compare-and-set, set review_status 'revised', clear
-- display_title (ADR-0051: the page falls back to the headline), bump updated_at and write one 'revise' audit row.
-- evidence_status stays. Revisions 1 and 2 and their claims are never modified (ADR-0031). No app.publish_events row
-- and no source change.
--
-- No-op (a notice, no error, nothing changes): the event does not exist (a local or CI database), or its current
-- revision is already revision 3 by migration:#556 (a second run). Every other state that is not exactly the one
-- this was written for RAISEs, so the whole transaction rolls back and the deploy fails instead of the migration
-- being recorded as applied without doing anything: the current revision must be revision 2 by migration:#547, no
-- revision above 2 may exist, evidence_status must be peer_reviewed, rev2's five fields must equal the #547 text
-- exactly, rev2 must have exactly two term claims, none in evidence_quote, each with the term once and none with
-- 大腸腺癌, exactly one target, and the other term claim must mention FOxTROT or ATOMIC. The writes are checked
-- again before the block ends. The event row is locked first, so a concurrent revise finishes before or waits.
--
-- Undo: docs/runbook-547-pr2-data-fixes.md, section on #556.

do $$
declare
  v_event_id constant text := '2026-12-14-09f12943a3';
  v_evidence text;
  v_current uuid;
  v_cur app.news_revisions%rowtype;
  v_n bigint;
  v_target uuid;
  v_rev3 uuid;
  v_claim record;
  v_new uuid;
  v_old_ids uuid[] := '{}';
  v_new_ids uuid[] := '{}';
begin
  select e.evidence_status, e.current_revision_id
    into v_evidence, v_current
  from app.news_events e
  where e.id = v_event_id
  for update;
  if not found then
    raise notice '#556: event % does not exist, nothing to do', v_event_id;
    return;
  end if;

  select r.* into v_cur from app.news_revisions r where r.id = v_current and r.event_id = v_event_id;

  if v_cur.revision_number = 3 and v_cur.created_by = 'migration:#556' then
    raise notice '#556: revision 3 by migration:#556 is already current, nothing to do';
    return;
  end if;

  -- 1
  if v_cur.id is null
     or v_cur.revision_number is distinct from 2
     or v_cur.created_by is distinct from 'migration:#547' then
    raise exception '#556 precondition 1 failed: the current revision is not revision 2 by migration:#547';
  end if;

  -- 2
  if exists (
    select 1 from app.news_revisions where event_id = v_event_id and revision_number > 2
  ) then
    raise exception '#556 precondition 2 failed: a revision above 2 exists';
  end if;

  -- 3
  if v_evidence is distinct from 'peer_reviewed' then
    raise exception '#556 precondition 3 failed: evidence_status is not peer_reviewed';
  end if;

  -- 4: the exact rev2 text written by 20261216010000_news_event_niche2_colon_rev2.sql
  if v_cur.headline is distinct from 'NICHE-2 長期追蹤：術前 ipilimumab 加 nivolumab 用於局部晚期 dMMR 結腸癌，3 年無病存活率與 5 年整體存活率均為 100%' then
    raise exception '#556 precondition 4 failed: rev2 headline differs from the #547 text';
  end if;
  if v_cur.what_happened is distinct from '發表於 The Lancet 的第 2 期 NICHE-2 試驗長期結果顯示，在 111 位符合計畫書（per-protocol）族群的局部晚期錯配修復缺陷（dMMR）結腸癌病人中，術後追蹤中位數 58.7 個月時無人復發或死亡。3 年無病存活率（DFS）為 100%，超過預設的 93% 成功門檻；5 年整體存活率（OS）為探索性事後分析終點，亦為 100%。納入 4 位被排除病人的事後意向治療分析，3 年 DFS 為 99%。病理反應率 98%（109/111），其中主要病理反應 95%、病理完全反應 68%，所有病人皆達 R0 切除。治療方式為第 1 天給予一劑 ipilimumab 1 mg/kg，第 1 與第 15 天各給予一劑 nivolumab 3 mg/kg，並於 6 週內手術。第 3 或 4 級治療相關不良事件發生率為 4%。' then
    raise exception '#556 precondition 4 failed: rev2 what_happened differs from the #547 text';
  end if;
  if v_cur.why_it_matters is distinct from '此試驗收錄的病人中 64% 為臨床 T4 腫瘤，屬於局部晚期族群；短療程術前免疫治療後，在約 5 年的追蹤期間內符合計畫書族群無復發或死亡。作者群認為結果支持將術前免疫檢查點阻斷納入標準治療的一部分，並指出 NICHE-2 做法已被納入荷蘭的治療指引，且已取得數個國家級的法規核准。報導亦引述其他試驗作為對照背景：FOxTROT 試驗中 dMMR 大腸癌病人對術前化療的病理反應率為 7%、3 年復發率為 21%，但作者提醒跨試驗比較受分期與設計差異所限。' then
    raise exception '#556 precondition 4 failed: rev2 why_it_matters differs from the #547 text';
  end if;
  if v_cur.clinical_relevance is distinct from '對大腸直腸外科團隊而言，本研究的適用對象為未曾治療、無轉移、可切除、經免疫組織化學染色確認為 dMMR 的臨床第 2 或第 3 期結腸腺癌。術前療程短，手術於 6 週內進行，且所有病人均達 R0 切除。ctDNA 方面，以 tumor-informed 的 Signatera 檢測，基線可偵測到 ctDNA 的病人中有 82% 於術前清除，術後 3 週所有病人皆為 ctDNA 陰性；但術前 ctDNA 對殘存病理病灶的特異度為 93%、敏感度僅 35%，作者指出可能漏掉相當比例仍有殘存病灶的病人，因此依本報導資料，術前 ctDNA 陰性不宜單獨作為判定無殘存腫瘤的依據。' then
    raise exception '#556 precondition 4 failed: rev2 clinical_relevance differs from the #547 text';
  end if;
  if v_cur.evidence_limitations is distinct from 'NICHE-2 為單臂、第 2 期試驗，於荷蘭 6 家醫院進行，作者自承缺乏對照組為其限制。主要存活數據來自 111 位符合計畫書族群；5 年 OS 為探索性事後分析終點，意向治療分析亦為事後分析。與 FOxTROT、ATOMIC 的比較屬跨試驗比較，受分期與設計差異所限。此外，本短訊依據的是 CancerNetwork 的新聞報導，而非 The Lancet 原始論文全文；報導未列出核准國家或各國核准的具體範圍，也未提供詳細的不良事件分項。' then
    raise exception '#556 precondition 4 failed: rev2 evidence_limitations differs from the #547 text';
  end if;

  -- 5
  select count(*) into v_n
  from app.news_claims
  where revision_id = v_cur.id
    and claim_text like '%大腸癌%';
  if v_n <> 2 then
    raise exception '#556 precondition 5 failed: % rev2 claims contain the term in claim_text, expected 2', v_n;
  end if;

  -- 6
  select count(*) into v_n
  from app.news_claims
  where revision_id = v_cur.id
    and coalesce(evidence_quote,'') like '%大腸癌%';
  if v_n <> 0 then
    raise exception '#556 precondition 6 failed: % rev2 claims contain the term in evidence_quote, expected 0', v_n;
  end if;

  -- 7
  if exists (
    select 1
    from app.news_claims
    where revision_id = v_cur.id
      and claim_text like '%大腸癌%'
      and not ((length(claim_text) - length(replace(claim_text,'大腸癌',''))) / 3 = 1)
  ) then
    raise exception '#556 precondition 7 failed: a rev2 term claim contains the term more than once';
  end if;

  -- 8
  select count(*) into v_n
  from app.news_claims
  where revision_id = v_cur.id
    and claim_text like '%大腸癌%'
    and claim_text like '%大腸腺癌%';
  if v_n <> 0 then
    raise exception '#556 precondition 8 failed: % rev2 term claims also contain 大腸腺癌, expected 0', v_n;
  end if;

  -- 9: the target
  select count(*), (array_agg(id))[1] into v_n, v_target
  from app.news_claims
  where revision_id = v_cur.id
    and claim_text like '%大腸癌%'
    and (length(claim_text) - length(replace(claim_text,'大腸癌',''))) / 3 = 1
    and claim_text ~* 'niche[- ]?2([^0-9]|$)'
    and not (claim_text ~* '(foxtrot|atomic)')
    and claim_text ~* 'dmmr';
  if v_n <> 1 then
    raise exception '#556 precondition 9 failed: % rev2 claims match the target pattern, expected 1', v_n;
  end if;

  -- 10: the other term claim is the FOxTROT / ATOMIC comparison (#563); it is copied unchanged
  select count(*) into v_n
  from app.news_claims
  where revision_id = v_cur.id
    and claim_text like '%大腸癌%'
    and id <> v_target
    and claim_text ~* '(foxtrot|atomic)';
  if v_n <> 1 then
    raise exception '#556 precondition 10 failed: % other rev2 term claims mention FOxTROT or ATOMIC, expected 1', v_n;
  end if;

  insert into app.news_revisions
    (event_id, revision_number, headline, what_happened, why_it_matters, clinical_relevance, evidence_limitations,
     correction_note, model_name, created_by)
  values
    (v_event_id, 3, v_cur.headline, v_cur.what_happened, v_cur.why_it_matters, v_cur.clinical_relevance,
     v_cur.evidence_limitations, v_cur.correction_note, v_cur.model_name, 'migration:#556')
  returning id into v_rev3;

  -- The columns publisher.py revise copies, in rev2 order; only the target's claim_text changes.
  for v_claim in
    select id, claim_text, evidence_quote, source_url, verified
    from app.news_claims
    where revision_id = v_cur.id
    order by created_at, id
  loop
    insert into app.news_claims (revision_id, claim_text, evidence_quote, source_url, verified)
    values (
      v_rev3,
      case when v_claim.id = v_target then replace(v_claim.claim_text,'大腸癌','結腸癌') else v_claim.claim_text end,
      v_claim.evidence_quote,
      v_claim.source_url,
      v_claim.verified
    )
    returning id into v_new;
    v_old_ids := v_old_ids || v_claim.id;
    v_new_ids := v_new_ids || v_new;
  end loop;

  update app.news_events
  set current_revision_id = v_rev3,
      review_status = 'revised',
      display_title = null,
      updated_at = now()
  where id = v_event_id
    and current_revision_id = v_cur.id;
  get diagnostics v_n = row_count;
  if v_n <> 1 then
    raise exception '#556 compare-and-set failed: % event rows moved from rev2 to rev3, expected 1', v_n;
  end if;

  insert into app.news_review_actions (event_id, revision_id, actor_label, action, reason)
  values (v_event_id, v_rev3, 'migration:#556', 'revise', '#556：NICHE-2 試驗族群那一則 claim 改為結腸癌，其餘 claims 原樣複製');

  -- Post-checks on what was written.
  if (select count(*) from app.news_claims where revision_id = v_rev3)
     <> (select count(*) from app.news_claims where revision_id = v_cur.id) then
    raise exception '#556 post-check failed: rev3 and rev2 have different claim counts';
  end if;

  if (select count(*) from app.news_claims where revision_id = v_rev3 and claim_text like '%大腸癌%') <> 1
     or exists (
       select 1
       from unnest(v_old_ids, v_new_ids) as p(old_id, new_id)
       join app.news_claims o on o.id = p.old_id
       join app.news_claims n on n.id = p.new_id
       where n.claim_text like '%大腸癌%'
         and (not (n.claim_text ~* '(foxtrot|atomic)')
              or (n.claim_text, n.evidence_quote, n.source_url, n.verified)
                 is distinct from (o.claim_text, o.evidence_quote, o.source_url, o.verified))
     ) then
    raise exception '#556 post-check failed: rev3 does not keep exactly the one FOxTROT/ATOMIC term claim verbatim';
  end if;

  if (
    select count(*)
    from unnest(v_old_ids, v_new_ids) as p(old_id, new_id)
    join app.news_claims o on o.id = p.old_id
    join app.news_claims n on n.id = p.new_id
    where (n.claim_text, n.evidence_quote, n.source_url, n.verified)
          is distinct from (o.claim_text, o.evidence_quote, o.source_url, o.verified)
  ) <> 1
     or exists (
       select 1
       from unnest(v_old_ids, v_new_ids) as p(old_id, new_id)
       join app.news_claims o on o.id = p.old_id
       join app.news_claims n on n.id = p.new_id
       where (n.claim_text, n.evidence_quote, n.source_url, n.verified)
             is distinct from (o.claim_text, o.evidence_quote, o.source_url, o.verified)
         and (o.id <> v_target
              or n.claim_text = o.claim_text
              or n.claim_text is distinct from replace(o.claim_text,'大腸癌','結腸癌')
              or (n.evidence_quote, n.source_url, n.verified)
                 is distinct from (o.evidence_quote, o.source_url, o.verified))
     ) then
    raise exception '#556 post-check failed: not exactly one claim changed, only in claim_text, 大腸癌 to 結腸癌';
  end if;

  if exists (
    select 1
    from unnest(v_old_ids, v_new_ids) as p(old_id, new_id)
    join app.news_claims o on o.id = p.old_id
    join app.news_claims n on n.id = p.new_id
    where n.evidence_quote is distinct from o.evidence_quote
  ) then
    raise exception '#556 post-check failed: an evidence_quote changed';
  end if;
end
$$;
