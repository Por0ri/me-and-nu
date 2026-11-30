import type { CarouselLayout } from "@/lib/api";
import type { ContentImage, PublicationMetadata } from "./carousel-data";
import type { RecentSearchStore } from "./recent-search";

// Display models shared by Demo and the authenticated API adapter.
export type HomeSlideModel = {
  id: string;
  order: number;
  image?: ContentImage;
  description: string;
  page?: number;
  role?: string;
  eyebrow?: string;
  titleLines?: readonly string[];
  bodySentences?: readonly string[];
  layout?: CarouselLayout;
  width?: number;
  height?: number;
};

export type HomeCardModel = PublicationMetadata & {
  id: string;
  title: string;
  detailContentId: string;
  topicId?: number;
  saved?: boolean;
  liked?: boolean;
  preference?: import("@/lib/api").Preference | null;
  recommendationId?: number;
  recommendationReason?: string;
  slides: readonly HomeSlideModel[];
};

export type HomeDetailTarget = { postId: string; contentId: string; topicId?: number; recommendationId?: number; recommendationReason?: string };
export type HomeDetailHandler = (target: HomeDetailTarget) => void;

/** Keep source data immutable; display order is explicit rather than inferred from IDs. */
export function orderedHomeSlides(slides: readonly HomeSlideModel[]): HomeSlideModel[] {
  return [...slides].sort((a, b) => a.order - b.order);
}

export type HomeViewModel = {
  origin: "demo" | "service";
  cards: readonly HomeCardModel[];
};

export type HomePageLoader = (options: { signal: AbortSignal }) => Promise<HomeLoadResult>;
export type HomeLoadResult =
  | { status: "ready"; home: HomeViewModel; nextPage?: HomePageLoader }
  | HomeLoadError
  | { status: "unconfigured"; message: string };

export type HomeLoadError = {
  status: "error";
  reason: "unauthorized" | "forbidden" | "scope-changed" | "network" | "invalid-response" | "server";
  message: string;
};

/** Work search: matching works' official names (even without cards) and their cards. */
export type HomeSearchResult = { works: string[]; cards: HomeCardModel[] };
/** A work suggested under the search box while typing, like onboarding Q1. */
export type HomeWorkSuggestion = { id: number; name: string };

export interface HomeDataSource {
  readonly kind: "demo" | "service";
  load(options: { signal: AbortSignal }): Promise<HomeLoadResult>;
  /** Cards about works matching the query (only workId's when a suggestion was picked), shown alone as
   *  the search result. Demo has no search. */
  search?(query: string, options: { signal: AbortSignal; workId?: number }): Promise<HomeSearchResult>;
  /** Up to three works whose name or alias contains the query, with or without cards. */
  suggest?(query: string, options: { signal: AbortSignal }): Promise<HomeWorkSuggestion[]>;
  /** The member's recent searches in this browser. */
  readonly recent?: RecentSearchStore;
}

export type HomeState =
  | { status: "loading" }
  | { status: "ready"; home: HomeViewModel; pagination?: { status: "idle" | "loading" | "error"; message?: string } }
  | { status: "empty" }
  | { status: "error"; message: string; reason?: HomeLoadError["reason"] }
  | { status: "unconfigured"; message: string };

/** 당겨서 새로고침 결과: done = 화면을 바꿈 (새 피드 · 빈 피드 · 계정이 바뀐 오류 안내), failed = 지금 피드 그대로 + 문구, cancelled = 다른 요청이 이어받음 */
export type HomeRefreshResult = { status: "done" } | { status: "failed"; message: string } | { status: "cancelled" };
const REFRESH_FAILED = "새 콘텐츠를 불러오지 못했어요. 잠시 후 다시 당겨 주세요.";
const REFRESH_LATE = "새 콘텐츠 준비가 늦어지고 있어요. 잠시 후 다시 당겨 주세요.";

