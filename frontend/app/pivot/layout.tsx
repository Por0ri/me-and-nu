import type { Metadata } from "next";
import { PivotSessionProvider } from "@/components/pivot/pivot-session";
import { NewNoticeProvider } from "@/components/pivot/new-notice-provider";
import { PivotNavigateProvider } from "@/components/pivot/pivot-navigate-provider";
import styles from "@/components/pivot/pivot.module.css";
// 화면 넘김 효과 (lib/pivot/page-slide.ts) 의 View Transition 규칙. 모듈이 아닌 일반 CSS 여야 한다.
import "@/components/pivot/page-slide.css";

export const metadata: Metadata = { title: "me;nu 시작하기", robots: { index: false, follow: false } };
export default function PivotLayout({ children }: { children: React.ReactNode }) {
  return <div className={styles.root}><PivotSessionProvider><NewNoticeProvider><PivotNavigateProvider>{children}</PivotNavigateProvider></NewNoticeProvider></PivotSessionProvider></div>;
}
