# #547 PR2 資料修正：NICHE-2 revision 2

一個 data-only migration：

| 檔案 | 動到的東西 |
| --- | --- |
| `supabase/migrations/20261216010000_news_event_niche2_colon_rev2.sql` | Newsroom 事件 `2026-12-14-09f12943a3`（NICHE-2） |

狀態：已於 2026-12-16 部署到 prod，部署紀錄見第 8 節。

ADAGE 的 `paper_domain` 已由 12/15 的 taxonomy backfill 寫對（`colorectal-oncology`，primary），所以 ADAGE 的 migration 不在這個 PR；前台 `topic_key` 與 tags 的問題留到 #549。

在沒有這筆資料的資料庫（本機、CI）上，這個 migration 不寫入任何列，也不會 RAISE。測試在 `apps/api/tests/test_migration_547_pr2_db.py`。

依 ADR-0049，正式資料庫不直接下寫入 SQL，維護者本人也一樣。下面的「退回」要寫成新的 data migration，走 PR 部署；「快照」與「驗證」只有 `select`。`$DB` 的組法見 `docs/runbook-cutover.md` 開頭。

## 1. NICHE-2 rev1 → rev2 逐句對照

只改了指 NICHE-2 試驗族群的三處。FOxTROT 那句的「dMMR 大腸癌」、「大腸直腸外科團隊」、ATOMIC 的句子都不動。`why_it_matters` 與 `evidence_limitations` 兩欄 rev2 與 rev1 逐字相同。

| 欄位 | rev1 | rev2 |
| --- | --- | --- |
| `headline` | …用於局部晚期 dMMR **大腸癌**，3 年無病存活率… | …用於局部晚期 dMMR **結腸癌**，3 年無病存活率… |
| `what_happened` 第 1 句 | …局部晚期錯配修復缺陷（dMMR）**大腸癌**病人中，術後追蹤中位數 58.7 個月時無人復發或死亡。 | …局部晚期錯配修復缺陷（dMMR）**結腸癌**病人中，術後追蹤中位數 58.7 個月時無人復發或死亡。 |
| `clinical_relevance` 第 1 句 | …經免疫組織化學染色確認為 dMMR 的臨床第 2 或第 3 期**大腸腺癌**。 | …經免疫組織化學染色確認為 dMMR 的臨床第 2 或第 3 期**結腸腺癌**。 |

`clinical_relevance` 第 1 句，Paul 已拍板用「結腸腺癌」（這句講的是 NICHE-2 的收案條件）。

rev2 的 `correction_note`：「內容依 CancerNetwork 報導與 Lancet 摘要，未核對全文」。

## 2. 部署前快照（唯讀，staging 與正式各跑一次並留存結果）

**硬性規則：今後所有 data-only migration，部署前必須先跑 S1–S5 快照並把結果留存（快照可以留數字、布林值和列舉值（例如 `review_status`）；文字欄位（標題、claims 這類自由文字）只留 `is_null` 和 `md5`，不留原文。不是 null 的 `display_title` 原文只能寫進 [待部署] issue，不能貼在群組。留在部署紀錄，例如 PR 或 [待部署] issue 的留言）；沒有快照，不准部署。**

### S0. go/no-go 閘門（唯讀，staging 與正式各跑一次，只回數字與布林值）

S0 只回數字與布林值，不回任何內容。第 5 節的步驟裡，S0 在 S1–S5 之前跑。

