# ADR-0045: Take an error report on the page itself, and keep a public corrections log

## Status
Proposed (2026-12-07). Tracked in Q1 #396 and Q2 #397.

## Context
ADR-0033 dropped per-item human review and auto-publishes AI-written papers and news. One consequence is that a mistake stays live until someone notices it and presses "撤下". Nothing prompts anyone to look, and a takedown leaves no public record of what was wrong.

Readers are the people most likely to catch a mistake, but the only form is on the home page (ADR-0039). A report from there does not say which page was wrong unless the writer types the path, and the site never publishes what was then changed.

The maintainer has kept auto-publish: Newsroom and Paper Watch still go out without a person in the loop. The gap to close is what happens after a mistake is found, not how content is published.

## Decision

### Q1 (#396): reuse the home-page feedback form
- Paper, news and event pages carry a collapsed "回報這頁的錯誤" entry at the end of the article. Opening it shows the existing form (no sign-in, email optional). There is no new form and no new table.
- Submissions go to `POST /feedback`. The `page` field is the current path, so the admin list and the notification mail already show which page it came from.
- The daily cap of 100 messages per Taiwan day, and the rule that only the first 10 are mailed at once, stay shared with the home-page form. The Resend plan sends at most 100 emails a day, sign-in links included; this work does not add a second quota.

### Q2 (#397): a public corrections log
- A new table, `app.corrections`, records what was changed or withdrawn:

  | Column | Meaning |
  | --- | --- |
  | `id` | `uuid`, default `gen_random_uuid()` |
  | `target_kind` | `paper`, `news` or `event` |
  | `target_id` | The content row's own id (`app.papers.id`, `app.news.id`, or `app.news_events.id`). Those ids are text, not UUIDs. The path is not the key, because a slug can change and the record must still point at the same item. |
  | `path` | The path at the time of the correction, used only for display. |
  | `kind` | `corrected` (the text was fixed) or `withdrawn` (the item was taken down). |
  | `summary` | One-sentence explanation, at most 280 characters. |
  | `corrected_on` | A date, defaulting to today in Asia/Taipei. |
  | `feedback_id` | Optional foreign key to `app.feedback`. On delete of the feedback row, this is set to null; the correction itself remains. |
  | `created_by`, `created_at` | Which admin created it, and when. |

  There is no foreign key from `target_id` to a single content table, because the target lives in one of three tables. The API checks that the pair `(target_kind, target_id)` exists before inserting.
- Public reads go only through the view `app.corrections_public`. The view exposes kind, target (`target_kind` and `target_id`), path, summary and date (`corrected_on`). It does not expose `feedback_id`, the feedback message, the reporter's email, or `created_by`. The "public data contains no personal information" rule in Q2 is enforced by the shape of this view, not by the API author remembering to omit columns.
- The table itself is granted like `app.feedback`: not to `anon` or `authenticated`. The public `GET` endpoint selects only from the view.
- API:
  - `GET /corrections` is public and lists corrections, newest `corrected_on` first. The site also has a `/corrections/` page that uses this list.
  - `POST` and `DELETE` are admin-only, with the same `require_admin` gate as the feedback admin endpoints. From `/admin/feedback/`, an admin can attach a correction to a feedback row ("記為更正") or create one without a feedback row.
  - The paper, news and event content APIs include that item's `corrections[]`, so the page does not make a second request. A corrected page shows "本頁於 YYYY-MM-DD 更正：…".
- After `POST` or `DELETE`, the API calls `/api/revalidate` for the target page and for `/corrections/`. When those pages later use ISR, a new or removed correction still appears immediately.
- The about page adds a short "錯誤與更正" section that says how to report a mistake, that corrections are listed in public, and links to `/corrections/`.
- Follow-up, not this week: the admin "撤下" button may write a `withdrawn` row with a reason at the same time. Until then, a takedown still leaves no public record.

## Consequences
- Auto-publish (ADR-0033, ADR-0034) is unchanged. What changes is that a reader can report a mistake on the page, and a correction, once written, is visible.
- A report does not become a correction by itself. An admin still has to write the summary. Until they do, the page looks as if nothing happened.
- Corrections are public and stay until an admin deletes them. The privacy policy should say so. Deleting a feedback message does not delete the correction, and the public view never had the message or the email.
- Because public reads go through the view, adding a column to `app.corrections` later does not leak it until someone also adds it to the view.
- The design works with the planned ISR change: public pages can be cached, and revalidation after a write keeps the correction current.
- Page reports share the home-page cap. A flood of reports can use up the instant-mail slots and, at 100 in a day, block other readers for the rest of the day. They still have the contact address.
- Until the takedown follow-up is built, pressing "撤下" still leaves no public explanation.
