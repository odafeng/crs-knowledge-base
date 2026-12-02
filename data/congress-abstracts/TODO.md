# 待補的 ESMO 會議摘要

以下四篇是 Annals of Oncology 增刊摘要，PubMed 與 Europe PMC 都查無紀錄。Crossref 有書目、沒有摘要本文。這次沒有取得可以核對數字的官方摘要，所以沒有建立 `.txt`。請維護者從增刊原文複製摘要後，依 README 的檔名放進這個目錄。不要用投影片或其他二手整理。

出版社從這個環境擋住了取文：

- `www.annalsofoncology.org` 的摘要頁與 PDF 回 HTTP 403（Cloudflare「Just a moment」）。
- ScienceDirect 回 HTTP 403，並標了 `tdm-reservation`。
- Elsevier API 回 401，需要 API key。
- Unpaywall 把前三篇（2026）標成出版社 OA，PDF 仍是上面那個被擋住的網址。第四篇（2025）標成 `is_oa: false`（封閉）。

| 摘要 | 出處 | DOI | 建議檔名 | 官方 PDF（Unpaywall） |
|---|---|---|---|---|
| 857P Hsu HC et al. | Ann Oncol 2026;37(suppl):S716 | `10.1016/j.annonc.2026.08.1044` | `10.1016_j.annonc.2026.08.1044.txt` | https://www.annalsofoncology.org/article/S0923-7534(26)02542-1/pdf |
| 879eP PARIS, Ke TW et al. | Ann Oncol 2026;37(suppl):S726-7 | `10.1016/j.annonc.2026.08.1066` | `10.1016_j.annonc.2026.08.1066.txt` | https://www.annalsofoncology.org/article/S0923-7534(26)02564-0/pdf |
| 980eP Chang PH et al. | Ann Oncol 2026;37(suppl):S761 | `10.1016/j.annonc.2026.08.1165` | `10.1016_j.annonc.2026.08.1165.txt` | https://www.annalsofoncology.org/article/S0923-7534(26)02663-3/pdf |
| 235eP Chang PH et al. | Ann Oncol 2025;36(suppl):S1833-4 | `10.1016/j.annonc.2025.10.058` | `10.1016_j.annonc.2025.10.058.txt` | 封閉，無 OA 位置 |

主題都是 `mCRC-RAS-wt`（`topic:ras-wt`）。檔案進 repo、worker image 部署之後，用 Review papers workflow 的 `dois` 輸入送審。