```sql
select
  (select count(*) from app.news_revisions
     where event_id = '2026-12-14-09f12943a3' and revision_number = 1)            as rev1_rows,          -- prod 必須 = 1
  (select count(*) from app.news_revisions
     where event_id = '2026-12-14-09f12943a3')                                    as revisions_total,    -- 硬檢查的基準
  (select (e.current_revision_id = r.id)
     from app.news_events e
     join app.news_revisions r on r.event_id = e.id and r.revision_number = 1
     where e.id = '2026-12-14-09f12943a3')                                        as current_is_rev1,
  (select count(*) from app.news_claims c
     join app.news_revisions r on r.id = c.revision_id
     where r.event_id = '2026-12-14-09f12943a3' and r.revision_number = 1
       and (c.claim_text like '%大腸癌%' or coalesce(c.evidence_quote, '') like '%大腸癌%')) as rev1_claims_with_term, -- > 0 就另開 issue
  (select count(*) from app.news_event_sources
     where event_id = '2026-12-14-09f12943a3'
       and url = 'https://doi.org/10.1016/S0140-6736(26)01602-8')                 as lancet_rows_before, -- 退回時判斷要不要刪
  (select bool_and(published_at is null) from app.news_event_sources
     where event_id = '2026-12-14-09f12943a3' and url ilike '%cancernetwork%')    as cancernetwork_published_at_null;
```

| 欄位 | 怎麼判斷 |
| --- | --- |
| `rev1_rows` | prod 必須剛好是 1。不是 1 就不部署 NICHE-2，比對條件（五欄全文 compare-and-set）不放寬，先查原因。staging 如果沒有這個事件，0 是預期，這個 migration 是 no-op。 |
| `migration_precondition_match`（S0 補充） | prod 必須 = 1，否則不部署 NICHE-2，條件不放寬，否則 migration 會靜默 no-op 並被記為已套用。`rev1_rows = 1` 不證明五欄全文逐字相等，這一欄才是。 |
| `revisions_total` | 記下來，是第 3 節部署後硬檢查的基準。 |
| `current_is_rev1` | 應為 true。false（或事件不存在時是 NULL）代表 migration 的條件不成立、不會動任何列，先查原因。 |
| `rev1_claims_with_term` | 大於 0 就另開 issue，不改這個 PR 的 migration（claims 原樣複製）。（問題見 #556） |
| `lancet_rows_before` | 記下來；退回時用來判斷要不要刪 Lancet 那列（見 4a）。它和 S3 快照裡有沒有這個 URL 是同一件事。 |
| `cancernetwork_published_at_null` | 回答第 6 節的每日精選期刊欄排序問題；true 表示 daily 的期刊欄可能從 CancerNetwork 變成 The Lancet。 |

### S0 補充：migration 條件逐字比對

```sql
-- S0 補充欄位：與 migration 20261216010000（head a30d5cb）rev1 CTE 完全相同的條件，只把 select 換成 count、拿掉 for update
select (
  select count(*)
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
) as migration_precondition_match;  -- prod 必須 = 1
```

這個查詢和 migration 的 rev1 CTE 條件完全相同（只把 select 換成 count、拿掉 for update）。`rev1_rows = 1` 只證明有一列 revision 1，不證明五欄全文逐字相等；`migration_precondition_match` 才是。prod 必須 = 1，否則不部署 NICHE-2，條件不放寬，否則 migration 會靜默 no-op 並被記為已套用。

### S1–S5. 快照

migration 會清空 `display_title`、把 `review_status` 改成 `revised`，退回時要用這裡記下的原值。#555 部署前在 prod 沒有跑這一段，這兩個原值沒有快照；事後補上的值見第 8 節（display_title 部署前原值未留存，很可能不是 null（pipeline 發佈時會由 write_display_title() 產生）；回滾決定用 null，依 ADR-0051 會回落成 headline，這是安全的降級，不是還原原值，`review_status` 部署前 = auto，見第 8 節）。

