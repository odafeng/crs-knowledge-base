"use client";

// The home page's natural-language search (H3 #125): one question in, the closest papers, news and treatment
// summaries out, and for verified members the closest forum threads in their own list (H8 #130). Pages that contain
// the words typed are listed first (H14 #367), so a trial or drug name still finds its page. Searches on submit, not
// on every keystroke, because each query is a paid embedding.
import Link from "next/link";
import { useState } from "react";
import { useAccount } from "@/components/account";
import { Icon } from "@/components/reading";
import { KEYWORD_SHOWN, keywordHits, related } from "@/lib/hybrid";
import { safeSitePath } from "@/lib/safe-href";
import type { SearchEntry } from "@/lib/search";
import {
  KIND_LABEL,
  grouped,
  semanticSearch,
  type SemanticHit,
  type SemanticOutcome,
} from "@/lib/semantic";

export function Hits({ hits, label }: { hits: SemanticHit[]; label: string }) {
  return (
    <ol aria-label={label}>
      {hits.map((hit) => {
        // The path comes from the API; one that is not a plain site path is shown as text, not linked.
        const href = safeSitePath(hit.path);
        return (
          <li key={`${hit.kind}:${hit.path}:${hit.title}`}>
            <span className="ask-site__kind">{KIND_LABEL[hit.kind]}</span>
            {href ? (
              <Link href={href}>{hit.title}</Link>
            ) : (
              <span>{hit.title}</span>
            )}
            <p>{hit.snippet}</p>
          </li>
        );
      })}
    </ol>
  );
}

export function AskSite() {
  const account = useAccount();
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [found, setFound] = useState<SearchEntry[]>([]);
  const [outcome, setOutcome] = useState<SemanticOutcome | null>(null);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (query.trim().length < 2) return;
    setBusy(true);
    const token = account.status === "signed-in" ? account.token : undefined;
    const [words, meaning] = await Promise.all([
      keywordHits(query),
      semanticSearch(query, token),
    ]);
    setFound(words.slice(0, KEYWORD_SHOWN));
    setOutcome(meaning);
    setBusy(false);
  }

  return (
    <section className="ask-site" aria-labelledby="ask-site-title">
      <div className="container ask-site__bar">
        <h2 id="ask-site-title">用一句話找證據</h2>
        <div className="ask-site__body">
          <form className="ask-site__form" role="search" onSubmit={submit}>
            <label className="visually-hidden" htmlFor="ask-site-q">
              用一句話描述你的問題
            </label>
            <Icon name="search" />
            <input
              id="ask-site-q"
              type="search"
              maxLength={200}
              placeholder="例：左側 RAS 野生型一線用哪個標靶？"
              autoComplete="off"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <button className="btn btn--primary" type="submit" disabled={busy}>
              {busy ? "搜尋中…" : "搜尋"}
            </button>
          </form>
          <p className="ask-site__note">
            先列出含有這些字的內容，再依語意找出最相關的文獻與治療整理。不產生答案，也不會存下問題。
          </p>
          <div className="ask-site__results" aria-live="polite">
            {outcome && (
              <Results
                found={found}
                hits={outcome.kind === "done" ? outcome.hits : []}
                error={outcome.kind === "error" ? outcome.message : null}
              />
            )}
          </div>
        </div>
      </div>
    </section>
  );
}

function Results({
  found,
  hits,
  error,
}: {
  found: SearchEntry[];
  hits: SemanticHit[];
  error: string | null;
}) {
  const { evidence, forum } = grouped(related(found, hits));
  const heading = found.length > 0 ? "意思相近" : "證據";
  if (found.length === 0 && error) {
    return <p>沒有含有這些字的內容。{error}</p>;
  }
  if (found.length === 0 && hits.length === 0) {
    return <p>站上沒有和這個問題夠相關的內容，可以換個說法再試一次。</p>;
  }
  return (
    <>
      {found.length > 0 && (
        <>
          <h3 className="ask-site__group">含有這些字</h3>
          <ol aria-label="含有這些字">
            {found.map((entry) => (
              <li key={entry.path}>
                <Link href={entry.path}>{entry.title}</Link>
                <p>{entry.meta}</p>
              </li>
            ))}
          </ol>
        </>
      )}
      {evidence.length > 0 && (
        <>
          <h3 className="ask-site__group">{heading}</h3>
          <Hits hits={evidence} label={heading} />
        </>
      )}
      {error && <p className="ask-site__note">{error}</p>}
      {forum.length > 0 && (
        <>
          <h3 className="ask-site__group">論壇討論</h3>
          <p className="ask-site__note">會員的個人意見，不是本站的證據整理。</p>
          <Hits hits={forum} label="論壇討論" />
        </>
      )}
    </>
  );
}
