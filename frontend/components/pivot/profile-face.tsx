"use client";
// 프로필 얼굴 동그라미 (2026-12-05): 사진이 있으면 사진, 없거나 못 불러오면 닉네임 첫 글자.
// 마이페이지 · 프로필 수정 · 토론 카드 · 채팅이 같이 쓴다. 크기 · 바탕색은 쓰는 쪽 class 가 정한다.
import { useState } from "react";
import { nicknameInitial, profilePhotoSrc } from "@/lib/pivot/profile-photo";
import styles from "./profile-face.module.css";

export function ProfileFace({ className, nickname, photoUrl, preview }: {
  className: string; nickname: string;
  /** 서버가 준 사진 주소 (/api/v1/users/{id}/profile-image?v=…) */
  photoUrl?: string | null;
  /** 프로필 수정에서 새로 고른 사진 (저장 전 미리보기) */
  preview?: string | null;
}) {
  const src = preview ?? profilePhotoSrc(photoUrl);
  // 사진을 못 불러오면 (로그인이 풀렸거나 지워진 사진) 첫 글자로 돌아간다.
  const [broken, setBroken] = useState<string | null>(null);
  return <span className={className} aria-hidden="true">
    {src && src !== broken
      ? <img className={styles.photo} src={src} alt="" decoding="async" onError={() => setBroken(src)} />
      : nicknameInitial(nickname)}
  </span>;
}