```sql
-- S1. NICHE-2 事件本身
select id, status, evidence_status, review_status, display_title, current_revision_id,
       published_at, first_published_at, hidden_at, updated_at
from app.news_events where id = '2026-12-14-09f12943a3';

-- S2. 這個事件底下的列數
select
  (select count(*) from app.news_revisions where event_id = '2026-12-14-09f12943a3') as revisions,
  (select count(*) from app.news_claims c join app.news_revisions r on r.id = c.revision_id
    where r.event_id = '2026-12-14-09f12943a3') as claims,
  (select count(*) from app.news_event_sources where event_id = '2026-12-14-09f12943a3') as sources,
  (select count(*) from app.news_review_actions where event_id = '2026-12-14-09f12943a3') as review_actions;

-- S3. 來源（published_at 決定每日精選顯示哪個 publisher，見第 6 節）
select url, publisher, source_kind, published_at from app.news_event_sources
where event_id = '2026-12-14-09f12943a3' order by published_at desc nulls last, url;

-- S4. 全站列數，以及「其他事件、其他論文」的指紋
select
  (select count(*) from app.news_events) as events,
  (select count(*) from app.news_revisions) as revisions,
  (select count(*) from app.news_claims) as claims,
  (select count(*) from app.news_event_sources) as sources,
  (select count(*) from app.news_review_actions) as review_actions,
  (select count(*) from app.paper_domains) as paper_domains,
  (select count(*) from app.papers p
    where not exists (select 1 from app.paper_domains d where d.paper_id = p.id)) as papers_without_domain,
  (select md5(string_agg(to_jsonb(e)::text, '|' order by e.id)) from app.news_events e
    where e.id <> '2026-12-14-09f12943a3') as other_events_md5,
  (select md5(string_agg(to_jsonb(r)::text, '|' order by r.id)) from app.news_revisions r
    where r.event_id <> '2026-12-14-09f12943a3') as other_revisions_md5,
  (select md5(string_agg(to_jsonb(d)::text, '|' order by d.paper_id, d.domain_slug)) from app.paper_domains d)
    as paper_domains_md5;

-- S5. 沒有任何 domain 列的論文（預期 0 篇）
select p.id, p.slug, p.topic_key, n.id as news_id
from app.papers p left join app.news n on n.paper_id = p.id
where not exists (select 1 from app.paper_domains d where d.paper_id = p.id)
order by p.id;
```

S1 的 `evidence_status` 不是 `press_release`、S2 的 `revisions` 不是 1，或 rev1 內文和 migration 裡的不一致時，migration 什麼都不會做。這時候先查原因，不要硬改條件。

## 3. 部署後驗證（唯讀）

部署後先跑硬檢查，再跑 S1–S5 與驗證查詢。

### 部署後硬檢查（任一項是 false 就算部署失敗）

```sql
with rev2 as (
  select id from app.news_revisions
  where event_id = '2026-12-14-09f12943a3' and revision_number = 2
)
select
  (select count(*) from rev2) = 1                                                 as exactly_one_rev2,
  (select e.current_revision_id from app.news_events e
     where e.id = '2026-12-14-09f12943a3') = (select id from rev2)                as current_is_rev2,
  (select count(*) from app.news_revisions
     where event_id = '2026-12-14-09f12943a3') = <S0 的 revisions_total> + 1      as revisions_plus_one,
  (select evidence_status from app.news_events
     where id = '2026-12-14-09f12943a3') = 'peer_reviewed'                        as evidence_peer_reviewed,
  (select created_by from app.news_revisions
     where event_id = '2026-12-14-09f12943a3' and revision_number = 2) = 'migration:#547' as rev2_by_migration;
```

五個欄位必須全部是 true：rev2 剛好 1 列、`current_revision_id` 等於 rev2、revisions 剛好比 S0 的 `revisions_total` 多 1 列、證據狀態是 `peer_reviewed`、rev2 的 `created_by` 是 `migration:#547`。任一項是 false、NULL 或查不到列就算部署失敗，要回報，不繼續後面的步驟，退回走第 4a。

### S1–S5 比對

再跑一次 S1–S5，和部署前比（#555 在 prod 部署前沒有跑 S1–S5，這次只能看部署後的數字，見第 8 節）：

| 檢查 | 預期 |
| --- | --- |
| S1 | `evidence_status = 'peer_reviewed'`、`review_status = 'revised'`、`display_title` 為 null、`current_revision_id` 換成新 id、`updated_at` 變新；其他欄位不變 |
| S2 | `revisions` +1、`claims` 增加的數量等於 rev1 的 claim 數、`sources` +1、`review_actions` +1 |
| S3 | 多一列 `https://doi.org/10.1016/S0140-6736(26)01602-8`（`The Lancet`、`related`、`published_at` null），CancerNetwork 那列不變 |
| S4 | `events` 不變；`revisions`、`claims`、`sources`、`review_actions` 的增量和 S2 一樣；`paper_domains` 列數不變；`papers_without_domain` 維持 0；`other_events_md5`、`other_revisions_md5` 與部署前相同 |
| S5 | 沒有 domain 列的論文維持 0 篇，其他列不變 |

