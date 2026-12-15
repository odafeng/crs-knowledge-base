# #547 PR2 資料修正：NICHE-2 revision 2 與 ADAGE 專科分類

兩個 data-only migration，彼此獨立，退回也各自獨立：

| 檔案 | 動到的東西 |
| --- | --- |
| `supabase/migrations/20261216010000_news_event_niche2_colon_rev2.sql` | Newsroom 事件 `2026-12-14-09f12943a3`（NICHE-2） |
| `supabase/migrations/20261216010100_paper_domain_adage_adjuvant.sql` | 新聞 `aparicio-digliverdis-2026-adagetolerance` 背後那篇論文的 `app.paper_domains`（ADAGE，分類依 #548） |

在沒有這兩筆資料的資料庫（本機、CI）上，兩個檔都不寫入任何列，也不會 RAISE。測試在 `apps/api/tests/test_migration_547_pr2_db.py`。

依 ADR-0049，正式資料庫不直接下寫入 SQL，維護者本人也一樣。下面的「退回」要寫成新的 data migration，走 PR 部署；「快照」與「驗證」只有 `select`。`$DB` 的組法見 `docs/runbook-cutover.md` 開頭。

## 1. NICHE-2 rev1 → rev2 逐句對照

只改了指 NICHE-2 試驗族群的三處。FOxTROT 那句的「dMMR 大腸癌」、「大腸直腸外科團隊」、ATOMIC 的句子都不動。`why_it_matters` 與 `evidence_limitations` 兩欄 rev2 與 rev1 逐字相同。

| 欄位 | rev1 | rev2 |
| --- | --- | --- |
| `headline` | …用於局部晚期 dMMR **大腸癌**，3 年無病存活率… | …用於局部晚期 dMMR **結腸癌**，3 年無病存活率… |
| `what_happened` 第 1 句 | …局部晚期錯配修復缺陷（dMMR）**大腸癌**病人中，術後追蹤中位數 58.7 個月時無人復發或死亡。 | …局部晚期錯配修復缺陷（dMMR）**結腸癌**病人中，術後追蹤中位數 58.7 個月時無人復發或死亡。 |
| `clinical_relevance` 第 1 句 | …經免疫組織化學染色確認為 dMMR 的臨床第 2 或第 3 期**大腸腺癌**。 | …經免疫組織化學染色確認為 dMMR 的臨床第 2 或第 3 期**結腸腺癌**。 |

`clinical_relevance` 這句講的是 NICHE-2 的收案條件，「結腸腺癌」還要 Paul 確認用詞。

rev2 的 `correction_note`：「內容依 CancerNetwork 報導與 Lancet 摘要，未核對全文」。

## 2. 部署前快照（唯讀，staging 與正式各跑一次並留存結果）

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
| `rev1_rows` | prod 必須剛好是 1。不是 1 就不部署 NICHE-2，比對條件（五欄全文 compare-and-set）不放寬，先查原因。staging 如果沒有這個事件，0 是預期，兩個 migration 都是 no-op。 |
| `revisions_total` | 記下來，是第 3 節部署後硬檢查的基準。 |
| `current_is_rev1` | 應為 true。false（或事件不存在時是 NULL）代表 migration 的條件不成立、不會動任何列，先查原因。 |
| `rev1_claims_with_term` | 大於 0 就另開 issue，不改這個 PR 的 migration（claims 原樣複製）。 |
| `lancet_rows_before` | 記下來；退回時用來判斷要不要刪 Lancet 那列（見 4a）。它和 S3 快照裡有沒有這個 URL 是同一件事。 |
| `cancernetwork_published_at_null` | 回答第 6 節的每日精選期刊欄排序問題；true 表示 daily 的期刊欄可能從 CancerNetwork 變成 The Lancet。 |

### S1–S5. 快照

migration 會清空 `display_title`、把 `review_status` 改成 `revised`，退回時要用這裡記下的原值。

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

-- S5. 沒有任何 domain 列的論文（預期只有 ADAGE 那一篇）
select p.id, p.slug, p.topic_key, n.id as news_id
from app.papers p left join app.news n on n.paper_id = p.id
where not exists (select 1 from app.paper_domains d where d.paper_id = p.id)
order by p.id;
```

S1 的 `evidence_status` 不是 `press_release`、S2 的 `revisions` 不是 1，或 rev1 內文和 migration 裡的不一致時，migration 什麼都不會做。這時候先查原因，不要硬改條件。

## 3. 部署後驗證（唯讀）

再跑一次 S1–S5，和部署前比：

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
     where id = '2026-12-14-09f12943a3') = 'peer_reviewed'                        as evidence_peer_reviewed;
```

