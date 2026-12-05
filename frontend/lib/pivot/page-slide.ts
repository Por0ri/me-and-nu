/**
 * 화면 넘김 효과 (2026-12 디자이너 슬랙 ④): 더 깊은 화면으로 들어갈 때는 새 화면이 오른쪽에서 밀려 들어오고,
 * 앱 안 뒤로 버튼을 누르면 지금 화면이 오른쪽으로 빠진다. 피그마 프로토타입의 Move in / Move out 과 같아서
 * 아래 화면은 그대로 있다.
 *
 * - 브라우저의 View Transition (document.startViewTransition) 으로 화면 전체 사진 두 장을 움직인다.
 *   고정 하단바 · 머리줄 · AI 마스코트도 사진 안에 있어서 움직이는 동안 자리가 어긋나지 않는다.
 * - 아이폰에서 손가락으로 밀어 뒤로 가기 · 브라우저 뒤로 가기 (popstate) 는 브라우저가 제 효과를 넣어서
 *   여기서는 아무것도 하지 않는다 (두 번 움직이지 않게). 이 함수는 앱 안 버튼에서만 부른다.
 * - 효과를 못 쓰는 브라우저 (iOS 17 이하 등) 와 '동작 줄이기' 를 켠 사람은 효과 없이 바로 넘어간다.
 * - 넘어가는 동안 브라우저는 옛 화면 사진을 보여 주고 requestAnimationFrame 을 돌리지 않는다.
 *   그래서 새 화면이 그려졌는지는 DOM 변화 (MutationObserver) 와 짧은 타이머로 본다.
 */

export type SlideDirection = "forward" | "back";

export const SLIDE_ATTRIBUTE = "data-pivot-slide";
/** 새 화면을 기다리는 가장 긴 시간. 넘으면 그때 화면으로 넘긴다 (상세 글 불러오기 등). */
export const SLIDE_WAIT_MS = 450;
/** 새 화면이 그려진 뒤 React 의 뒤처리 (맨 위로 스크롤 · 포커스 등) 가 끝나도록 조금 더 기다린다. */
const SETTLE_MS = 40;

type Transition = { finished: Promise<unknown>; ready: Promise<unknown>; updateCallbackDone: Promise<unknown>; skipTransition(): void };
type TransitionDocument = Document & { startViewTransition?: (update: () => Promise<void> | void) => Transition };

let running: Transition | null = null;

export function slideMotionAllowed(): boolean {
  if (typeof document === "undefined" || typeof window === "undefined") return false;
  if (typeof (document as TransitionDocument).startViewTransition !== "function") return false;
  return !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
}

/** 화면에 보이는 (display:none 이 아닌) main 요소들 = 지금 보이는 화면. */
function visibleScreens(): Element[] {
  return Array.from(document.querySelectorAll("main")).filter(element => element.getClientRects().length > 0);
}

/** 넘어가기 전에 보이던 화면이 아닌 다른 화면이 보이면 새 화면이 그려진 것. */
function screenChanged(before: readonly Element[]): boolean {
  const now = visibleScreens();
  return now.length > 0 && now.some(element => !before.includes(element));
}

function waitFor(done: () => boolean, timeout: number): Promise<void> {
  return new Promise(resolve => {
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      observer.disconnect(); clearInterval(poll); clearTimeout(timer);
      // 새 화면의 effect (스크롤 · 포커스) 가 돈 뒤에 새 화면 사진을 찍게 한다.
      setTimeout(resolve, SETTLE_MS);
    };
    const check = () => { if (done()) finish(); };
    const observer = new MutationObserver(check);
    observer.observe(document.body, { subtree: true, childList: true, attributes: true });
    // 주소만 바뀌고 DOM 이 늦게 바뀌는 때를 위해 가끔 직접 본다.
    const poll = setInterval(check, 50);
    const timer = setTimeout(finish, timeout);
    check();
  });
}

/** 화면에 보이는지 (자신이나 조상이 display:none · hidden 이 아님). */
export function shown(selector: string): boolean {
  return Array.from(document.querySelectorAll(selector)).some(element => element.getClientRects().length > 0);
}

