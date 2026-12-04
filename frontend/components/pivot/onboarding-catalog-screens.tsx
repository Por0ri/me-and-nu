"use client";
import { useEffect, useRef, useState, type Dispatch, type ReactNode } from "react";
import { ApiError } from "@/lib/api";
import { useDragScroll } from "@/lib/pivot/drag-scroll";
import { type OnboardingCatalog } from "@/lib/pivot/onboarding-catalog";
import { MAX_PREFERENCE_TAGS_PER_KIND, selectedPreferenceCount, canAdvance, selectionKey, type OnboardingAction, type OnboardingState, type OnboardingWork } from "@/lib/pivot/onboarding";
import { PivotFrame, PrimaryButton } from "./pivot-ui";
import { HomeHeader } from "./home-screen";
import { HintToggle } from "./taste-hints";
import homeStyles from "./home.module.css";
import styles from "./onboarding.module.css";

/** Explicit opt-in for MY questions; signup and result screens keep their existing chrome. */
export type MyQuestionHeaderProps = { onNotifications: () => void };
export function MyQuestionHeader({ onNotifications }: MyQuestionHeaderProps) {
  return <div className={styles.myHeader} data-my-question-header="">
    <HomeHeader title="내 피드 취향 조정하기" showTitle showMascot={false} onNotifications={onNotifications} />
  </div>;
}

export function QuestionProgress({ step, onBack, busy }: { step: 1 | 2 | 3; onBack: () => void; busy: boolean }) {
  return <nav className={styles.navigation} aria-label="온보딩 화면 탐색">
    <button type="button" className={homeStyles.headerBack} aria-label="이전 단계" onClick={onBack} disabled={busy}>
      <span><img src="/pivot/detail/back.svg" alt="" width={24} height={24} /></span>
    </button>
    <div className={styles.progress} role="progressbar" aria-label="기본 질문 진행 상태" aria-valuemin={0} aria-valuemax={3} aria-valuenow={step}>
      <i style={{ width: `${(step / 3) * 100}%` }} />
    </div><span aria-hidden="true">{step}/3</span>
  </nav>;
}
/** Another flow's words for a question (My Page taste edit): its heading, description and a box above them. */
export type QuestionCopy = { heading?: string; description?: ReactNode; hint?: ReactNode };
/** Only the My Page taste edit passes copy; its Q1~Q3 follow the taste edit mock (onboarding.module.css .tasteEdit). */
export function questionFrameClass(copy?: QuestionCopy) {
  return copy ? `${styles.frame} ${styles.tasteEdit}` : styles.frame;
}
type Props = { state: OnboardingState; dispatch: Dispatch<OnboardingAction>; catalog: OnboardingCatalog; onBack: () => void; onNext: () => void; busy: boolean; chrome?: boolean; demo: boolean; message?: string; copy?: QuestionCopy; myHeader?: MyQuestionHeaderProps };
/** Search results show three at a time and 작품 더보기 adds three (2026-11 design feedback: the list was too long).
 * Pages still load 20 at a time; the next page is asked for only when the loaded ones run out. */
export const RESULTS_STEP = 3;
const errorMessage = (error: unknown) => error instanceof ApiError && error.status === 401 ? "로그인이 만료됐어요. 다시 로그인해 주세요."
  : error instanceof ApiError && error.code === "CSRF_INVALID" ? "로그인 확인 정보가 바뀌었어요. 다시 시도해 주세요."
  : "목록을 불러오지 못했어요. 연결을 확인하고 다시 시도해 주세요.";

