"use client";

import { createContext, useContext, useEffect, useLayoutEffect, useRef, useSyncExternalStore, type ReactNode, type RefObject } from "react";
import { ACTIVITY_BOUNDARY_EVENT, ACTIVITY_RESUME_EVENT, EXPOSURE_THRESHOLDS, createCardExposure, createExposure, createCarouselMeasurement, exposureLevel, type ActivityQueue } from "@/lib/pivot/activity";
import type { ReactionControls } from "@/lib/pivot/reaction-service";
import type { HomeDetailTarget } from "@/lib/pivot/home";

export type InteractionScope = { activity: ActivityQueue; reactions: ReactionControls };
const InteractionContext = createContext<InteractionScope | null>(null);
export const InteractionViewContext = createContext("home");
const noSubscribe = () => () => {};
const noSnapshot = () => 0;
export function InteractionProvider({ scope, children }: { scope: InteractionScope; children: ReactNode }) {
  useLayoutEffect(() => {
    scope.activity.start();
    const flush = () => { void scope.activity.flush(document.visibilityState === "hidden"); };
    window.addEventListener("online", flush);
    const leaving = () => queueMicrotask(flush);
    window.addEventListener("pagehide", leaving);
    // Exposure handlers finish first, then flush their queued measurements.
    const hidden = () => { if (document.visibilityState === "hidden") queueMicrotask(flush); };
    document.addEventListener("visibilitychange", hidden);
    return () => {
      window.removeEventListener("online", flush); window.removeEventListener("pagehide", leaving);
      document.removeEventListener("visibilitychange", hidden);
      // 앱 안에서 홈을 떠나면(TALK·프로필 수정 등) React 는 이 정리를 아래 노출·읽기 측정 훅의 정리보다 먼저 돌린다.
      // 그대로 닫으면 지금 보던 카드의 노출·읽던 글의 읽은 시간이 닫힌 바구니로 가서 버려지므로,
      // 측정을 먼저 마무리시켜(BOUNDARY) 바구니에 넣고, 남은 기록을 보낸 뒤 닫는다(leave). 계정이 바뀐 경우엔 leave 가 버린다.
      window.dispatchEvent(new Event(ACTIVITY_BOUNDARY_EVENT));
      scope.activity.leave(); scope.reactions.clear();
    };
  }, [scope]);
  return <InteractionContext.Provider value={scope}>{children}</InteractionContext.Provider>;
}
export function useInteractions() {
  const scope = useContext(InteractionContext);
  useSyncExternalStore(scope?.reactions.subscribe ?? noSubscribe, scope?.reactions.getSnapshot ?? noSnapshot, noSnapshot);
  return scope;
}
/** 기록 바구니만 (반응이 바뀌어도 다시 그리지 않음). 홈 당겨서 새로고침이 남은 기록을 먼저 보낼 때 씀 */
export function useActivityScope() {
  return useContext(InteractionContext);
}
function foreground(element: HTMLElement) { return document.visibilityState !== "hidden" && !element.closest("[hidden]"); }

/** impressions=false: search results. A searched card left unopened is interest, not a skip, so only
 *  its slide swipes are recorded (opens and reactions are recorded elsewhere as usual). */
export function useHomeExposure(ref: RefObject<HTMLElement | null>, target: HomeDetailTarget, demo: boolean, impressions = true) {
  const scope = useContext(InteractionContext), view = useContext(InteractionViewContext);
  const { postId, contentId, topicId, recommendationId, recommendationReason } = target;
  const carousel = useRef(createCarouselMeasurement());
  useEffect(() => {
    const element = ref.current;
    if (demo || !scope || !element || view !== "home") return;
    const target = { postId, contentId, topicId, recommendationId, recommendationReason };
    scope.activity.remember(target);
    const exposure = createCardExposure();
    let inView = false, inFocus = false;
    function finish() {
      const value = exposure.finish();
      // focusMs: 카드가 80% 이상 보인 시간. 0 이어도 늘 보낸다 (모델은 있으면 이걸로, 없으면 visibleMs 로 '봤다' 3초를 센다)
      if (impressions && value.visibleMs >= 1000) scope!.activity.record(target, "impression", { surface: "home_feed", viewMode: "card", visibleMs: value.visibleMs, focusMs: value.focusMs });
    }
    function update() {
      const shown = foreground(element!), visible = inView && shown;
      if (!visible) finish();
      exposure.set(visible, inFocus && shown);
    }
    const observer = typeof IntersectionObserver === "undefined" ? null : new IntersectionObserver(entries => {
      // A tall card can exceed the viewport; measure against the smaller of the card and the viewport.
      // Several crossings can arrive together while scrolling fast: the last entry is the current state.
      const entry = entries[entries.length - 1];
      ({ inView, inFocus } = exposureLevel(entry?.intersectionRect.height ?? 0, entry?.boundingClientRect.height ?? 0, window.innerHeight, !!entry?.isIntersecting));
      update();
    }, { threshold: EXPOSURE_THRESHOLDS });
    observer?.observe(element);
    const pointer = () => carousel.current.interact();
    const wheel = (event: WheelEvent) => { if (Math.abs(event.deltaX) > Math.abs(event.deltaY)) pointer(); };
    const keyboard = (event: KeyboardEvent) => { if (["ArrowLeft", "ArrowRight", "Home", "End", "Enter", " "].includes(event.key)) pointer(); };
    element.addEventListener("pointerdown", pointer, { passive: true });
    element.addEventListener("wheel", wheel, { passive: true });
    element.addEventListener("keydown", keyboard);
    document.addEventListener("visibilitychange", update);
    window.addEventListener("pagehide", finish);
    window.addEventListener(ACTIVITY_BOUNDARY_EVENT, finish);
    window.addEventListener(ACTIVITY_RESUME_EVENT, update);
    return () => { window.removeEventListener(ACTIVITY_RESUME_EVENT, update); element.removeEventListener("pointerdown", pointer); element.removeEventListener("wheel", wheel); element.removeEventListener("keydown", keyboard); observer?.disconnect(); document.removeEventListener("visibilitychange", update); window.removeEventListener("pagehide", finish); window.removeEventListener(ACTIVITY_BOUNDARY_EVENT, finish); finish(); };
  }, [scope, view, ref, demo, impressions, postId, contentId, topicId, recommendationId, recommendationReason]);
  return (index: number, count: number) => {
    const moved = carousel.current.move(index, count);
    if (moved && !demo && view === "home" && ref.current && foreground(ref.current))
      scope?.activity.record(target, "card_swipe", { surface: "home_feed", viewMode: "card", cardIndex: index + 1, cardCount: count });
  };
}