確認 `paper_domains` 列數不變、沒有 domain 列的論文維持 0 篇：

```sql
-- V1. paper_domains 列數：必須等於部署前 S4 的 paper_domains
select count(*) as paper_domains from app.paper_domains;

-- V2. 沒有任何 domain 列的論文：必須維持 0 篇
select count(*) as papers_without_domain
from app.papers p
where not exists (select 1 from app.paper_domains d where d.paper_id = p.id);

-- V3. NICHE-2 新 revision
select revision_number, headline, correction_note, model_name, created_by
from app.news_revisions where event_id = '2026-12-14-09f12943a3' order by revision_number;
```

## 4. 退回

只有一段退回（NICHE-2），寫成一個新的 migration 檔，`supabase db push` 會把一個檔放在一個交易裡執行。條件都綁在 migration 寫入的標記上，沒套用過或已經退過時什麼都不改。

### 4a. 退回 NICHE-2（`20261216010000`）

正式庫的退回只有一種做法：新增 rev3，內容抄 rev1，不刪 rev2（ADR-0031 只增不改）。以下 SQL 是「屆時新增 data migration 的內容」，不是現在要在任何資料庫直接執行的東西（ADR-0049）。

把 `<S1 的 review_status>`、`<S1 的 display_title>` 換成部署前快照的值。`review_status` 填部署前 S1 快照留下的列舉值。`display_title` 依快照留下的 `display_title is null` 處理：原本是 null 就寫 `null`（不加引號）。原本不是 null 時，快照只留下 `is_null` 和 `md5`，沒有原文；原文只能從 [待部署] issue 取得（如果當時有寫進去）。如果那裡也沒有，這份 runbook 不另外定義做法，不能猜。#555 在 prod 沒有部署前的 S1 快照：display_title 部署前原值未留存，很可能不是 null（pipeline 發佈時會由 write_display_title() 產生）；回滾決定用 null，依 ADR-0051 會回落成 headline，這是安全的降級，不是還原原值；`review_status` 部署前 = auto（見第 8 節），所以 #555 的 rev3 回滾 SQL 已填 `review_status = 'auto'`、`display_title = null`。Lancet 那列：prod 的 S0 `lancet_rows_before` 是 0，所以要寫刪除那段。