四個欄位必須全部是 true：rev2 剛好 1 列、`current_revision_id` 等於 rev2、revisions 剛好比 S0 的 `revisions_total` 多 1 列、證據狀態是 `peer_reviewed`。任一項不符（或查不到列）就算部署失敗，要回報，不繼續後面的步驟，退回走第 4a。

### S1–S5 比對

| 檢查 | 預期 |
| --- | --- |
| S1 | `evidence_status = 'peer_reviewed'`、`review_status = 'revised'`、`display_title` 為 null、`current_revision_id` 換成新 id、`updated_at` 變新；其他欄位不變 |
| S2 | `revisions` +1、`claims` 增加的數量等於 rev1 的 claim 數、`sources` +1、`review_actions` +1 |
| S3 | 多一列 `https://doi.org/10.1016/S0140-6736(26)01602-8`（`The Lancet`、`related`、`published_at` null），CancerNetwork 那列不變 |
| S4 | `events` 不變；`revisions`、`claims`、`sources`、`review_actions` 的增量和 S2 一樣；`paper_domains` 恰好 +1；`papers_without_domain` 恰好 −1；`other_events_md5`、`other_revisions_md5` 與部署前相同 |
| S5 | ADAGE 那篇消失（部署前只有它時就是 1 → 0），其他列不變 |

確認 `paper_domains` 只多了那一列、其他論文沒變：

```sql
-- V1. 新增的那一列
select pd.* from app.paper_domains pd
join app.news n on n.paper_id = pd.paper_id
where n.id = 'aparicio-digliverdis-2026-adagetolerance';
-- 預期 1 列：colorectal-oncology、is_primary true、colorectal-ctdna-adjuvant、{adjuvant-therapy}、1.0、migration:#547

-- V2. 除了這一列以外的 paper_domains，指紋要等於部署前的 S4.paper_domains_md5
select md5(string_agg(to_jsonb(d)::text, '|' order by d.paper_id, d.domain_slug))
from app.paper_domains d
where not (d.assigned_by = 'migration:#547'
           and d.paper_id = (select paper_id from app.news where id = 'aparicio-digliverdis-2026-adagetolerance'));

-- V3. NICHE-2 新 revision
select revision_number, headline, correction_note, model_name, created_by
from app.news_revisions where event_id = '2026-12-14-09f12943a3' order by revision_number;
```

## 4. 退回

兩段彼此獨立，要退哪個就只寫哪個。每段都寫成一個新的 migration 檔，`supabase db push` 會把一個檔放在一個交易裡執行。條件都綁在 migration 寫入的標記上，沒套用過或已經退過時什麼都不改。

### 4a. 退回 NICHE-2（`20261216010000`）

正式庫的退回只有一種做法：新增 rev3，內容抄 rev1，不刪 rev2（ADR-0031 只增不改）。以下 SQL 是「屆時新增 data migration 的內容」，不是現在要在任何資料庫直接執行的東西（ADR-0049）。

把 `<S1 的 review_status>`、`<S1 的 display_title>` 換成部署前快照的值（`display_title` 原本是 null 就寫 `null`，不加引號）。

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
      review_status = '<S1 的 review_status>',
      display_title = '<S1 的 display_title>',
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

只有這種情況可以刪 rev2：staging，或正式庫已套用 migration、但還沒 revalidate `guthub-content`（沒有任何讀者看過 rev2）。正式庫即使符合這個例外，仍然要寫成新的 data migration 走 PR（ADR-0049）；staging 可以直接執行。已經 revalidate 之後，一律走 rev3。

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

### 4b. 退回 ADAGE（`20261216010100`）

```sql
delete from app.paper_domains pd
using app.news n
where n.id = 'aparicio-digliverdis-2026-adagetolerance'
  and pd.paper_id = n.paper_id
  and pd.domain_slug = 'colorectal-oncology'
  and pd.assigned_by = 'migration:#547';
```

## 5. 部署後步驟（Paul 安排，不在這個 PR 裡做）

