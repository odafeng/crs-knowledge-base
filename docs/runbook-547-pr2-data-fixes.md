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

把 `<S1 的 review_status>`、`<S1 的 display_title>` 換成部署前快照的值（`display_title` 原本是 null 就寫 `null`）。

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

delete from app.news_event_sources
where event_id = '2026-12-14-09f12943a3'
  and url = 'https://doi.org/10.1016/S0140-6736(26)01602-8'
  and publisher = 'The Lancet';

-- rev2 的 claims 會隨 on delete cascade 一起刪掉；rev1 和它的 claims 不受影響。
delete from app.news_revisions r
where r.event_id = '2026-12-14-09f12943a3' and r.revision_number = 2 and r.created_by = 'migration:#547'
  and not exists (select 1 from app.news_events e where e.current_revision_id = r.id);
```

ADR-0031 要求 revision 只增不改。如果 rev2 已經公開一段時間，想留下紀錄，可以改成「新增 rev3、內容抄 rev1」，不刪 rev2。要選哪一種由 Paul 決定。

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

1. 合併後，`supabase/migrations/` 有變動，依 ADR-0024 會先自動部署到 staging。在 staging 跑第 2、3 節的查詢。staging 若沒有這兩筆資料，兩個檔都是 no-op，列數應完全不變。
2. 正式部署前先跑第 2 節快照並留存，再用 `Deploy production` 部署（ADR-0024、ADR-0049）。
3. 跑第 3 節驗證。
4. revalidate `guthub-content` tag（`apps/web/src/lib/content.ts` 的 `CONTENT_TAG`）。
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