```sql
with cur as (
  select e.id as event_id, e.current_revision_id as rev2_id
  from app.news_events e
  join app.news_revisions r2 on r2.id = e.current_revision_id
  where e.id = '2026-12-14-09f12943a3'
    and e.evidence_status = 'peer_reviewed'
    and r2.event_id = e.id and r2.revision_number = 2 and r2.created_by = 'migration:#547'
    and not exists (select 1 from app.news_revisions x where x.event_id = e.id and x.revision_number > 2)
  for update of e
),
rev1 as (
  select r.* from app.news_revisions r
  where r.event_id = '2026-12-14-09f12943a3' and r.revision_number = 1
),
rev3 as (
  insert into app.news_revisions
    (event_id, revision_number, headline, what_happened, why_it_matters, clinical_relevance, evidence_limitations,
     correction_note, model_name, created_by)
  select rev1.event_id, 3, rev1.headline, rev1.what_happened, rev1.why_it_matters, rev1.clinical_relevance,
         rev1.evidence_limitations, '#547 rollback：內容還原為 revision 1', rev1.model_name, 'migration:#547-rollback'
  from cur cross join rev1
  returning id
),
claims as (
  insert into app.news_claims (revision_id, claim_text, evidence_quote, source_url, verified)
  select rev3.id, c.claim_text, c.evidence_quote, c.source_url, c.verified
  from rev3
  cross join rev1
  join app.news_claims c on c.revision_id = rev1.id
  order by c.created_at, c.id
  returning id
),
moved as (
  update app.news_events e
  set current_revision_id = rev3.id,
      evidence_status = 'press_release',
      review_status = 'auto',
      display_title = null,
      updated_at = now()
  from cur, rev3
  where e.id = cur.event_id
    and e.current_revision_id = cur.rev2_id
    and e.evidence_status = 'peer_reviewed'
  returning e.id
),
audit as (
  insert into app.news_review_actions (event_id, revision_id, actor_label, action, reason)
  select '2026-12-14-09f12943a3', rev3.id, 'migration:#547-rollback', 'revise',
         '#547 rollback：NICHE-2 內容與證據狀態還原為 revision 1（press_release）'
  from rev3
  returning id
)
select
  (select count(*) from rev3) as revisions,
  (select count(*) from claims) as claims,
  (select count(*) from moved) as events,
  (select count(*) from audit) as audit_rows;

-- 只有在部署前 S3 快照裡沒有這個 URL（S0 的 lancet_rows_before = 0）時，才把下面這段放進同一個 migration。
-- S3 快照裡本來就有這個 URL 就整段不寫。條件鎖定 event_id 加 url。
delete from app.news_event_sources
where event_id = '2026-12-14-09f12943a3'
  and url = 'https://doi.org/10.1016/S0140-6736(26)01602-8';
```

- rev3 的 `revision_number` 是 3，內容抄 rev1，claims 也從 rev1 複製。
- `current_revision_id` 用 compare-and-set 從 rev2 移到 rev3。
- `evidence_status` 用 compare-and-set 從 `peer_reviewed` 改回 `press_release`。
- 防重跑：條件要求目前的 revision 是 rev2，而且沒有 `revision_number > 2` 的列，所以跑第二次時是 0 列，不 RAISE。
- 條件不符（沒套用過、已經退過、別人又改過）時也是 0 列，不 RAISE。
- rev1、rev2 都不動。
- 有寫一列 `app.news_review_actions`（`revise`，reason 註明是 #547 rollback，actor_label 是 `migration:#547-rollback`）。
- Lancet 來源那列只在部署前 S3 快照裡沒有這個 URL（S0 的 `lancet_rows_before = 0`）時才刪，刪除條件鎖定 event_id 加 url。S3 快照裡本來就有，就不刪。

rev3 migration 部署後要確認：

- `current_revision_id` 指向 rev3。
- revisions 比退回前多 1 列。
- `evidence_status` 是 `press_release`。
- rev1 與 rev2 的欄位和退回前逐字相同。
- claims 只多出 rev3 的那幾筆。

#### 例外：直接刪 rev2（只限 staging，或正式庫還沒 revalidate 時）

只有這種情況可以刪 rev2：staging，或正式庫已套用 migration、但還沒 revalidate `guthub-content`（沒有任何讀者看過 rev2）。正式庫即使符合這個例外，仍然要寫成新的 data migration 走 PR（ADR-0049）；staging 可以直接執行。已經 revalidate 之後，一律走 rev3。#555 的正式庫已在 2026-12-16 02:17（台北）revalidate，所以這個例外對正式庫已不適用，只剩 staging 可用。

```sql
update app.news_events e
set current_revision_id = r1.id,
    evidence_status = 'press_release',
    review_status = '<S1 的 review_status>',
    display_title = '<S1 的 display_title>',
    updated_at = now()
from app.news_revisions r1, app.news_revisions r2
where e.id = '2026-12-14-09f12943a3'
  and r1.event_id = e.id and r1.revision_number = 1
  and r2.event_id = e.id and r2.revision_number = 2 and r2.created_by = 'migration:#547'
  and e.current_revision_id = r2.id;

delete from app.news_review_actions
where event_id = '2026-12-14-09f12943a3' and actor_label = 'migration:#547' and action = 'revise';

-- 只有 S3 快照裡沒有這個 URL 時才寫這段。
delete from app.news_event_sources
where event_id = '2026-12-14-09f12943a3'
  and url = 'https://doi.org/10.1016/S0140-6736(26)01602-8';

delete from app.news_revisions r
where r.event_id = '2026-12-14-09f12943a3' and r.revision_number = 2 and r.created_by = 'migration:#547'
  and not exists (select 1 from app.news_events e where e.current_revision_id = r.id);
```

