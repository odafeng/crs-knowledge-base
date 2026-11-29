"use client";

// An admin's unpublish button on a paper, story or Newsroom event (E6 #159; no review buttons, ADR-0033/0034). The API decides
// who may use it (app.accounts.is_admin); everyone else never sees it. Unpublishing asks once more before sending.
import { useState } from "react";
import { useAccount } from "@/components/account";
import { apiFetch, authEnabled } from "@/lib/auth";
import { reviewMessage } from "@/lib/review";

type State =
  | { kind: "idle" | "confirm" | "sending" }
  | { kind: "done"; ok: boolean; message: string };

export function ReviewActions({
  kind,
  target,
}: {
  kind: "paper" | "news" | "news_event";
  target: string;
}) {
  const account = useAccount();
  const [state, setState] = useState<State>({ kind: "idle" });
  if (!authEnabled || account.status !== "signed-in" || !account.isAdmin)
    return null;
  const token = account.token;

  async function send() {
    // Newsroom events are withdrawn through the publisher (ADR-0031); papers and stories are unpublished.
    const action = kind === "news_event" ? "withdraw" : "unpublish";
    setState({ kind: "sending" });
    const response = await apiFetch("/admin/content-requests", token, {
      method: "POST",
      body: JSON.stringify({ action, kind, target }),
    }).catch(() => null);
    const started =
      response?.status === 202
        ? await response
            .json()
            .then((body: { started: boolean }) => body.started)
            .catch(() => false)
        : false;
    setState({
      kind: "done",
      ...reviewMessage(
        response?.status ?? null,
        started,
        response?.headers.get("Retry-After") ?? null,
      ),
    });
  }

  if (state.kind === "done")
    return (
      <p className="callout" role={state.ok ? "status" : "alert"}>
        {state.message}
      </p>
    );
  const busy = state.kind === "sending";
  return (
    <div className="review-actions" role="group" aria-label="管理者操作">
      {state.kind === "confirm" ? (
        <button
          className="btn btn--secondary"
          type="button"
          onClick={() => send()}
        >
          確定撤下
        </button>
      ) : (
        <button
          className="btn btn--secondary"
          type="button"
          disabled={busy}
          onClick={() => setState({ kind: "confirm" })}
        >
          撤下
        </button>
      )}
    </div>
  );
}