1. 合併後依 ADR-0024 先自動部署到 staging；在 staging 跑 S0（第 2 節）與 S1–S5、第 3 節查詢。staging 沒有這兩筆資料時兩個檔都是 no-op，列數應完全不變。
2. 正式部署前，在 prod 跑 S0 與 S1–S5 並留存結果。prod 的 `rev1_rows` 必須剛好是 1，不是 1 就不部署 NICHE-2，條件不放寬；`rev1_claims_with_term` 大於 0 就另開 issue。
3. 用 `Deploy production` 部署（ADR-0024、ADR-0049）跑 migration，再 revalidate `guthub-content` tag（`apps/web/src/lib/content.ts` 的 `CONTENT_TAG`）。
4. 跑部署後硬檢查（第 3 節）：`current_revision_id` 換成 rev2，而且 revisions 剛好比 S0 多 1 列；任一項不符就算部署失敗，要回報，退回走第 4a。再跑 S1–S5 比對。
5. staging 與正式各看一次：
   - `/news/events/2026-12-14-09f12943a3/`：修訂版本 v2、證據狀態「同儕審查文獻」、更正說明、兩個來源。
   - `/news/aparicio-digliverdis-2026-adagetolerance/`、那篇論文的 `/papers/<slug>/`、`/specialties/colorectal-oncology/`：論文出現在大腸直腸腫瘤專科底下，網址不變。

## 6. 不會觸發的東西，以及會跟著變的東西

不會發出通知：

- 推播（`apps/api/src/guthub_api/announce.py:139-146`）只挑 `published_at >= current_date - 2` 且還沒寫進 `app.news_event_push_announcements` 的事件，而且要 `NEWSROOM_NOTIFY_ENABLED` 打開。這兩個 migration 都不動 `published_at`，也不動 `news_event_push_announcements`。
- 每日精選、LINE 早報（`daily.py:127`、`daily.py:146`，`line.py:107`、`line.py:161`）依 `first_published_at`（沒有時用 `published_at`）挑當天或過去 24 小時的事件，這兩欄都不動。LINE 每週統計（`line.py:458-511`）只讀 `app.line_broadcasts`。
- 不寫 `app.publish_events`，也不呼叫 revalidate。`publisher.py:207-208` 的 revalidate 只在 publisher 自己的流程裡。
- `supabase/migrations/` 裡沒有任何 trigger 掛在 `news_events`、`news_revisions`、`news_claims`、`news_event_sources`、`news_review_actions` 或 `paper_domains` 上。repo 裡也沒有 `pg_notify`。
- `scripts/display_title.py` 會補 `display_title` 為 null 的已發布事件（`:621-623`），但只在有人手動執行時跑，不會自動觸發。

會跟著變的東西：

- 事件頁、RSS/Atom 的 `<updated>`、sitemap 的 `lastmod` 會反映新的 `updated_at`（`apps/web/src/lib/seo.ts:378-386`、`:538-541`）。guid 不變（`seo.ts:279`、`:349`）。
- 每日精選的期刊欄取 `sources` 排序後第一筆的 publisher（`daily.py:165`），排序是 `published_at desc nulls last, url`。Lancet 列的 `published_at` 是 null，所以只要 CancerNetwork 那列有日期就還是排第一。如果 S3 顯示 CancerNetwork 也是 null，排序改看 URL，`https://doi.org/...` 會排到前面。
- ADAGE 論文會出現在 `/specialties/colorectal-oncology/`，該頁的 sitemap `lastmod` 可能跟著變（`seo.ts:518-524`）。論文網址（`apps/web/src/lib/site.ts:95-96`，用 slug）、sitemap 的論文列（`seo.ts:536`）、feed guid（`site.ts:457`，`paper/<slug>`）都不看 `paper_domains`。

## 7. 給 Quincy 判斷的點

- rev1 的 uuid 不公開，也不能查正式資料庫。比對條件因此用事件 id、`revision_number = 1`、五個欄位的完整現值逐字相等，再加上 `evidence_status = 'press_release'`。rev1 文字是 operator 從公開頁面取得的。
- Lancet 來源的 `source_kind` 用 `related`，比照 `newsroom/story.py` 為同一則事件補外部網址時的寫法；`publisher` 寫 `The Lancet`，不是 pipeline 慣用的主機名稱（會是 `doi.org`）。
- 有寫一列 `news_review_actions`（`revise`，`migration:#547`），比照 publisher.py；沒有寫 `publish_events`。
- `news_claims` 照 rev1 原樣複製。claim 內容不公開，這次沒有核對；如果 claim 文字裡也寫「大腸癌」，rev2 的 claims 會保留原字。
