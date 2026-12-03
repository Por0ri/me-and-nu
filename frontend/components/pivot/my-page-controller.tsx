"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
// 프로필 수정 · 취향 · 관심 분야는 오른쪽에서 밀려 들어온다 (2026-12 디자이너 슬랙 ④)
import { shown, slideForward } from "@/lib/pivot/page-slide";

// 새 경로는 불러오는 동안 빈 틀 (PivotFrame) 을 먼저 그려서, 진짜 화면이 붙을 때까지 기다렸다 민다 (최대 0.45초).
const ROUTE_READY: Record<string, string> = { "/pivot/profile": "[data-profile-edit]", "/pivot/taste": "#question-heading", "/pivot/interests": "[data-my-interest-header]" };
import { createMyPageRequestController, type MyPageDataSource, type MyPageState } from "@/lib/pivot/my-page";
import { PivotMyPageScreen } from "./my-page-screen";

const loading: MyPageState = { status: "loading" };
export function MyPageController({ source, onHome, onSaved, onActivity, onInquiry, onLogout, onWithdraw, onNotifications }: { source: MyPageDataSource; onHome: () => void; onSaved?: () => void; onActivity?: () => void; onInquiry?: () => void; onLogout?: () => Promise<void>; onWithdraw?: () => Promise<void>; onNotifications?: () => void }) {
  const router = useRouter();
  const [request, setRequest] = useState<{ source: MyPageDataSource; state: MyPageState }>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = createMyPageRequestController(source, (state) => setRequest({ source, state }));
    void controller.load();
    return () => controller.cancel();
  }, [source, attempt]);
  const state = request?.source === source ? request.state : loading;
  return <PivotMyPageScreen key={source.kind} state={state} demo={source.kind === "demo"} notificationScope={source} notificationSource={source.kind === "service" ? source.notificationSettings : undefined} onNavigate={(path) => slideForward(() => router.push(path), ROUTE_READY[path] ? () => shown(ROUTE_READY[path]) : undefined)} onHome={onHome} onSaved={onSaved} onActivity={onActivity} onInquiry={onInquiry} onLogout={onLogout} onWithdraw={onWithdraw} onNotifications={onNotifications} onRetry={() => setAttempt((value) => value + 1)} />;
}