刪 `news_event_sources` 那段只在 S3 快照裡沒有那個 URL 時才寫。rev2 的 claims 會隨 on delete cascade 一起刪掉；rev1 不動。

## 5. 部署步驟（Paul 安排，不在這個 PR 裡做）

1. staging 先自動部署（ADR-0024），在 staging 跑 S0（含 S0 補充）、S1–S5、第 3 節查詢；staging 沒有這筆資料時是 no-op、列數完全不變。
2. prod 跑 S0（含 S0 補充）：`rev1_rows` 與 `migration_precondition_match` 都必須 = 1，不是 1 就不部署 NICHE-2、條件不放寬；`rev1_claims_with_term` 大於 0 就另開 issue（見 #556）。
3. **S0 之後、觸發部署之前的閘門：prod 跑 S1–S5 快照並留存；沒有快照不准觸發部署**（#555 就是漏了這一步）。
4. 用 `Deploy production` 部署（ADR-0024、ADR-0049）。
5. revalidate：部署流程最後的「Revalidate the site after migrations」步驟（見 `docs/runbook-cutover.md`），沒有自動執行時手動 `POST /api/revalidate/`（`guthub-content` tag，`apps/web/src/lib/content.ts` 的 `CONTENT_TAG`）。
6. 跑部署後硬檢查（第 3 節，五個欄位）：rev2 剛好 1 列、`current_revision_id` 換成 rev2、revisions 剛好比 S0 多 1 列、證據狀態是 `peer_reviewed`、rev2 的 `created_by` 是 `migration:#547`；再跑 S1–S5 比對與驗證查詢。任一項不是 true 就算部署失敗，要回報，退回走第 4a。
7. staging 與正式各看一次頁面：
   - `/news/events/2026-12-14-09f12943a3/`：修訂版本 v2、證據狀態「同儕審查文獻」、更正說明、兩個來源。

## 6. 不會觸發的東西，以及會跟著變的東西

不會發出通知：

- 推播（`apps/api/src/guthub_api/announce.py:139-146`）只挑 `published_at >= current_date - 2` 且還沒寫進 `app.news_event_push_announcements` 的事件，而且要 `NEWSROOM_NOTIFY_ENABLED` 打開。這個 migration 不動 `published_at`，也不動 `news_event_push_announcements`。
- 每日精選、LINE 早報（`daily.py:127`、`daily.py:146`，`line.py:107`、`line.py:161`）依 `first_published_at`（沒有時用 `published_at`）挑當天或過去 24 小時的事件，這兩欄都不動。LINE 每週統計（`line.py:458-511`）只讀 `app.line_broadcasts`。
- 不寫 `app.publish_events`，也不呼叫 revalidate。`publisher.py:207-208` 的 revalidate 只在 publisher 自己的流程裡。
- `supabase/migrations/` 裡沒有任何 trigger 掛在 `news_events`、`news_revisions`、`news_claims`、`news_event_sources` 或 `news_review_actions` 上。repo 裡也沒有 `pg_notify`。
- `scripts/display_title.py` 會補 `display_title` 為 null 的已發布事件（`:621-623`），但只在有人手動執行時跑，不會自動觸發。

會跟著變的東西：

- 事件頁、RSS/Atom 的 `<updated>`、sitemap 的 `lastmod` 會反映新的 `updated_at`（`apps/web/src/lib/seo.ts:378-386`、`:538-541`）。guid 不變（`seo.ts:279`、`:349`）。
- 每日精選的期刊欄取 `sources` 排序後第一筆的 publisher（`daily.py:165`），排序是 `published_at desc nulls last, url`。Lancet 列的 `published_at` 是 null，所以只要 CancerNetwork 那列有日期就還是排第一。如果 S3 顯示 CancerNetwork 也是 null，排序改看 URL，`https://doi.org/...` 會排到前面。

