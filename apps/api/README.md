# GutHub API

FastAPI 服務，依 [ADR-0016](../../docs/adr/0016-api-data-cloud-boundaries.md) 部署在 Cloud Run。API 格式以 [`contracts/openapi.yaml`](../../contracts/openapi.yaml) 為準，FastAPI 自動產生的 `/docs` 與 `/openapi.json` 已關閉。

## 本機開發

需要 [uv](https://docs.astral.sh/uv/)。Python 版本由 `.python-version` 固定為 3.12，依賴由 `uv.lock` 鎖定。

```sh
cd apps/api
uv sync --frozen
uv run --frozen uvicorn guthub_api.main:app --reload
curl localhost:8000/api/v1/health
```

## 設定

設定只從 `GUTHUB_*` 環境變數讀取（`guthub_api/settings.py`）。祕密不寫進 repository，也不會送到前端。

| 變數 | 值 | 預設 |
|---|---|---|
| `GUTHUB_ENVIRONMENT` | `development`、`test`、`staging`、`production` | `development` |
| `GUTHUB_DATABASE_URL` | PostgreSQL 連線字串，使用被授予 `guthub_api` 的 login role（見 [supabase/README.md](../../supabase/README.md)） | 無；`staging`、`production` 缺少時啟動失敗 |
| `GUTHUB_SUPABASE_URL` | Supabase project URL，例如 `http://127.0.0.1:54321`。用它的 Auth JWKS 驗證登入 token | 無；未設定時需要登入的端點回 503 |
| `GUTHUB_CORS_ORIGINS` | 允許從瀏覽器呼叫 API 的網站 origin，JSON 陣列，例如 `["https://guthub.example"]` | `[]`（不開 CORS） |

## 檢查

```sh
uv run --frozen ruff check . && uv run --frozen ruff format --check .
uv run --frozen pyright
uv run --frozen pytest
```

測試包含四部分：unit（設定、錯誤格式）、contract（實作的路由必須寫在 `openapi.yaml`，回應要符合其 schema）、smoke（實際啟動 uvicorn 打 `/health`），以及資料庫 integration（`tests/test_db_schema.py`）。

資料庫測試需要先 `supabase start`（見 [supabase/README.md](../../supabase/README.md)），再帶入連線設定。沒有設定時會 skip；CI 設了 `GUTHUB_REQUIRE_DB=1`，缺設定會直接失敗。

```sh
eval "$(supabase status -o env --workdir ../.. | grep -E '^(API_URL|DB_URL|REST_URL|ANON_KEY|SERVICE_ROLE_KEY)=')"
GUTHUB_TEST_DATABASE_URL=$DB_URL GUTHUB_TEST_REST_URL=$REST_URL GUTHUB_TEST_SUPABASE_URL=$API_URL \
GUTHUB_TEST_ANON_KEY=$ANON_KEY GUTHUB_TEST_SERVICE_KEY=$SERVICE_ROLE_KEY \
uv run --frozen pytest
```

## 帳號與登入（D1）

登入由 Supabase Auth 處理（Google 與 Email 一次性連結，ADR-0017）。API 只接受 `Authorization: Bearer <access token>`，不讀 cookie；token 用 Supabase 的 JWKS 驗章（只接受 ES256／RS256），並檢查 `aud`、`iss`、`exp`、`role`，匿名登入的 session 一律拒絕。設計與取捨見 [ADR-0020](../../docs/adr/0020-browser-session-and-bearer-api.md)。

- `GET /me`：本人的顯示名稱與是否為管理者。還沒設定名稱時 `displayName` 是 `null`。
- `PUT /me`：設定或修改顯示名稱（去頭尾空白後 1–80 字，不可含控制字元）；第一次設定時建立帳號。
- 管理者只看 `app.accounts.is_admin`，由維護者直接在資料庫設定；token 的 metadata 不能授權。`accounts.require_admin` 給 D5 的審核端點使用。

回應都帶 `Cache-Control: private, no-store` 與 `Vary: Authorization`。

## 讀者留言（D2）

留言是純文字，存在獨立的 `app.comments`，和期刊 commentary 分開，也不會成為文獻的證據或來源（ADR-0017）。

| 端點 | 誰可以用 | 說明 |
|---|---|---|
| `GET /papers/{id}/comments` | 所有人 | 只列已公開、未刪除的留言；文獻撤下後回 404。依 `(created_at, id)` 分頁，翻頁期間有新留言也不會重複或漏掉 |
| `POST /papers/{id}/comments` | 已設定顯示名稱的讀者 | 署名留言保存發文當時的名稱；匿名留言不回傳任何作者資訊。帳號第一則留言是 `pending`，由資料庫 trigger 決定 |
| `GET /me/comments` | 本人 | 自己的留言與審核狀態（含 `pending`、`hidden`） |
| `PATCH`、`DELETE /comments/{id}` | 只有作者（管理者也不行） | 修改不改變審核狀態；刪除是軟刪除，90 天後清除作者對應 |
| `POST /comments/{id}/reports` | 已設定顯示名稱的讀者 | 只能檢舉看得到的留言，不能檢舉自己的；同一則只能檢舉一次（409） |
| `PUT`、`DELETE /comments/{id}/likes` | 已設定顯示名稱的讀者 | 對看得到、不是自己的留言按讚或取消，重複呼叫結果相同；回傳讚數與自己是否已讚。公開留言只有 `likeCount`，不會回傳誰按讚 |
| `GET /me/likes?paperId=` | 本人 | 自己在某篇文獻讚過哪些留言 |

本文 1–2000 字元、檢舉理由 1–1000 字元，只允許換行與 tab 兩種控制字元。審核與隱藏在 D5。

發文限制（D4）：每個帳號 10 分鐘 5 則、24 小時 50 則，超過時回 429 並帶 `Retry-After`（秒）。已刪除的留言也算數，刪掉不能重置額度。同一人 10 分鐘內在同一篇文獻送出相同內容與相同署名方式，視為重送，回傳第一則留言的收據，不會多出一則，也不佔額度。計數與重送判斷在資料庫交易裡、以每位作者一把 advisory lock 執行，多個 API instance 同時收到請求時限制依然有效。數值可用環境變數調整：

| 變數 | 預設 |
|---|---|
| `GUTHUB_COMMENT_BURST_LIMIT`／`GUTHUB_COMMENT_BURST_MINUTES` | 5 則／10 分鐘 |
| `GUTHUB_COMMENT_DAILY_LIMIT` | 50 則（最近 24 小時） |
| `GUTHUB_COMMENT_LIKE_LIMIT` | 60 次按讚或取消／`GUTHUB_COMMENT_BURST_MINUTES`（狀態沒變的重複請求不計） |

CORS 會公開 `Retry-After`，讓網站告訴讀者要等多久。

## 病人資料攔截

論壇開串、回覆、編輯，以及文獻留言的新增與編輯，會先用 `guthub_api/phi_filter.py` 掃過標題和本文，掃完才讀寫資料庫。內容看起來像台灣病人的識別資料時，API 回 422（`validation_error`），訊息固定是「內容疑似含有可辨識病人身分的資料……請移除後再送出」，不附比對到的文字、位置或類別。log 只記端點和各類別命中數，例如 `{"where": "forum.create_reply", "phi": {"phone": 1}}`。

判斷全在本機用 regex 做，不呼叫模型，也不連網路。比對前先把全形字轉半形、各種破折號換成 `-`，並刪掉零寬字元。

| 類別 | 攔下的內容 |
|---|---|
| `national_id` | 身分證字號、新式（第二碼 8／9）與舊式（第二碼 A–D）居留證號，要通過檢查碼 |
| `chart_number` | 「病歷號」「病歷」「chart no.」「MRN」等字後面的 6–10 位數字 |
| `phone` | 手機（09xx、+886 9xx）與市話（02-xxxx-xxxx、(07) xxx-xxxx、+886-2-…） |
| `birth_date` | 「生日」「出生」「DOB」「born」後面幾個字內的完整日期，西元、民國都算 |
| `email` | 任何 email 地址 |
| `patient_name` | 常見姓氏開頭的 2–4 字中文姓名，只認三種寫法：「姓名：王小明」；「王小明先生／小姐／阿伯…」；「病人王小明，65 歲」或「患者王小明（女）」這類病人加姓名再接年齡或性別 |

刻意不攔的寫法（避免擋到一般病例討論）：只有姓氏加稱謂（王先生、林阿姨、黃醫師）、沒有稱謂或年齡的姓名、英文拼音姓名、中文數字寫的號碼、沒有出生字樣的日期、只有月日或只有年份的生日、地址。完整清單在模組 docstring。檢舉理由和管理者填的處理原因不公開，所以不檢查，檢舉人有時就得引用違規內容。之後的更正功能（Q2）可直接呼叫 `reject_if_phi(*texts, where=...)`。

## 留言審核（D5）

只有 `app.accounts.is_admin` 的帳號能用，由維護者在資料庫設定（`update app.accounts set is_admin = true where id = '<account id>'`）。網站的審核頁在 `/admin/comments/`，帳號設定頁會顯示入口。

- `GET /admin/comments`：等待第一次審核（`pending`）或有未處理檢舉的留言，舊的在前。附上檢舉理由，不附檢舉人與作者。
- `PATCH /admin/comments/{id}`：`{action, reason}`。`publish` 用於核准、復原，或保留被檢舉的留言；`hide` 對讀者隱藏留言。兩者都會結束這則留言未處理的檢舉。狀態不會改變時回 409。
- `POST /admin/comments/{id}/author`：`{reason}`，回傳作者的帳號 ID 與顯示名稱。作者對應在刪除 90 天後清除，之後回 404。

每個動作與每次查看作者都在同一個交易裡寫入 `app.moderation_events`（append-only），包含操作者與原因。審核只改讀者留言，不會改動文獻、文獻的審核狀態或期刊 commentary。公開留言列表帶 `Cache-Control: public, max-age=30`，所以隱藏後最多 30 秒內，CDN 或瀏覽器快取可能仍顯示舊列表。

## 讀取 API（B5）

`/papers`、`/papers/{id}`、`/news`、`/news/{id}`、`/topics`、`/topics/{key}`、`/search` 依 contract 實作：

- 只讀 `app.public_*` view，撤下的內容與指向它的 relation 都不會出現。
- 所有 HTML 欄位（`detailHtml`、治療卡片 `body_html`、robotic 卡片與 timeline）以 nh3 白名單清理。白名單依現有內容實際使用的標籤訂定，`style`、`target` 會被移除。
- 分頁用 opaque cursor（內部是 offset）。內容一週只變動幾次，翻頁期間剛好有資料變動而跳號的機率很低，換取分頁邏輯簡單一致。
- 搜尋的欄位、標題格式與排序（news 在前）沿用網站的搜尋索引。
- 公開回應帶 `Cache-Control: public, max-age=300`；資料庫連不上時回 503 `unavailable`，`/health` 也一樣。

錯誤一律回傳 `{"error": {"code", "message", "requestId"}}`，並附 `X-Request-ID` header。request ID 一律由伺服器產生，client 傳來的值會被忽略。未預期的錯誤回 500，只寫 log，不把內部訊息回給 client。
