"use client";

// The home page's feedback box (G15 #350): a message to the maintainer, with an optional email for a reply. Works
// without signing in; the session is never sent, so feedback is not tied to an account.
import { usePathname } from "next/navigation";
import { useState } from "react";
import {
  CONTACT_EMAIL,
  draftError,
  MESSAGE_MAX,
  sendFeedback,
  type FeedbackOutcome,
} from "@/lib/feedback";
import styles from "./feedback.module.css";

export const FEEDBACK_NOTE =
  "發現錯誤、想看哪些主題，或對網站有任何建議，都歡迎告訴我們。不用登入。";

/** `note` replaces the opening line, as the in-page error report does (#396). */
export function FeedbackForm({ note = FEEDBACK_NOTE }: { note?: string } = {}) {
  const page = usePathname() ?? "/";
  const [message, setMessage] = useState("");
  const [email, setEmail] = useState("");
  const [website, setWebsite] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<FeedbackOutcome | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const error = draftError({ message, email });
    setProblem(error);
    if (error) return;
    setBusy(true);
    const result = await sendFeedback({ message, email, website }, page);
    setBusy(false);
    setOutcome(result);
    if (result.kind === "sent") {
      setMessage("");
      setEmail("");
    }
  }

  const status =
    problem ?? (outcome?.kind === "error" ? outcome.message : null);
  return (
    <form
      className={styles.form}
      onSubmit={submit}
      noValidate
      aria-describedby="feedback-note"
    >
      <p id="feedback-note" className="note">
        {note}
      </p>
      <label htmlFor="feedback-message">你的意見</label>
      <textarea
        id="feedback-message"
        name="message"
        rows={4}
        maxLength={MESSAGE_MAX}
        required
        value={message}
        aria-invalid={problem !== null && !message.trim()}
        onChange={(event) => {
          setMessage(event.target.value);
          setOutcome(null);
        }}
      />
      <label htmlFor="feedback-email">電子信箱（選填，需要回覆時才填）</label>
      <input
        id="feedback-email"
        name="email"
        type="email"
        autoComplete="email"
        maxLength={254}
        value={email}
        onChange={(event) => setEmail(event.target.value)}
      />
      <div className={styles.trap} aria-hidden="true">
        <label htmlFor="feedback-website">網站</label>
        <input
          id="feedback-website"
          name="website"
          tabIndex={-1}
          autoComplete="off"
          value={website}
          onChange={(event) => setWebsite(event.target.value)}
        />
      </div>
      <button className="btn btn--primary" type="submit" disabled={busy}>
        {busy ? "送出中…" : "送出意見"}
      </button>
      <div aria-live="polite">
        {status && <p role="alert">{status}</p>}
        {outcome?.kind === "sent" && <p>已收到，謝謝你的意見。</p>}
      </div>
      <p className="note">
        也可以直接寄信到 <a href={`mailto:${CONTACT_EMAIL}`}>{CONTACT_EMAIL}</a>
        。信箱只用來回覆你，詳見
        <a href="/privacy/">隱私權政策</a>。
      </p>
    </form>
  );
}
