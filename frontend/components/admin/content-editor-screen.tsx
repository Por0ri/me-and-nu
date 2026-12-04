"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import type { Session } from "@/lib/api";
import { adminQueryString, parseAdminQuery } from "@/lib/admin-content";
import { contentEditorFailure, loadContentEditorSeed, type ContentEditorSeed } from "@/lib/admin-content-editor";
import { AdminStatus } from "./admin-status";
import { ContentForm } from "./content-form";
import { useAdminRead } from "./use-admin-read";
import styles from "./admin.module.css";

export function ContentEditorScreen({ contentId }: { contentId?: number }) {
  const params = useSearchParams();
  let query = "";
  try { query = `?${adminQueryString(parseAdminQuery(params))}`; } catch { /* Fixed local return path. */ }
  const back = contentId ? `/admin/contents/${contentId}${query}` : `/admin/contents${query}`;
  const [seed, setSeed] = useState<ContentEditorSeed | null>(null);
  const read = useCallback((signal: AbortSignal, session: Session) =>
    loadContentEditorSeed(contentId, session, signal, actorUserId => {
      // Clear the previous account's input even if this account's GET later fails.
      setSeed(current => current?.actorUserId === actorUserId ? current : null);
    }), [contentId]);
  const { state, retry } = useAdminRead(contentId ? `edit-${contentId}` : "create", read, contentEditorFailure);
  const rechecking = useRef(false);
  const revoked = state.status === "login-required" || state.status === "forbidden" || state.status === "not-found";
  useEffect(() => {
    if (state.status !== "loading") rechecking.current = false;
    if (revoked) setSeed(null);
    else if (state.status === "ready") setSeed(current => current?.identity === state.data.identity ? current : state.data);
  }, [state, revoked]);
  // Never render an old account/grant's form while waiting for the effect above.
  const visibleSeed = state.status === "ready" && seed?.identity !== state.data.identity ? state.data : seed;
  const recheck = () => {
    if (state.status !== "ready" || rechecking.current) return;
    rechecking.current = true;
    retry();
  };
  return <>
    <a className={styles.backLink} href={back}>{contentId ? "← 콘텐츠 상세" : "← 콘텐츠 목록"}</a>
    <div className={styles.heading}><h1>{contentId ? "콘텐츠 수정" : "콘텐츠 등록"}</h1><p>제목, 요약, 본문과 출처를 입력하세요.</p></div>
    <section className={styles.panel} data-admin-editor={state.status}>
      {state.status !== "ready" && <AdminStatus state={state} retry={retry} />}
      {visibleSeed && !revoked && <div hidden={state.status !== "ready"}>
        <ContentForm key={visibleSeed.identity} detail={visibleSeed.detail} active={state.status === "ready"}
          latestDetail={state.status === "ready" ? state.data.detail : undefined} onRecheck={recheck} />
      </div>}
    </section>
  </>;
}
