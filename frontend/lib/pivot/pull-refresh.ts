/** 당겨서 새로고침 (11/30 베타 피드백 "맨 위로 올렸을 때 피드가 새로고침되면 좋겠다"): 맨 위에서 아래로 끈 손가락 거리 →
 *  표시가 내려온 거리 · 놓았을 때 새로고침할지. 화면 조각은 components/pivot/pull-to-refresh.tsx */
export const PULL_REFRESH = {
  /** 손가락이 이만큼 (px) 움직이기 전엔 방향을 안 정함 (카드를 옆으로 넘기는 손짓과 헷갈리지 않게) */
  slop: 8,
  /** 손가락이 움직인 거리의 이 비율만 표시가 내려옴 (끌리는 느낌) */
  resistance: 0.5,
  /** 표시가 이만큼 내려온 뒤 놓으면 새로고침 */
  threshold: 64,
  /** 표시가 내려오는 가장 긴 거리 */
  max: 96,
  /** 새로고침하는 동안 표시가 머무는 높이 */
  hold: 56,
};

export type PullGesture = { startX: number; startY: number; axis: "none" | "pull" | "other" };

/** 손가락을 댈 때. 피드가 맨 위일 때만 당기기 후보 */
export function pullStart(x: number, y: number, atTop: boolean): PullGesture | null {
  return atTop ? { startX: x, startY: y, axis: "none" } : null;
}

/** 손가락이 움직일 때 표시가 내려올 거리 (0 = 당기기 아님). 처음 slop 넘게 움직인 방향이 아래쪽 세로면 당기기,
 *  옆이나 위쪽이면 이번 손짓은 끝날 때까지 당기기가 아님 (axis 를 고쳐 둠) */
export function pullMove(gesture: PullGesture, x: number, y: number): number {
  const dx = x - gesture.startX, dy = y - gesture.startY;
  if (gesture.axis === "none") {
    if (Math.max(Math.abs(dx), Math.abs(dy)) < PULL_REFRESH.slop) return 0;
    gesture.axis = dy > 0 && Math.abs(dy) > Math.abs(dx) ? "pull" : "other";
  }
  if (gesture.axis !== "pull") return 0;
  return Math.max(0, Math.min(PULL_REFRESH.max, (dy - PULL_REFRESH.slop) * PULL_REFRESH.resistance));
}

/** 이 거리에서 놓으면 새로고침하는지 */
export function pullReady(distance: number): boolean {
  return distance >= PULL_REFRESH.threshold;
}