export function WorksQuestion({ state, dispatch, catalog, onBack, onNext, busy, chrome = false, demo, message, copy, myHeader }: Props) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<OnboardingWork[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [shown, setShown] = useState(RESULTS_STEP);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [topicError, setTopicError] = useState("");
  const [topicReady, setTopicReady] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [topicAttempt, setTopicAttempt] = useState(0);
  const searchInput = useRef<HTMLInputElement>(null);
  const request = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const dragScroll = useDragScroll<HTMLUListElement>();
  useEffect(() => {
    let live = true; setTopicReady(false); setTopicError("");
    catalog.resolveTopic().then(topicId => { if (live) { dispatch({ type: "set-topic", topicId }); setTopicReady(true); } })
      .catch(reason => { if (live) setTopicError(errorMessage(reason)); });
    return () => { live = false; };
  }, [catalog, dispatch, topicAttempt]);
  useEffect(() => {
    const token = ++request.current;
    controller.current?.abort();
    const abort = new AbortController(); controller.current = abort;
    setError(""); setItems([]); setCursor(null); setShown(RESULTS_STEP);
    if (!topicReady || state.topicId === null || (!query.trim() && !demo)) { setLoading(false); return () => abort.abort(); }
    setLoading(true);
    const timer = setTimeout(() => {
      catalog.search(state.topicId!, query, undefined, abort.signal).then(page => {
        if (request.current !== token || abort.signal.aborted) return;
        setItems(page.items); setCursor(page.nextCursor); setLoading(false);
      }).catch(reason => { if (request.current === token && !abort.signal.aborted) { setError(errorMessage(reason)); setLoading(false); } });
    }, demo ? 0 : 250);
    return () => { clearTimeout(timer); abort.abort(); };
  }, [catalog, state.topicId, topicReady, query, attempt, demo]);
  async function more() {
    if (!cursor || loading || !state.topicId) return;
    const token = ++request.current;
    controller.current?.abort(); const abort = new AbortController(); controller.current = abort;
    setLoading(true); setError("");
    try {
      const page = await catalog.search(state.topicId, query, cursor, abort.signal);
      if (request.current !== token || abort.signal.aborted) return;
      setItems(previous => [...previous, ...page.items.filter(work => !previous.some(old => old.entityId === work.entityId))]);
      setCursor(page.nextCursor);
    } catch (reason) { if (request.current === token && !abort.signal.aborted) setError(errorMessage(reason)); }
    finally { if (request.current === token && !abort.signal.aborted) setLoading(false); }
  }
  function showMore() {
    const next = shown + RESULTS_STEP;
    setShown(next);
    if (next >= items.length && cursor) void more();
  }
  useEffect(() => () => { ++request.current; controller.current?.abort(); }, []);
  function toggle(work: OnboardingWork) { dispatch({ type: "toggle-work", work }); }
  function search(value: string) { ++request.current; controller.current?.abort(); setQuery(value); }
  return <PivotFrame decorated={false} chrome={chrome} className={questionFrameClass(copy)}>
    <QuestionTop>
      {myHeader ? <MyQuestionHeader {...myHeader} /> : null}
      <QuestionProgress step={1} onBack={onBack} busy={busy} />
      <div className={copy ? `${styles.questionBody} ${styles.compactTop}` : styles.questionBody}>
        <h1 id="question-heading" tabIndex={-1}><span>Q1.</span>{copy?.heading ?? "요즘 가장 관심 있는 작품은 무엇인가요?"}</h1>
        <p className={styles.questionDescription}>{copy?.description ?? "좋아하는 작품을 1개 이상 5개 이하 선택해 주세요"}</p>
      </div>
    </QuestionTop>
    <section className={styles.questionChoices} aria-labelledby="question-heading">
      <div className={styles.hintSlot}>{copy?.hint}</div>
      {message && <p className={styles.catalogError} role="alert">{message}</p>}
      {demo && <p className={styles.catalogNotice}>미리보기용 가상 작품이에요.</p>}
      <label className={styles.srOnly} htmlFor="onboarding-work-search">작품 검색</label>
      <div className={styles.searchBox}>
        {/* 돋보기 · 지우기 · 칩 X · 체크 그림은 시안 그대로 (1748:8970 · 1748:8990 · 1748:9019) */}
        <svg className={styles.searchIcon} viewBox="0 0 17 17" width="17" height="17" aria-hidden="true"><path d="M14.8751 14.8751L11.8009 11.8009M13.4583 7.79167C13.4583 10.9213 10.9213 13.4583 7.79167 13.4583C4.66205 13.4583 2.125 10.9213 2.125 7.79167C2.125 4.66205 4.66205 2.125 7.79167 2.125C10.9213 2.125 13.4583 4.66205 13.4583 7.79167Z" fill="none" stroke="currentColor" strokeLinecap="round" /></svg>
        <input ref={searchInput} id="onboarding-work-search" className={styles.workSearch} type="search" value={query} maxLength={200} placeholder={demo ? "별빛, 구름으로 검색해보세요" : "작품명을 검색해보세요"}
          onChange={event => search(event.target.value)} disabled={busy || !topicReady} autoComplete="off" />
        {query && <button type="button" className={styles.searchClear} aria-label="검색어 지우기" onClick={() => { search(""); searchInput.current?.focus(); }} disabled={busy}>
          <svg viewBox="0 0 18 18" width="18" height="18" aria-hidden="true"><circle cx="9" cy="9" r="9" fill="currentColor" /><path d="M12 6 6 12M6 6l6 6" stroke="#fff" strokeWidth="1.4" strokeLinecap="round" /></svg>
        </button>}
      </div>
      <span className={styles.srOnly} aria-live="polite">{`선택한 작품 ${state.favoriteWorks.length}/5`}</span>
      <ul className={styles.selectedWorks} aria-label="선택한 작품" {...dragScroll}>
        {state.favoriteWorks.map(work => <li key={work.entityId}><span>{work.name}</span><button type="button" aria-label={`${work.name} 선택 해제`} onClick={() => toggle(work)} disabled={busy}>
          <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M7.48492 6.0003L10.4548 8.97015L8.96985 10.4551L6 7.48523L3.03015 10.4551L1.54523 8.97015L4.51508 6.0003L1.54523 3.03046L3.03015 1.54553L6 4.51538L8.96985 1.54553L10.4548 3.03046L7.48492 6.0003Z" fill="currentColor" /></svg>
        </button></li>)}
      </ul>
      {state.favoriteWorks.length === 5 && <p className={styles.catalogNotice}>5개를 모두 골랐어요.</p>}
      {topicError ? <div role="alert" className={styles.catalogError}>{topicError}<button type="button" onClick={() => setTopicAttempt(value => value + 1)}>다시 시도</button></div>
        : !topicReady ? <p className={styles.catalogNotice} role="status">작품 검색을 준비하고 있어요…</p>
        : <>
          {error && <div role="alert" className={styles.catalogError}>{error}<button type="button" onClick={() => { if (cursor && items.length) void more(); else setAttempt(value => value + 1); }}>다시 시도</button></div>}
          {items.length > 0 && <p className={styles.resultsLabel} aria-hidden="true">검색 결과</p>}
          <ul className={styles.workResults} aria-label="작품 검색 결과" aria-busy={loading}>
            {items.slice(0, shown).map(work => {
              const selected = state.favoriteWorks.some(item => item.entityId === work.entityId);
              return <li key={work.entityId}><button type="button" className={`${styles.workChoice} ${selected ? styles.selected : ""}`} aria-pressed={selected}
                disabled={busy || !work.selectable || (!selected && state.favoriteWorks.length >= 5)} onClick={() => toggle(work)}>
                <span className={styles.workName}>{work.name}{!work.selectable && <small>장르·소재 준비 중</small>}</span>
                <span className={`${styles.workCheck} ${selected ? styles.workChecked : ""}`} aria-hidden="true">
                  {selected && <svg viewBox="1 1 14 14" width="14" height="14"><path d="M6.66667 10.9332L4 8.2665L4.93333 7.33317L6.66667 9.0665L11.0667 4.6665L12 5.59984L6.66667 10.9332Z" fill="currentColor" /></svg>}
                </span>
              </button></li>;
            })}
          </ul>
          {loading && <p className={styles.catalogNotice} role="status">작품을 찾고 있어요…</p>}
          {!loading && !error && (query.trim() || demo) && items.length === 0 && <p className={styles.catalogNotice} role="status">검색 결과가 없어요. 다른 제목이나 별칭으로 찾아보세요.</p>}
          {(shown < items.length || cursor) && !error && <button className={styles.moreWorks} type="button" disabled={busy || loading} onClick={showMore}>작품 더보기</button>}
        </>}
    </section>
    {/* The design shows just "다음"; the spoken name stays the same so existing checks still find it. */}
    <div className={styles.actions}><PrimaryButton aria-label="선택한 작품으로 다음" disabled={busy || !topicReady || !canAdvance(state)} onClick={onNext}>다음</PrimaryButton></div>
  </PivotFrame>;
}