## 7. 給 Quincy 判斷的點

- rev1 的 uuid 不公開，也不能查正式資料庫。比對條件因此用事件 id、`revision_number = 1`、五個欄位的完整現值逐字相等，再加上 `evidence_status = 'press_release'`。rev1 文字是 operator 從公開頁面取得的。
- Lancet 來源的 `source_kind` 用 `related`，比照 `newsroom/story.py` 為同一則事件補外部網址時的寫法；`publisher` 寫 `The Lancet`，不是 pipeline 慣用的主機名稱（會是 `doi.org`）。
- 有寫一列 `news_review_actions`（`revise`，`migration:#547`），比照 publisher.py；沒有寫 `publish_events`。
- `news_claims` 照 rev1 原樣複製。claim 內容不公開，這次沒有核對內容；prod 的 S0 `rev1_claims_with_term` 是 2，所以 rev2 複製過去的 claims 也會保留原字（部署後沒有另外查 rev2，見 #556）。

## 8. 實際部署紀錄（#555，2026-12-16，台北時間）

只記數字、布林值、列舉值和 `is_null` 這類值，不記內容文字。

### 部署

| 項目 | 結果 |
| --- | --- |
| merge commit | `b4f22db` |
| Deploy production run | `49612025109` |
| API revision | `guthub-api-00078-mng` |
| 套用 migration | 02:13 |
| revalidate | 02:17，HTTP 200 |
| staging | no-op（沒有任何 #547 寫入的列、近 2 小時也沒有變動） |

### S0（prod，部署前）

| 欄位 | 值 |
| --- | --- |
| `migration_precondition_match` | 1 |
| `rev1_rows` | 1 |
| `revisions_total` | 1 |
| `current_is_rev1` | true |
| `rev1_claims_with_term` | 2（見 #556） |
| `lancet_rows_before` | 0 |
| `cancernetwork_published_at_null` | false（CancerNetwork 那列有日期，所以每日精選的期刊欄排序不受 Lancet 那列影響，照第 6 節） |

### 部署後硬檢查（Archer 在 prod 跑）

五項全部 true：`exactly_one_rev2`、`current_is_rev2`、`revisions_plus_one`、`evidence_peer_reviewed`、`rev2_by_migration`。

### S1（prod，部署前的原值與部署後的值）

部署前的原值（#555 沒有留存部署前的 S1 快照，以下是事後補上的）：

- display_title 部署前原值未留存，很可能不是 null（pipeline 發佈時會由 write_display_title() 產生）；回滾決定用 null，依 ADR-0051 會回落成 headline，這是安全的降級，不是還原原值
- review_status 部署前 = auto（由 12/14 的 approve 動作和全站 11/11 的對應關係推得，不是快照值）

部署後的值：

| 欄位 | 值 |
| --- | --- |
| `review_status = 'revised'` | true（沒有部署前的原值） |
| `display_title is null` | true（沒有部署前的原值） |

這次沒有留到 S1 的值，但不影響回滾：revision 是 append-only，rev1 還在資料庫裡，rev3 直接從 rev1 複製。

### 驗證與 S2–S3（prod，部署後）

| 檢查 | 結果 |
| --- | --- |
| V1 | `paper_domains` 229 列，部署後沒有變動，`migration:#547` 寫入 0 列 |
| V2 | 沒有 domain 列的論文 0 篇 |
| V3 | 共 2 個 revision，`migration:#547` 寫入 1 列 |
| claims | rev2 claims 筆數與 rev1 相符（21／21），符合原樣複製的預期 |
| sources | 2（其中 Lancet 1 列，`published_at` 為 null） |
| review_actions | 2 |

### 偏差

部署前沒有跑 S1–S5 快照（漏了），所以「列數不變」是用「部署後沒有變動列」來佐證，不是和部署前快照逐項比對。後果與處置：已加上第 2 節與第 5 節的硬性規則（沒有快照不准部署）。

