"use client";

import { useEffect, useRef, useState } from "react";
import { PULL_REFRESH, pullMove, pullReady, pullStart, type PullGesture } from "@/lib/pivot/pull-refresh";
import { homeScrollY } from "./home-scroll";
import styles from "./home.module.css";

const NOTICE_MS = 2500;

/** 당겨서 새로고침 (11/30 베타 피드백): 피드 맨 위에서 아래로 끌어 놓으면 onRefresh. 끄는 동안 위에서 동그란 표시가 내려오고
 *  (피드도 같이 내려옴), 새로고침하는 동안 돌아감. onRefresh 가 문구를 돌려주면 (실패) 아래 알림으로 잠깐 보여 줌.
 *  당기는 손짓 동안엔 홈 스크롤 상자의 튕김을 막음 (touchmove preventDefault). 브라우저 자체 당겨서 새로고침은 홈 상자의
 *  overscroll-behavior-y: contain (home.module.css) 이 이미 막음 */
export function PullToRefresh({ enabled, onRefresh }: { enabled: boolean; onRefresh: () => Promise<string | null> }) {
  const [distance, setDistance] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const latest = useRef(onRefresh);
  useEffect(() => { latest.current = onRefresh; }, [onRefresh]);
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), NOTICE_MS);
    return () => window.clearTimeout(timer);
  }, [notice]);
  useEffect(() => {
    if (!enabled || busy) return;
    let gesture: PullGesture | null = null, pulled = 0;
    // 홈은 창이 아니라 홈 화면 상자 안에서 스크롤함 (home-scroll.ts): 창 스크롤 값은 늘 0 이라 그걸 보면 내려 본 뒤에도 당기기가 됨
    const atTop = () => homeScrollY() <= 0;
    const reset = () => { gesture = null; pulled = 0; setDistance(0); };
    async function run() {
      setBusy(true); setNotice("");
      try { const failure = await latest.current(); if (failure) setNotice(failure); }
      catch { setNotice("새 콘텐츠를 불러오지 못했어요. 잠시 후 다시 당겨 주세요."); }
      finally { setBusy(false); }
    }
    const start = (event: TouchEvent) => {
      const touch = event.touches.length === 1 ? event.touches[0] : null;
      gesture = touch ? pullStart(touch.clientX, touch.clientY, atTop()) : null;
      pulled = 0;
    };
    const move = (event: TouchEvent) => {
      if (!gesture) return;
      if (event.touches.length !== 1 || (gesture.axis !== "pull" && !atTop())) { reset(); return; }
      const { clientX: x, clientY: y } = event.touches[0];
      // 방향을 정하기 전이라도 아래쪽 세로로 움직이기 시작하면 막음: 아이폰은 첫 움직임에 튕김을 시작하면 그 뒤엔 못 막음.
      // 옆으로 넘기는 손짓 (가로가 더 큼) 은 안 막음
      if (gesture.axis === "none" && y > gesture.startY && y - gesture.startY >= Math.abs(x - gesture.startX) && event.cancelable) event.preventDefault();
      pulled = pullMove(gesture, x, y);
      if (gesture.axis === "other") { reset(); return; }
      if (gesture.axis === "pull") {
        if (event.cancelable) event.preventDefault();   // 브라우저가 페이지를 통째로 새로고침하거나 튕기지 않게
        setDistance(pulled);
      }
    };
    const end = () => {
      if (!gesture) return;
      const ready = gesture.axis === "pull" && pullReady(pulled);
      reset();
      if (ready) void run();
    };
    window.addEventListener("touchstart", start, { passive: true });
    window.addEventListener("touchmove", move, { passive: false });
    window.addEventListener("touchend", end);
    window.addEventListener("touchcancel", reset);
    return () => {
      window.removeEventListener("touchstart", start); window.removeEventListener("touchmove", move);
      window.removeEventListener("touchend", end); window.removeEventListener("touchcancel", reset);
      setDistance(0);
    };
  }, [enabled, busy]);
  const height = busy ? PULL_REFRESH.hold : distance;
  const ready = !busy && pullReady(distance);
  const turn = busy ? undefined : { transform: `rotate(${Math.round(distance / PULL_REFRESH.threshold * 270)}deg)`, opacity: Math.min(1, distance / PULL_REFRESH.threshold) };
  return <>
    <div className={styles.pullRefresh} style={{ height }} aria-hidden="true"
      data-home-pull-refresh={busy ? "busy" : ready ? "ready" : distance > 0 ? "pulling" : "idle"}>
      {height > 0 ? <span className={styles.pullSpinner} style={turn} /> : null}
    </div>
    <p className={styles.srOnly} role="status">{busy ? "새 콘텐츠를 불러오고 있어요." : ""}</p>
    {notice ? <p className={styles.pendingNotice} role="alert" data-home-pull-notice="">{notice}</p> : null}
  </>;
}
