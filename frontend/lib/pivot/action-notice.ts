// 저절로 사라지는 안내. 좋아요 · 저장 완료 안내는 2026-12 에 없앴다 (아이콘으로 보임). 남은 건 선호 반영 · 준비 중 안내.
// 시간은 주제 올리기 임시 저장 토스트 (debate useToast) 와 같은 3.6초: 약 3초 보이고 0.6초 동안 흐려진다 (2026-12-04 디자이너).
// 흐려지는 효과는 home.module.css .pendingNotice[data-timed].
const timedMessages = new Set([
  "콘텐츠 선호를 반영했어요.",
  "공유 기능은 준비 중이에요. 아직 반영되지 않아요.",
  "AI 콘텐츠 탐색은 준비 중이에요.",
  "AI 질문 기능은 준비 중이에요. 질문을 전송하지 않아요.",
  "프로필 사진 변경 기능은 준비 중이에요.",
]);
export const NOTICE_MS = 3600;

export function isTimedNotice(message: string) { return timedMessages.has(message); }

/** Keep progress and errors readable; dismiss completed actions and feature notices. */
export function dismissActionNotice(message: string, dismiss: () => void) {
  if (!timedMessages.has(message)) return;
  const timer = window.setTimeout(dismiss, NOTICE_MS);
  return () => window.clearTimeout(timer);
}

const noticeKeys = new WeakMap<object, number>();
let lastNoticeKey = 0;
/** 안내를 새로 띄울 때마다 (같은 글이어도) 토스트를 새로 그려서, 3.6초 효과가 처음부터 다시 돈다. */
export function noticeKey(notice: object) {
  let key = noticeKeys.get(notice);
  if (key === undefined) { key = ++lastNoticeKey; noticeKeys.set(notice, key); }
  return key;
}
