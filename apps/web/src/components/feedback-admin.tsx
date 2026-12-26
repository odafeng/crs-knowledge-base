"use client";

// The maintainer's feedback inbox (G15 #350) and public corrections manager (Q2 #397, ADR-0045).
// The API decides who may read or write (app.accounts.is_admin); this page only hides itself from everyone else.
import Link from "next/link";
import { useEffect, useId, useRef, useState } from "react";
import { useAccount, type Account } from "@/components/account";
import { apiFetch, authEnabled } from "@/lib/auth";
import { errorMessage } from "@/lib/comments";
import {
  CORRECTION_KIND_LABELS,
  CORRECTION_TARGET_LABELS,
  CORRECTIONS_PATH,
  correctionHref,
  type Correction,
} from "@/lib/corrections";
import {
  SUMMARY_MAX,
  TARGET_ID_MAX,
  correctionDraftError,
  createCorrection,
  deleteCorrection,
  inferTargetFromPage,
  listPublicCorrections,
  resolvePaperId,
  type CorrectionDraft,
  type CorrectionKind,
  type CorrectionTargetKind,
} from "@/lib/corrections-admin";
import styles from "./feedback.module.css";

type SignedIn = Extract<Account, { status: "signed-in" }>;
type Item = {
  id: string;
  message: string;
  email: string | null;
  page: string | null;
  createdAt: string;
  handledAt: string | null;
};

const EMPTY_DRAFT: CorrectionDraft = {
  targetKind: "paper",
  targetId: "",
  kind: "corrected",
  summary: "",
  feedbackId: null,
};

const when = (iso: string) =>
  new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    dateStyle: "short",
    timeStyle: "short",
  }).format(new Date(iso));

export function FeedbackAdmin() {
  const account = useAccount();
  if (!authEnabled) return <p>登入功能尚未開放。</p>;
  if (account.status === "loading") return <p aria-live="polite">載入中…</p>;
  if (account.status === "unavailable")
    return <p role="alert">目前無法連線到帳號服務，請稍後再試。</p>;
  if (account.status === "signed-out") {
    return (
      <p>
        請先<Link href="/login/?next=%2Fadmin%2Ffeedback%2F">登入</Link>。
      </p>
    );
  }
  if (!account.isAdmin) return <p role="alert">需要管理者權限。</p>;
  return <Inbox account={account} />;
}