/** Detail measures reading time and, like Home, the user's own swipes on its cover carousel (surface=detail). */
export function useDetailExposure(ref: RefObject<HTMLElement | null>, target: HomeDetailTarget | null, bodyChars: number, demo: boolean) {
  const scope = useContext(InteractionContext), view = useContext(InteractionViewContext);
  const postId = target?.postId, contentId = target?.contentId, topicId = target?.topicId;
  const carousel = useRef(createCarouselMeasurement());
  useEffect(() => {
    const element = ref.current;
    if (demo || !scope || !element || view !== "detail" || !postId || !contentId) return;
    carousel.current = createCarouselMeasurement();   // each post starts at its cover
    const target = { postId, contentId, topicId }, exposure = createExposure();
    function scroll() {
      if (!foreground(element!)) return;
      const bounds = element!.getBoundingClientRect();
      exposure.scroll(bounds.height > 0 ? (window.innerHeight - bounds.top) / bounds.height * 100 : 0);
    }
    function finish() {
      const value = exposure.finish();
      if (value.duration > 0) scope!.activity.record(target, "open", { surface: "detail", activeMs: value.duration, scrollPct: value.scrollPct, bodyChars: Math.min(1000000, bodyChars) });
    }
    function visible() { if (!foreground(element!)) finish(); else { exposure.setVisible(true); scroll(); } }
    // Same rule as Home: only a move shortly after the user's own input counts as a swipe.
    const pointer = () => carousel.current.interact();
    const wheel = (event: WheelEvent) => { if (Math.abs(event.deltaX) > Math.abs(event.deltaY)) pointer(); };
    const keyboard = (event: KeyboardEvent) => { if (["ArrowLeft", "ArrowRight", "Home", "End", "Enter", " "].includes(event.key)) pointer(); };
    visible();
    element.addEventListener("pointerdown", pointer, { passive: true });
    element.addEventListener("wheel", wheel, { passive: true });
    element.addEventListener("keydown", keyboard);
    window.addEventListener("scroll", scroll, { passive: true });
    window.addEventListener("resize", scroll);
    document.addEventListener("visibilitychange", visible);
    window.addEventListener("pagehide", finish);
    window.addEventListener(ACTIVITY_BOUNDARY_EVENT, finish);
    window.addEventListener(ACTIVITY_RESUME_EVENT, visible);
    return () => { window.removeEventListener(ACTIVITY_RESUME_EVENT, visible); element.removeEventListener("pointerdown", pointer); element.removeEventListener("wheel", wheel); element.removeEventListener("keydown", keyboard); window.removeEventListener("scroll", scroll); window.removeEventListener("resize", scroll); document.removeEventListener("visibilitychange", visible); window.removeEventListener("pagehide", finish); window.removeEventListener(ACTIVITY_BOUNDARY_EVENT, finish); finish(); };
  }, [scope, view, ref, demo, postId, contentId, topicId, bodyChars]);
  return (index: number, count: number) => {
    const moved = carousel.current.move(index, count);
    if (moved && !demo && view === "detail" && postId && contentId && ref.current && foreground(ref.current))
      scope?.activity.record({ postId, contentId, topicId }, "card_swipe", { surface: "detail", cardIndex: index + 1, cardCount: count });
  };
}