/** Instance-local request lifecycle. Cancellation also guards sources that ignore abort. */
export function createHomeRequestController(source: HomeDataSource, publish: (state: HomeState) => void, timeoutMs = 15_000) {
  let generation = 0;
  let active: AbortController | null = null;
  let appending = false;
  let state: HomeState = { status: "loading" };
  let nextPage: HomePageLoader | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopRefresh: (() => void) | undefined;   // 기다리던 새로고침을 바로 끝냄 (시간 초과 · 다른 요청이 이어받음): 답 없는 소스에도 안 멈추게
  const update = (next: HomeState) => { state = next; publish(next); };
  // 같은 글은 한 번만, 받은 순서 그대로 (순서는 서버 추천이 정함)
  function merged(previous: readonly HomeCardModel[], incoming: readonly HomeCardModel[]): HomeCardModel[] {
    const cards = [...previous];
    const ids = new Set(cards.map(card => `${card.topicId}:${card.id}`));
    for (const card of incoming) {
      const key = `${card.topicId}:${card.id}`;
      if (!ids.has(key)) { ids.add(key); cards.push(card); }
    }
    return cards;
  }
  function show(cards: HomeCardModel[], next: HomePageLoader | undefined) {
    nextPage = next;
    update(cards.length || nextPage ? { status: "ready", home: { origin: source.kind, cards },
      ...(nextPage ? { pagination: { status: "idle" as const } } : {}) } : { status: "empty" });
  }
  function cancel() {
    generation++;
    clearTimeout(timer);
    active?.abort(); active = null; appending = false;
    stopRefresh?.(); stopRefresh = undefined;
  }
  async function requestPage(load: HomePageLoader, previous?: HomeViewModel): Promise<void> {
    cancel();
    const request = generation;
    const controller = new AbortController();
    active = controller; appending = !!previous;
    if (!previous) nextPage = undefined;
    update(previous ? { status: "ready", home: previous, pagination: { status: "loading" } } : { status: "loading" });
    function fail(error: HomeLoadError) {
      // Old-account or old-Topic cards must not survive an ownership failure.
      if (previous && !["unauthorized", "forbidden", "scope-changed"].includes(error.reason)) {
        update({ status: "ready", home: previous, pagination: { status: "error", message: error.message } });
      } else { nextPage = undefined; update(error); }
    }
    timer = setTimeout(() => {
      if (request !== generation || controller.signal.aborted) return;
      controller.abort(); active = null; appending = false;
      fail({ status: "error", reason: "network", message: "콘텐츠 준비가 지연되고 있어요. 다시 시도해 주세요." });
    }, timeoutMs);
    try {
      const result = await load({ signal: controller.signal });
      if (request !== generation || controller.signal.aborted) return;
      if (result.status === "error") { fail(result); return; }
      if (result.status !== "ready") { nextPage = undefined; update(result); return; }
      if (result.home.origin !== source.kind) throw new Error("Home source origin mismatch.");
      show(merged(previous?.cards ?? [], result.home.cards), result.nextPage);
    } catch {
      if (request === generation && !controller.signal.aborted) {
        fail({ status: "error", reason: "network", message: "콘텐츠를 불러오지 못했어요. 다시 시도해 주세요." });
      }
    } finally {
      if (active === controller) { clearTimeout(timer); active = null; appending = false; }
    }
  }
  /** 당겨서 새로고침 (11/30 베타 피드백 "맨 위로 올렸을 때 새로고침"): 지금 카드를 띄워 둔 채 첫 쪽부터 다시 받아 통째로 바꾼다.
   *  서버는 첫 쪽을 새로 받을 때마다 오늘 본 카드를 맨 뒤로 보내서 위에 새 카드가 온다. 받는 동안 로딩 화면을 띄우지 않고,
   *  실패하면 지금 피드 (이어 받던 다음 쪽 포함) 를 그대로 두고 문구를 돌려준다. 계정 · 권한 · 관심사가 바뀐 실패는 처음 불러오기처럼 카드를 지운다 */
  async function refreshPage(): Promise<HomeRefreshResult> {
    if (state.status !== "ready") { await requestPage(options => source.load(options)); return { status: "done" }; }
    const shown = state.home;
    cancel();
    const request = generation;
    const controller = new AbortController();
    active = controller;
    const keep = (message: string): HomeRefreshResult => {
      update(nextPage ? { status: "ready", home: shown, pagination: { status: "idle" } } : { status: "ready", home: shown });
      return { status: "failed", message };
    };
    const stopped = new Promise<null>(resolve => { stopRefresh = () => resolve(null); });
    timer = setTimeout(() => {
      if (request !== generation) return;
      controller.abort(); stopRefresh?.(); stopRefresh = undefined;
    }, timeoutMs);
    try {
      const result = await Promise.race([source.load({ signal: controller.signal }), stopped]);
      if (request !== generation) return { status: "cancelled" };
      if (result === null) return keep(REFRESH_LATE);
      if (result.status === "error") {
        // 화면이 오류 안내로 바뀌니 따로 알리지 않음 (done)
        if (["unauthorized", "forbidden", "scope-changed"].includes(result.reason)) { nextPage = undefined; update(result); return { status: "done" }; }
        return keep(REFRESH_FAILED);
      }
      if (result.status !== "ready") { nextPage = undefined; update(result); return { status: "done" }; }
      if (result.home.origin !== source.kind) throw new Error("Home source origin mismatch.");
      show(merged([], result.home.cards), result.nextPage);
      return { status: "done" };
    } catch {
      if (request !== generation) return { status: "cancelled" };
      return keep(controller.signal.aborted ? REFRESH_LATE : REFRESH_FAILED);
    } finally {
      if (active === controller) { clearTimeout(timer); active = null; appending = false; stopRefresh = undefined; }
    }
  }
  return {
    load: () => requestPage(options => source.load(options)),
    refresh: refreshPage,
    async loadMore() {
      if (active || !nextPage || state.status !== "ready") return;
      await requestPage(nextPage, state.home);
    },
    cancelMore() {
      if (!appending) return;
      cancel();
      if (state.status === "ready") update({ ...state, pagination: { status: "idle" } });
    },
    /** 지금 보이는 피드(불러 둔 카드 + 다음 페이지를 받을 함수). TALK 에 다녀오는 동안 기억해 둔다 (home-feed-memory.ts) */
    resumable(): { home: HomeViewModel; nextPage?: HomePageLoader } | null {
      return state.status === "ready" ? { home: state.home, ...(nextPage ? { nextPage } : {}) } : null;
    },
    /** 기억해 둔 피드를 다시 받지 않고 그대로 펼친다. 받던 중이던 다음 페이지는 다시 받을 수 있게 둔다 */
    resume(kept: { home: HomeViewModel; nextPage?: HomePageLoader }) {
      cancel();
      nextPage = kept.nextPage;
      update(kept.nextPage ? { status: "ready", home: kept.home, pagination: { status: "idle" } } : { status: "ready", home: kept.home });
    },
    cancel,
  };
}
