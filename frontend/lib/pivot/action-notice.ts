// 좋아요 · 저장 완료 안내는 2026-12 에 없앴다 (아이콘으로 보임). 남은 건 준비 중 안내.
const transientMessages = new Set([
  "공유 기능은 준비 중이에요. 아직 반영되지 않아요.",
  "AI 콘텐츠 탐색은 준비 중이에요.",
  "AI 질문 기능은 준비 중이에요. 질문을 전송하지 않아요.",
]);

/** Keep progress and errors readable; dismiss completed actions and feature notices. */
export function dismissActionNotice(message: string, dismiss: () => void) {
  if (!transientMessages.has(message)) return;
  const timer = window.setTimeout(dismiss, 2000);
  return () => window.clearTimeout(timer);
}
