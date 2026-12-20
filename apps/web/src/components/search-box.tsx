"use client";

// The 文獻 page's search box. Keyword matches from /search.json appear as the reader types, as search.js did on the
// old site; once they pause, the meaning search adds what the words missed (H14 #367). The meaning search waits for
// the pause because each query is a paid embedding; if it fails (offline, paused, rate limited) the keyword matches
// stand on their own.
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useAccount } from "@/components/account";
import { Hits } from "@/components/ask-site";
import { Icon } from "@/components/reading";
import { KEYWORD_SHOWN, loadIndex, related } from "@/lib/hybrid";
import { safeSitePath } from "@/lib/safe-href";
import { findEntries, type SearchEntry } from "@/lib/search";
import { grouped, semanticSearch, type SemanticHit } from "@/lib/semantic";

const PAUSE_MS = 600;

type State =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "done"; hits: SearchEntry[] };

export function SearchBox() {
  const account = useAccount();
  const input = useRef<HTMLInputElement>(null);
  const pause = useRef<ReturnType<typeof setTimeout>>(undefined);
  const [state, setState] = useState<State>({ kind: "idle" });
  const [meaning, setMeaning] = useState<SemanticHit[] | "pending" | null>(
    null,
  );

  useEffect(() => {
    if (location.hash === "#q") input.current?.focus();
    return () => clearTimeout(pause.current);
  }, []);

  function searchMeaning(query: string) {
    clearTimeout(pause.current);
    if (findEntries([], query) === null) return setMeaning(null);
    setMeaning("pending");
    const token = account.status === "signed-in" ? account.token : undefined;
    pause.current = setTimeout(async () => {
      const outcome = await semanticSearch(query, token);
      // Ignore answers to queries the reader has already typed past.
      if (input.current?.value !== query) return;
      setMeaning(outcome.kind === "done" ? outcome.hits : []);
    }, PAUSE_MS);
  }

  async function search(query: string) {
    searchMeaning(query);
    if (findEntries([], query) === null) return setState({ kind: "idle" });
    setState((s) => (s.kind === "done" ? s : { kind: "loading" }));
    try {
      const index = await loadIndex();
      if (input.current?.value !== query) return;
      setState({ kind: "done", hits: findEntries(index, query) ?? [] });
    } catch {
      if (input.current?.value === query) setState({ kind: "error" });
    }
  }

  const shown = state.kind === "done" ? state.hits.slice(0, KEYWORD_SHOWN) : [];
  const { evidence, forum } = grouped(
    Array.isArray(meaning) ? related(shown, meaning) : [],
  );

  return (
    <>
      <form
        className="search"
        role="search"
        onSubmit={(event) => event.preventDefault()}
      >
        <label className="visually-hidden" htmlFor="q">
          搜尋消息與文獻
        </label>
        <Icon name="search" />
        <input
          ref={input}
          id="q"
          type="search"
          name="q"
          maxLength={200}
          placeholder="搜尋試驗、藥物、疾病，或直接問問題（例：NICHE、肛門廔管）"
          autoComplete="off"
          onChange={(event) => search(event.target.value)}
        />
      </form>
      <div id="search-results" className="search-results" aria-live="polite">
        {state.kind === "loading" && <p>搜尋中…</p>}
        {state.kind === "error" && (
          <p>無法載入搜尋資料，請確認網路連線後再輸入一次。</p>
        )}
        {state.kind === "done" && (
          <>
            <p>
              {state.hits.length
                ? `找到 ${state.hits.length} 筆含有這些字的消息或文獻`
                : meaning === "pending" || evidence.length || forum.length
                  ? "沒有含有這些字的消息或文獻"
                  : "找不到符合的消息或文獻"}
            </p>
            <ul>
              {shown.map((hit) => {
                // Same check as the meaning-search hits (#432): only a plain same-site path becomes a link.
                const href = safeSitePath(hit.path);
                return (
                  <li key={hit.path}>
                    {href ? <Link href={href}>{hit.title}</Link> : hit.title}
                    <span>{hit.meta}</span>
                  </li>
                );
              })}
            </ul>
          </>
        )}
        {meaning === "pending" && state.kind !== "idle" && (
          <p className="search-results__note">正在找意思相近的內容…</p>
        )}
        {evidence.length > 0 && (
          <>
            <h3 className="search-results__group">意思相近</h3>
            <Hits hits={evidence} label="意思相近" />
          </>
        )}
        {forum.length > 0 && (
          <>
            <h3 className="search-results__group">論壇討論</h3>
            <p className="search-results__note">
              會員的個人意見，不是本站的證據整理。
            </p>
            <Hits hits={forum} label="論壇討論" />
          </>
        )}
      </div>
    </>
  );
}