### 退回狀態

不需要退回。因為 prod 已在 02:17 revalidate，之後如果真的要退回，只能走 4a 的 rev3，不能用「直接刪 rev2」的例外。部署前沒有 S1 快照，但這不影響回滾的內容：revision 是 append-only，rev1 還在資料庫裡，rev3 直接從 rev1 複製。display_title 部署前原值未留存，很可能不是 null（pipeline 發佈時會由 write_display_title() 產生）；回滾決定用 null，依 ADR-0051 會回落成 headline，這是安全的降級，不是還原原值（見上面 S1）；`review_status` 部署前 = auto（由 12/14 的 approve 動作和全站 11/11 的對應關係推得，不是快照值）。

## 9. #556：NICHE-2 rev3，只改一則 claim

檔案：`supabase/migrations/20261216040000_news_event_niche2_claims_rev3.sql`，data-only，一個 `do $$ … $$` block。測試在 `apps/api/tests/test_migration_556_claims_rev3_db.py`。

rev2 有兩則 claim 的 `claim_text` 還寫「大腸癌」。範圍已縮到一則：講 NICHE-2 試驗族群的那則改成「結腸癌」。另一則是和 FOxTROT／ATOMIC 的比較，原字照抄到 rev3，留給 #563 由 Fredric 做臨床判斷。`evidence_quote` 一律不動。

做法和 publisher.py 的 revise 相同：新增 rev3（五欄、`correction_note`、`model_name` 照抄 rev2，`created_by = 'migration:#556'`），rev2 的 claims 依 `created_at, id` 全部複製，只有目標那則的 `claim_text` 做 `replace(claim_text,'大腸癌','結腸癌')`；`current_revision_id` 用 compare-and-set 從 rev2 移到 rev3，`review_status = 'revised'`、`display_title = null`、`updated_at = now()`，`evidence_status` 不變；寫一列 `revise` 稽核（`actor_label = 'migration:#556'`）。不寫 `publish_events`，不動來源。rev1、rev2 和它們的 claims 都不改（ADR-0031）。

目標 claim 的條件（rev2 claims 中必須剛好 1 則符合）：

```sql
claim_text like '%大腸癌%'
and (length(claim_text) - length(replace(claim_text,'大腸癌',''))) / 3 = 1
and claim_text ~* 'niche[- ]?2([^0-9]|$)'
and not (claim_text ~* '(foxtrot|atomic)')
and claim_text ~* 'dmmr'
```

### no-op 與 RAISE

只有兩種情況是 no-op（只發 notice，不改任何列、不報錯）：事件不存在（本機、CI），或目前的 revision 已經是 `migration:#556` 寫的 rev3（第二次執行）。

其他不符預期的狀態一律 RAISE，整個交易回滾：目前的 revision 不是 `migration:#547` 寫的 rev2；已有 `revision_number > 2`；`evidence_status` 不是 `peer_reviewed`；rev2 五欄和 #547 的文字不完全相同；rev2 的 `claim_text` 含「大腸癌」的不是剛好 2 則；有 `evidence_quote` 含「大腸癌」；含這個詞的 claim 裡有出現不只一次的，或同時含「大腸腺癌」；符合上面條件的不是剛好 1 則；另一則含這個詞的 claim 沒有提到 FOxTROT 或 ATOMIC。寫入後 block 內還會再檢查一次（claim 數相同、只差目標那則的 `claim_text`、`evidence_quote` 全部相同），不符也 RAISE。

prod 若因這個 migration RAISE 而部署失敗，必須立刻開修正 PR；禁止手動 insert 到 schema_migrations。

### 退回

和 4a 一樣只能往前加：另寫一個新的 data migration 新增 rev4，內容抄 rev2（五欄、`correction_note`，rev2 的 claims 全部原樣複製），`current_revision_id` 用 compare-and-set 從 rev3 移到 rev4，`display_title = null`，寫一列 `revise` 稽核。rev3 不刪。