/** Q2 chip order from the 2026-11 design: wrapping naturally it gives 5·5·5·1 genres and 6·5·4·4 themes on a
 * 375px screen (칩 사이 7px, 시안 3040:27426). The server sends model/catalog order (most common first); codes the design does not list follow. */
const DESIGN_CHIP_ORDER: Record<string, readonly string[]> = {
  genre: ["comedy", "action", "drama", "romance", "sci_fi", "fantasy", "slice_of_life", "adventure", "supernatural", "mecha",
    "mystery", "psychological", "sports", "horror", "music", "thriller"],
  theme: ["school", "tragedy", "magic", "coming_of_age", "swordplay", "super_power", "harem", "gore", "isekai", "revenge",
    "war", "time_manipulation", "crime", "iyashikei", "post_apocalyptic", "survival", "martial_arts", "dungeon", "virtual_world"],
};
export function designChipOrder<T extends { kind: string; code: string }>(tags: T[]): T[] {
  const place = (tag: T) => { const at = DESIGN_CHIP_ORDER[tag.kind]?.indexOf(tag.code) ?? -1; return at < 0 ? Number.MAX_SAFE_INTEGER : at; };
  return tags.map((tag, at) => ({ tag, at })).sort((a, b) => place(a.tag) - place(b.tag) || a.at - b.at).map(item => item.tag);
}