function Inbox({ account }: { account: SignedIn }) {
  const [items, setItems] = useState<Item[] | null>(null);
  const [failed, setFailed] = useState(false);

  const [corrections, setCorrections] = useState<Correction[] | null>(null);
  const [correctionsFailed, setCorrectionsFailed] = useState(false);
  const [draft, setDraft] = useState<CorrectionDraft>(EMPTY_DRAFT);
  const [linkedPage, setLinkedPage] = useState<string | null>(null);
  const [paperIdHint, setPaperIdHint] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [formNotice, setFormNotice] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);

  const token = account.token;
  const lookupSeq = useRef(0);
  const summaryInputRef = useRef<HTMLInputElement>(null);
  const targetIdInputRef = useRef<HTMLInputElement>(null);
  const formId = useId();

  useEffect(() => {
    let live = true;
    apiFetch("/admin/feedback", token)
      .then((response) => {
        if (!response.ok) throw new Error(String(response.status));
        return response.json();
      })
      .then(
        (data: { items: Item[] }) => live && setItems(data.items),
        () => live && setFailed(true),
      );
    listPublicCorrections().then(
      (list) => live && setCorrections(list),
      () => live && setCorrectionsFailed(true),
    );
    return () => {
      live = false;
    };
    // Load once; hourly token refreshes do not change the lists.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function mark(item: Item, handled: boolean) {
    const response = await apiFetch(`/admin/feedback/${item.id}`, token, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ handled }),
    });
    if (!response.ok) return setFailed(true);
    const updated: Item = await response.json();
    setItems(
      (list) => list && list.map((x) => (x.id === item.id ? updated : x)),
    );
  }

  async function remove(item: Item) {
    const response = await apiFetch(`/admin/feedback/${item.id}`, token, {
      method: "DELETE",
    });
    if (!response.ok && response.status !== 404) return setFailed(true);
    setItems((list) => list && list.filter((x) => x.id !== item.id));
    if (draft.feedbackId === item.id) {
      setDraft((prev) => ({ ...prev, feedbackId: null }));
      setLinkedPage(null);
    }
  }

  function startCorrectionFromFeedback(item: Item) {
    const seq = ++lookupSeq.current;
    const inferred = inferTargetFromPage(item.page);
    setFormError(null);
    setFormNotice(null);
    setLinkedPage(item.page ?? "/");
    setPaperIdHint(null);
    setDraft({
      targetKind: inferred?.targetKind ?? "paper",
      targetId: inferred?.targetId ?? "",
      kind: "corrected",
      summary: "",
      feedbackId: item.id,
    });

    if (inferred?.isPaperSlug) {
      setPaperIdHint("已從網址帶入文獻 slug，正在查詢 Paper.id…");
      resolvePaperId(inferred.targetId).then((paperId) => {
        if (lookupSeq.current !== seq) return;
        if (paperId) {
          setDraft((prev) => ({ ...prev, targetId: paperId }));
          setPaperIdHint(`已自動帶入文獻 ID：${paperId}`);
        } else {
          setPaperIdHint(
            "未能自動查詢 Paper.id，請確認目標 ID 是否為文獻 ID。",
          );
        }
      });
    }

    const focusTarget = inferred
      ? summaryInputRef.current
      : targetIdInputRef.current;
    focusTarget?.scrollIntoView({ behavior: "smooth", block: "center" });
    focusTarget?.focus();
  }

  function clearLinkedFeedback() {
    lookupSeq.current += 1;
    setDraft((prev) => ({ ...prev, feedbackId: null }));
    setLinkedPage(null);
    setPaperIdHint(null);
  }

  async function submitCorrection(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const validation = correctionDraftError(draft);
    if (validation) {
      setFormError(validation);
      setFormNotice(null);
      return;
    }
    setSubmitting(true);
    setFormError(null);
    setFormNotice(null);
    const outcome = await createCorrection(draft, token);
    setSubmitting(false);
    if (outcome.kind === "error") {
      setFormError(outcome.message);
      return;
    }
    const created: Correction = {
      id: outcome.item.id,
      targetKind: outcome.item.targetKind,
      targetId: outcome.item.targetId,
      path: outcome.item.path,
      kind: outcome.item.kind,
      summary: outcome.item.summary,
      correctedOn: outcome.item.correctedOn,
    };
    setCorrections((list) => [created, ...(list ?? [])]);
    setCorrectionsFailed(false);
    setDraft(EMPTY_DRAFT);
    setLinkedPage(null);
    setPaperIdHint(null);
    setFormNotice("已公開記為更正，並已通知更新對應頁面與更正紀錄頁。");
  }

  async function removeCorrection(id: string) {
    setDeletingId(id);
    setListError(null);
    const outcome = await deleteCorrection(id, token);
    setDeletingId(null);
    if (outcome.kind === "error") {
      setListError(outcome.message);
      return;
    }
    setConfirmDeleteId(null);
    setCorrections((list) => list && list.filter((item) => item.id !== id));
    setFormNotice("已從公開更正紀錄移除。");
  }

  const summaryLength = [...draft.summary.trim()].length;
  const open = items ? items.filter((item) => !item.handledAt).length : 0;

  return (
    <>
      {failed ? (
        <p role="alert">{errorMessage(null, "load")}</p>
      ) : items === null ? (
        <p aria-live="polite">載入中…</p>
      ) : items.length === 0 ? (
        <p>目前沒有意見反應。</p>
      ) : (
        <>
          <p>
            共 {items.length} 則，{open} 則未處理。
          </p>
          <ul className={styles.list}>
            {items.map((item) => (
              <li
                key={item.id}
                className={
                  item.handledAt
                    ? `${styles.item} ${styles.handled}`
                    : styles.item
                }
              >
                <p className={styles.meta}>
                  <time dateTime={item.createdAt}>{when(item.createdAt)}</time>
                  <span>{item.page ?? "/"}</span>
                  {item.email ? (
                    <a href={`mailto:${encodeURIComponent(item.email)}`}>
                      {item.email}
                    </a>
                  ) : (
                    <span>沒有留信箱</span>
                  )}
                </p>
                <p className={styles.message}>{item.message}</p>
                <div className={styles.actions}>
                  <button
                    className="btn"
                    type="button"
                    onClick={() => startCorrectionFromFeedback(item)}
                  >
                    記為更正
                  </button>
                  <button
                    className="btn"
                    type="button"
                    onClick={() => mark(item, !item.handledAt)}
                  >
                    {item.handledAt ? "改回未處理" : "標記已處理"}
                  </button>
                  <button
                    className="btn"
                    type="button"
                    onClick={() => remove(item)}
                  >
                    刪除
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}

      <section className={styles.section} aria-labelledby={`${formId}-heading`}>
        <div className={styles.sectionHead}>
          <h2 id={`${formId}-heading`}>公開更正紀錄</h2>
          <Link href={CORRECTIONS_PATH}>檢視公開頁</Link>
        </div>

        <form className={styles.form} onSubmit={submitCorrection} noValidate>
          {draft.feedbackId && (
            <div className={styles.linkedFeedback}>
              <span>
                已連結意見反應（來源頁面：{linkedPage ?? "/"}
                ；公開頁不會顯示意見內容或信箱）
              </span>
              <button
                className="btn"
                type="button"
                onClick={clearLinkedFeedback}
              >
                取消連結
              </button>
            </div>
          )}

          <div className={styles.fieldRow}>
            <div className={styles.field}>
              <label htmlFor={`${formId}-target-kind`}>目標類型</label>
              <select
                id={`${formId}-target-kind`}
                value={draft.targetKind}
                onChange={(event) => {
                  setPaperIdHint(null);
                  setDraft((prev) => ({
                    ...prev,
                    targetKind: event.target.value as CorrectionTargetKind,
                  }));
                }}
              >
                {(
                  Object.keys(
                    CORRECTION_TARGET_LABELS,
                  ) as CorrectionTargetKind[]
                ).map((key) => (
                  <option key={key} value={key}>
                    {CORRECTION_TARGET_LABELS[key]}
                  </option>
                ))}
              </select>
            </div>

            <div className={styles.field}>
              <label htmlFor={`${formId}-kind`}>處置類型</label>
              <select
                id={`${formId}-kind`}
                value={draft.kind}
                onChange={(event) =>
                  setDraft((prev) => ({
                    ...prev,
                    kind: event.target.value as CorrectionKind,
                  }))
                }
              >
                {(Object.keys(CORRECTION_KIND_LABELS) as CorrectionKind[]).map(
                  (key) => (
                    <option key={key} value={key}>
                      {CORRECTION_KIND_LABELS[key]}
                    </option>
                  ),
                )}
              </select>
            </div>
          </div>

          <div className={styles.field}>
            <label htmlFor={`${formId}-target-id`}>目標項目 ID</label>
            <input
              ref={targetIdInputRef}
              id={`${formId}-target-id`}
              type="text"
              required
              maxLength={TARGET_ID_MAX}
              placeholder="文獻填 Paper.id，新聞或事件填該筆 ID"
              value={draft.targetId}
              onChange={(event) => {
                setPaperIdHint(null);
                setDraft((prev) => ({ ...prev, targetId: event.target.value }));
              }}
            />
            {paperIdHint && <p className={styles.hint}>{paperIdHint}</p>}
          </div>

          <div className={styles.field}>
            <label htmlFor={`${formId}-summary`}>
              更正說明（{summaryLength} / {SUMMARY_MAX} 字）
            </label>
            <input
              ref={summaryInputRef}
              id={`${formId}-summary`}
              type="text"
              required
              maxLength={SUMMARY_MAX}
              placeholder="一句單行說明，例如：OS 中位數由 9.3 改為 9.0 個月。"
              value={draft.summary}
              onChange={(event) =>
                setDraft((prev) => ({ ...prev, summary: event.target.value }))
              }
            />
            <p className={styles.hint}>
              將公開顯示於該頁面與 /corrections/，請勿填寫病人個資。
            </p>
          </div>

          {formError && <p role="alert">{formError}</p>}
          {formNotice && <p aria-live="polite">{formNotice}</p>}

          <button className="btn" type="submit" disabled={submitting}>
            {submitting ? "送出中…" : "送出更正"}
          </button>
        </form>

        {listError && <p role="alert">{listError}</p>}

        {correctionsFailed ? (
          <p role="alert">暫時無法載入公開更正紀錄，請稍後再試。</p>
        ) : corrections === null ? (
          <p aria-live="polite">載入更正紀錄中…</p>
        ) : corrections.length === 0 ? (
          <p className={styles.hint}>目前沒有公開更正紀錄。</p>
        ) : (
          <ul className={styles.list}>
            {corrections.map((entry) => {
              const href = correctionHref(entry);
              const confirming = confirmDeleteId === entry.id;
              const deleting = deletingId === entry.id;
              return (
                <li key={entry.id} className={styles.item}>
                  <p className={styles.meta}>
                    <time dateTime={entry.correctedOn}>
                      {entry.correctedOn}
                    </time>
                    <span>{CORRECTION_KIND_LABELS[entry.kind]}</span>
                    <span>{CORRECTION_TARGET_LABELS[entry.targetKind]}</span>
                    <span>{entry.targetId}</span>
                  </p>
                  <p className={styles.message}>{entry.summary}</p>
                  {entry.path && (
                    <p className={styles.hint}>
                      {href ? (
                        <Link href={href}>{entry.path}</Link>
                      ) : (
                        entry.path
                      )}
                    </p>
                  )}
                  <div className={styles.actions}>
                    {confirming ? (
                      <>
                        <button
                          className="btn"
                          type="button"
                          disabled={deleting}
                          onClick={() => removeCorrection(entry.id)}
                        >
                          {deleting ? "刪除中…" : "確認刪除"}
                        </button>
                        <button
                          className="btn"
                          type="button"
                          disabled={deleting}
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          取消
                        </button>
                      </>
                    ) : (
                      <button
                        className="btn"
                        type="button"
                        onClick={() => {
                          setListError(null);
                          setConfirmDeleteId(entry.id);
                        }}
                      >
                        刪除更正
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </>
  );
}
