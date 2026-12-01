"use client";

import { useCallback, useEffect, useRef, useState, type MutableRefObject } from "react";
import { createHomeRequestController, type HomeCardModel, type HomeDataSource, type HomeDetailHandler, type HomeState, type HomeWorkSuggestion } from "@/lib/pivot/home";
import type { KeptHomeFeed } from "@/lib/pivot/home-feed-memory";
import type { BookmarkControls } from "@/lib/pivot/bookmark-service";
import type { RecentSearch } from "@/lib/pivot/recent-search";
import { ACTIVITY_BOUNDARY_EVENT, ACTIVITY_RESUME_EVENT } from "@/lib/pivot/activity";
import { PivotHomeScreen, type HomeSearchView, type SearchNotice } from "./home-screen";
import { scrollHomeTo } from "./home-scroll";
import { useActivityScope } from "./interaction-context";
import { FeedLoadingScreen } from "./feed-loading-screen";
import styles from "./home.module.css";

const loading: HomeState = { status: "loading" };
// Same pause as onboarding Q1 before asking for works while the user types.
const SUGGEST_DELAY_MS = 250;

export function HomeController({ source, onRestart, onViewDetail, onReady, restoreQuery, onMy, onSaved, onNotifications, bookmarks, skipEntryLoading = false, resume, keeper }: {
  source: HomeDataSource; onRestart?: () => void; onViewDetail?: HomeDetailHandler; onReady?: () => void; restoreQuery?: string;
  onMy?: () => void;
  onSaved?: () => void; onNotifications?: () => void; bookmarks?: BookmarkControls;
  skipEntryLoading?: boolean;
  /** TALK 에 다녀오기 전에 보던 피드 (home-feed-memory.ts): 처음 한 번은 다시 받지 않고 그대로 펼친다 */
  resume?: KeptHomeFeed;
  /** TALK 을 누를 때 지금 피드를 꺼내 갈 수 있게 채워 둔다 */
  keeper?: MutableRefObject<(() => KeptHomeFeed | null) | null>;
}) {
  // 기억해 둔 피드가 있으면 첫 화면부터 그 피드라 로딩 화면이 깜빡이지 않는다
  const [request, setRequest] = useState<{ source: HomeDataSource; state: HomeState }>(() => ({ source, state: resume
    ? { status: "ready", home: resume.home, ...(resume.nextPage ? { pagination: { status: "idle" as const } } : {}) }
    : loading }));
  const resumeFirst = useRef(resume);
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  // Search: focusing the box opens a panel over the dimmed screen (recent searches, or works matching what is
  // typed). Picking a work or pressing Enter shows only the found cards instead of the feed, until closed.
  const [open, setOpen] = useState(false);
  const [found, setFound] = useState<{ source: HomeDataSource; label: string; cards: HomeCardModel[] } | null>(null);
  const [suggested, setSuggested] = useState<{ source: HomeDataSource; query: string; works: HomeWorkSuggestion[] } | null>(null);
  const [recent, setRecent] = useState<{ source: HomeDataSource; entries: RecentSearch[] } | null>(null);
  const [searchNotice, setSearchNotice] = useState<SearchNotice | null>(null);
  const searching = useRef<AbortController | null>(null);
  const feedRequest = useRef<ReturnType<typeof createHomeRequestController> | null>(null);
  // 첫 화면을 다 보여 준 뒤: 당겨서 새로고침으로 첫 카드가 바뀌어도 들어올 때의 로딩 화면 (첫 그림 기다리기) 을 다시 안 띄움.
  // 새로 불러오기 (처음 · '다시 시도') 를 시작할 때만 처음으로 돌림
  const entered = useRef(false);
  const interactions = useActivityScope();
  useEffect(() => {
    entered.current = false;
    const controller = createHomeRequestController(source, (state) => setRequest({ source, state }));
    feedRequest.current = controller;
    // 처음 한 번만 기억해 둔 피드를 쓴다. '다시 시도'(attempt 1부터)는 새로 받는다.
    if (attempt === 0 && resumeFirst.current) controller.resume(resumeFirst.current);
    else void controller.load();
    return () => { controller.cancel(); if (feedRequest.current === controller) feedRequest.current = null; };
  }, [source, attempt]);
  useEffect(() => {
    if (!keeper) return;
    keeper.current = () => feedRequest.current?.resumable() ?? null;
    return () => { keeper.current = null; };
  }, [keeper]);
  useEffect(() => () => searching.current?.abort(), [source]);
  // Recent searches live in this browser only, so read them after mounting.
  useEffect(() => { setRecent({ source, entries: source.recent?.list() ?? [] }); }, [source]);
  // Never flash the previous source's data before the new effect starts.
  const state = request.source === source ? request.state : loading;
  const firstCard = state.status === "ready" ? state.home.cards[0] : undefined;
  const [imageReady, setImageReady] = useState<HomeCardModel>();
  const firstImageReady = useCallback(() => setImageReady(firstCard), [firstCard]);
  const needsImage = !!firstCard?.slides.length;
  const preparing = source.kind === "service" && !skipEntryLoading && !entered.current &&
    (state.status === "loading" || (needsImage && imageReady !== firstCard));
  useEffect(() => { if (restoreQuery !== undefined) setQuery(restoreQuery); }, [restoreQuery]);
  useEffect(() => {
    if (preparing || (state.status !== "ready" && state.status !== "empty")) return;
    entered.current = true;
    onReady?.();
  }, [state.status, preparing, onReady]);
  // 당겨서 새로고침 (11/30 베타 피드백): 보이는 카드의 노출을 마무리해 (BOUNDARY) 먼저 보내야 서버가 방금 본 카드를 뒤로 보냄.
  // 기록을 못 보내도 새로고침은 함. 끝나면 남은 카드 측정을 다시 시작 (RESUME) 하고 맨 위로
  const refresh = useCallback(async (): Promise<string | null> => {
    const controller = feedRequest.current;
    if (!controller) return null;
    window.dispatchEvent(new Event(ACTIVITY_BOUNDARY_EVENT));
    try { await interactions?.activity.flush(); } catch { /* 새로고침은 그대로 */ }
    const result = await controller.refresh();
    window.dispatchEvent(new Event(ACTIVITY_RESUME_EVENT));
    if (result.status === "done") scrollHomeTo(0);
    return result.status === "failed" ? result.message : null;
  }, [interactions]);

  const typed = query.trim();
  useEffect(() => {
    if (!open || !typed || !source.suggest) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      source.suggest!(typed, { signal: controller.signal })
        .then((works) => { if (!controller.signal.aborted) setSuggested({ source, query: typed, works }); })
        .catch(() => { /* suggestions only help typing; Enter still searches */ });
    }, SUGGEST_DELAY_MS);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [open, typed, source]);

  async function run(entry: RecentSearch) {
    const label = entry.label.trim();
    if (!label || !source.search) return;
    feedRequest.current?.cancelMore();
    searching.current?.abort();
    const controller = new AbortController();
    searching.current = controller;
    if (source.recent) setRecent({ source, entries: source.recent.add({ ...entry, label }) });
    setOpen(false);
    setSearchNotice(null);
    try {
      const { cards } = await source.search(label, { signal: controller.signal, workId: entry.workId });
      if (controller.signal.aborted) return;
      setFound({ source, label, cards });
      // Found or not, the result has its own title row with "검색 결과 닫기", so the box starts empty again.
      setQuery("");
      scrollHomeTo(0);
    } catch {
      if (!controller.signal.aborted) setSearchNotice({ message: "검색하지 못했어요.\n잠시 후 다시 시도해 주세요.", id: Date.now() });
    }
  }
  function closeSearch() {
    searching.current?.abort();
    setOpen(false); setQuery(""); setFound(null); setSearchNotice(null);
  }
  const result = found?.source === source ? found : null;
  // Back from the panel over a shown result returns to that result; anywhere else it leaves search for the feed.
  function back() {
    if (open && result) { setOpen(false); setQuery(""); return; }
    closeSearch();
  }
  const store = source.recent;
  const search: HomeSearchView | undefined = source.search ? {
    open,
    result,
    suggestions: suggested?.source === source && suggested.query === typed ? suggested.works : [],
    recent: recent?.source === source ? recent.entries : [],
    onOpen: () => { feedRequest.current?.cancelMore(); setOpen(true); },
    onBack: back,
    onClear: () => { setQuery(""); setOpen(true); },
    onClose: closeSearch,
    onPick: (entry) => void run(entry),
    onRemoveRecent: (entry) => { if (store) setRecent({ source, entries: store.remove(entry) }); },
    onClearRecent: () => { if (store) setRecent({ source, entries: store.clear() }); },
  } : undefined;
  return <>
    <div inert={preparing} aria-hidden={preparing || undefined}>
      <PivotHomeScreen state={state} demo={source.kind === "demo"} query={query} onQueryChange={setQuery} preparing={preparing}
        onFirstImageReady={source.kind === "service" && !skipEntryLoading ? firstImageReady : undefined}
        onSearch={source.search ? (value) => void run({ label: value }) : undefined} search={search}
        searchNotice={searchNotice} onSearchNoticeEnd={() => setSearchNotice(null)}
        onLoadMore={() => { if (!open && !result) void feedRequest.current?.loadMore(); }}
        onRefresh={source.kind === "service" ? refresh : undefined}
        onRetry={() => setAttempt((value) => value + 1)} onRestart={onRestart} onViewDetail={onViewDetail} onMy={onMy} onSaved={onSaved} onNotifications={onNotifications} bookmarks={bookmarks} />
    </div>
    {preparing ? <div className={styles.entryLoading} data-home-entry-loading=""><FeedLoadingScreen /></div> : null}
  </>;
}
