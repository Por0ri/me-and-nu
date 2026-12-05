"use client";
import { useEffect, useRef, useState, type Dispatch } from "react";
import { canAdvance, type OnboardingAction, type OnboardingState, type OnboardingStep } from "@/lib/pivot/onboarding";

/** exitStep: 이 단계에서 뒤로 = 흐름에서 나가기 (가입 = interest, 취향 수정 = q1). */
export function useOnboardingNavigation(state: OnboardingState, dispatch: Dispatch<OnboardingAction>, onExit: () => void, exitStep: OnboardingStep = "interest") {
  const lock = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  function navigate(action: "advance" | "back" | "reselect") {
    if (lock.current || (action === "advance" && !canAdvance(state)) || (action === "reselect" && state.step !== "result")) return;
    // 나가기는 busy (버튼 흐려짐) 없이 바로: 화면 넘김 효과가 지금 화면을 그대로 찍어 오른쪽으로 빼야 해서 (2026-12 디자이너 슬랙 ④)
    const exiting = action === "back" && state.step === exitStep;
    lock.current = true; if (!exiting) setBusy(true);
    timer.current = setTimeout(() => { lock.current = false; setBusy(false); }, 200);
    if (exiting) onExit();
    else if (action === "reselect") dispatch({ type: "reselect", from: "result" });
    else dispatch({ type: action, from: state.step });
  }
  return { busy, advance: () => navigate("advance"), back: () => navigate("back"), reselect: () => navigate("reselect") };
}
