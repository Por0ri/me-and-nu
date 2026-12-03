"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import type { ComponentProps } from "react";
import { slideForward, slideMotionAllowed } from "@/lib/pivot/page-slide";

/** 더 깊은 화면으로 가는 링크: 누르면 새 화면이 오른쪽에서 밀려 들어온다 (2026-12 디자이너 슬랙 ④, lib/pivot/page-slide.ts).
 *  새 탭 · 보조 키 클릭은 Next 가 onNavigate 를 부르지 않아서 그대로 열리고, 효과를 못 쓰면 보통 링크처럼 옮겨 간다.
 *  settled: 새 화면이 다 그려졌는지 (예: 채팅방 입력창). 없으면 새 main 이 보일 때까지만 기다린다. */
export function SlideLink({ href, settled, ...props }: Omit<ComponentProps<typeof Link>, "href" | "onNavigate"> & { href: string; settled?: () => boolean }) {
  const router = useRouter();
  return <Link {...props} href={href} onNavigate={(event) => {
    if (!slideMotionAllowed()) return;
    event.preventDefault();
    slideForward(() => router.push(href), settled);
  }} />;
}