/**
 * update 로 화면을 바꾸면서 밀기 효과를 준다 (update = pushState · history.back · router.push 같은 이동).
 * settled 를 주면 새 화면이 보인 뒤에도 그 조건까지 기다린다 (예: 상세 글이 다 불러와짐). 오래 걸리면 SLIDE_WAIT_MS 에서 넘긴다.
 * sameScreen: 같은 main 안에서 내용만 바뀌는 화면 (알림함 목록 ↔ 알림 상세) 은 '다른 main' 을 기다리지 않고 settled 만 본다.
 */
export function slideTo(direction: SlideDirection, update: () => void, settled?: () => boolean, { sameScreen = false } = {}): void {
  if (!slideMotionAllowed()) { update(); return; }
  const root = document.documentElement;
  running?.skipTransition();
  const before = visibleScreens();
  root.setAttribute(SLIDE_ATTRIBUTE, direction);
  let updated = false;
  let transition: Transition;
  try {
    transition = (document as TransitionDocument).startViewTransition!(() => {
      updated = true;
      update();
      return waitFor(() => (sameScreen || screenChanged(before)) && (settled?.() ?? true), SLIDE_WAIT_MS);
    });
  } catch {
    root.removeAttribute(SLIDE_ATTRIBUTE);
    if (!updated) update();
    return;
  }
  running = transition;
  // 미는 도중에 사용자가 뒤로 가면 (아이폰 밀어서 뒤로 · 안드로이드 뒤로 · 브라우저 뒤로) 남은 효과는 바로 끝낸다.
  // 들어가기 (forward) 는 update 가 pushState · router.push 뿐이라 popstate 는 늘 사용자가 한 것 → 기다리는 중에도 끝낸다.
  // 뒤로 (back) 는 update 안의 history.back() 도 popstate 를 일으켜서, 새 화면이 다 그려진 뒤 (updateCallbackDone) 부터만 본다
  // (새 화면은 그 popstate 뒤에야 그려지므로, 그려진 뒤에 온 popstate 는 사용자가 한 것).
  let drawn = false;
  const onPop = () => { if (drawn || direction === "forward") transition.skipTransition(); };
  window.addEventListener("popstate", onPop);
  const cleanup = () => {
    window.removeEventListener("popstate", onPop);
    if (running !== transition) return;
    running = null;
    root.removeAttribute(SLIDE_ATTRIBUTE);
  };
  void transition.ready.catch(() => undefined);
  void transition.updateCallbackDone.then(() => { drawn = true; }, () => undefined);
  void transition.finished.catch(() => undefined).finally(cleanup);
}

export const slideForward = (update: () => void, settled?: () => boolean, options?: { sameScreen?: boolean }) => slideTo("forward", update, settled, options);
export const slideBack = (update: () => void, settled?: () => boolean, options?: { sameScreen?: boolean }) => slideTo("back", update, settled, options);
/** 토론 채팅방이 입력창까지 그려졌거나 (열린 방) 결과가 보일 때 (끝난 방). 방이 목록으로 돌려보내면 (투표 중 · 미참여,
 *  debate-room router.replace) 새 목록 (main[data-nav]) 이 붙는 것도 끝으로 봐서 상한까지 멈추지 않는다. */
export const roomShown = () => shown('main[data-composer], section[aria-label="토론 결과"], main[data-nav]');
/** 새로 붙은 MY · SAVE · 내 활동 화면이 아직 불러오는 중이 아닐 때 (알림함은 이 화면들을 내렸다가 돌아오면 다시 붙인다).
 *  HOME · 문의는 해당하지 않아서 바로 참이다. */
export const screenLoaded = () => !shown('main[data-my-state="loading"], main[data-saved-state="loading"], main[data-activity-state="loading"]');
/** 알림함 목록을 다 불러왔을 때 (돌아오면 새로 마운트되며 다시 불러옴). */
export const inboxShown = () => shown('main[data-inbox-state="ready"]');
/** 마이페이지 (같은 문서 · 다른 경로 둘 다) 가 다 불러와져 보일 때. */
export const myPageShown = () => shown('main[data-my-state]:not([data-my-state="loading"])');