/** What stays on screen while Q2/Q3's choices scroll (2026-11 design): the My Page bar, the progress, a hint box
 * and the question down to its description. */
export function QuestionTop({ children }: { children: ReactNode }) {
  return <div className={styles.questionTop} data-question-top="">{children}</div>;
}

/** The chips of one kind the chosen works carry, most shared first (catalogue order on ties), for the box
 * "선택한 작품에서 이런 취향을 발견했어요!" above Q2. */
export function discoveredTags<T extends { kind: string; sourceEntityIds: number[] }>(options: T[], kind: string, limit = 3): T[] {
  return options.filter(tag => tag.kind === kind && tag.sourceEntityIds.length > 0)
    .sort((a, b) => b.sourceEntityIds.length - a.sourceEntityIds.length).slice(0, limit);
}

export function TagsQuestion({ state, dispatch, catalog, onBack, onNext, busy, chrome = false, message, copy, myHeader }: Props) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const ids = state.favoriteWorks.map(work => work.entityId);
  const key = selectionKey(ids);
  useEffect(() => {
    const abort = new AbortController();
    const requestedIds = key.split(",").filter(Boolean).map(Number);
    dispatch({ type: "invalidate-options" }); setLoading(true); setError("");
    if (!state.topicId || !requestedIds.length) { setError("작품을 먼저 선택해 주세요."); setLoading(false); return () => abort.abort(); }
    catalog.options(state.topicId, requestedIds, abort.signal).then(result => {
      if (abort.signal.aborted) return;
      const options = [...result.genres, ...result.themes];
      dispatch({ type: "set-options", topicId: state.topicId!, entityIds: result.entityIds, options }); setLoading(false);
    }).catch(reason => { if (!abort.signal.aborted) { setError(reason instanceof ApiError && reason.status === 422 ? "선택한 작품 정보가 바뀌었어요. 이전 단계에서 작품을 다시 확인해 주세요." : errorMessage(reason)); setLoading(false); } });
    return () => abort.abort();
    // Selection changes within Q2 must not reload candidates or erase choices.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalog, dispatch, state.topicId, key, attempt]);
  // Onboarding only: My Page taste edit brings its own hint box in this place.
  const found = !copy && !loading && !error
    ? (["genre", "theme"] as const).map(kind => [kind, discoveredTags(state.preferenceOptions, kind)] as const).filter(([, tags]) => tags.length > 0) : [];
  return <PivotFrame decorated={false} chrome={chrome} className={questionFrameClass(copy)}>
    <QuestionTop>
      {myHeader ? <MyQuestionHeader {...myHeader} /> : null}
      <QuestionProgress step={2} onBack={onBack} busy={busy} />
      <div className={copy ? `${styles.questionBody} ${styles.compactTop}` : styles.questionBody}>
        <h1 id="question-heading" tabIndex={-1}><span>Q2.</span>{copy?.heading ?? "어떤 장르와 소재를 좋아하나요?"}</h1>
        <p className={styles.questionDescription}>{copy?.description ?? <>장르·소재 각각 최소 1개, 최대 {MAX_PREFERENCE_TAGS_PER_KIND}개 선택해 주세요<br />아래 분석결과를 참고하여 선택해도 좋고,<br />추가로 선택해도 좋아요</>}</p>
      </div>
    </QuestionTop>
    <section className={styles.questionChoices} aria-labelledby="question-heading">
      <div className={styles.hintSlot}>{copy?.hint}{found.length > 0 && <HintToggle label="선택한 작품에서 찾은 장르·소재 취향"
        titles={["선택한 작품에서 발견한 취향 알아보기!", "선택한 작품에서 이런 취향을 발견했어요!"]}>
        <div className={styles.discovered}><dl>{found.map(([kind, tags]) => <div key={kind}><dt>{kind === "genre" ? "장르" : "소재"}</dt><dd><ul>{tags.map(tag => <li key={tag.tagId}>{tag.label}</li>)}</ul></dd></div>)}</dl></div>
      </HintToggle>}</div>
      {message && <p className={styles.catalogError} role="alert">{message}</p>}
      {loading ? <p className={styles.catalogNotice} role="status">장르·소재를 불러오고 있어요…</p> : error ? <div className={styles.catalogError} role="alert">{error}<button type="button" onClick={() => setAttempt(value => value + 1)}>다시 시도</button></div> : <>
        {(["genre", "theme"] as const).map(kind => {
          const tags = designChipOrder(state.preferenceOptions.filter(tag => tag.kind === kind));
          return <fieldset key={kind} className={styles.tagGroup}>
            <legend>{kind === "genre" ? "장르" : "소재"}</legend>
            <div className={styles.tagChips}>{tags.map(tag => <label key={tag.tagId} className={`${styles.tagChip} ${state.preferenceTagIds.includes(tag.tagId) ? styles.selected : ""}`}>
              <input type="checkbox" checked={state.preferenceTagIds.includes(tag.tagId)} onChange={() => dispatch({ type: "toggle-tag", tagId: tag.tagId })} disabled={busy || (!state.preferenceTagIds.includes(tag.tagId) && selectedPreferenceCount(state, kind) >= MAX_PREFERENCE_TAGS_PER_KIND)} />
              <span>{tag.label}</span>
            </label>)}</div>
            {!tags.length && <p className={styles.catalogNotice}>{kind === "genre" ? "장르" : "소재"} 목록을 준비 중이에요. 지금은 다음 단계로 진행할 수 없어요.</p>}
          </fieldset>;
        })}
      </>}
    </section>
    {/* The design shows just "다음"; the spoken name stays the same so existing checks still find it. */}
    <div className={`${styles.actions} ${styles.tagActions}`}><PrimaryButton aria-label="장르·소재 선택 완료" disabled={busy || loading || !!error || !canAdvance(state)} onClick={onNext}>다음</PrimaryButton></div>
  </PivotFrame>;
}
