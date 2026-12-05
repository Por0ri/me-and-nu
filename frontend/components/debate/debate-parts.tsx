"use client";

import {
  useEffect, useRef, useState, type DragEvent as ReactDragEvent, type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent, type ReactNode,
} from "react";
import { refillIn } from "@/lib/debate/format";
import { DEBATE_RULES as RULES } from "@/lib/debate/rules";
import type { DebateStatus, DebateSummary, DebateWork, VoteTickets } from "@/lib/debate/types";
import { ClockIcon, CloseIcon, InfoIcon } from "./debate-icons";
import { SlideLink } from "@/components/pivot/slide-link";
import styles from "./debate.module.css";

/** 프로필 사진 기능이 생기기 전까지 얼굴 자리에 닉네임 첫 글자를 보여 준다 (2026-11-25 사용자 결정, 채팅 · 카드 공통). */
export function nicknameInitial(nickname: string): string {
  return Array.from(nickname.trim())[0] ?? "";
}

/** 칩 줄을 한 줄로 두고, 넘치는 부분은 줄을 옆으로 밀어서 본다 (2026-11-25 사용자 요청). 줄 요소에 그대로 펼쳐 붙인다.
 *  폰은 손가락으로 밀면 되고(브라우저 기본 스크롤), 컴퓨터는 마우스로 끌어서 민다. 끌어서 민 뒤에는 그 안의 버튼이나
 *  감싼 카드 링크가 눌리지 않게 한다. 그냥 누르면 클릭은 그대로 된다. */
export function useSwipeRow<T extends HTMLElement>() {
  const drag = useRef<{ id: number; x: number; left: number; moved: boolean } | null>(null);
  const dragged = useRef(false);
  return {
    onPointerDown(event: ReactPointerEvent<T>) {
      if (event.pointerType !== "mouse" || event.button !== 0) return;
      dragged.current = false;
      drag.current = { id: event.pointerId, x: event.clientX, left: event.currentTarget.scrollLeft, moved: false };
    },
    onPointerMove(event: ReactPointerEvent<T>) {
      const state = drag.current;
      if (!state || state.id !== event.pointerId) return;
      const dx = event.clientX - state.x;
      if (!state.moved && Math.abs(dx) < 4) return;
      if (!state.moved) {
        state.moved = true;
        event.currentTarget.setPointerCapture(event.pointerId);
      }
      event.currentTarget.scrollLeft = state.left - dx;
    },
    onPointerUp() { dragged.current = drag.current?.moved ?? false; drag.current = null; },
    onPointerCancel() { drag.current = null; },
    // 마우스로 누를 때 글자가 선택되거나 카드 링크가 통째로 끌려가지 않게 한다
    onMouseDown(event: ReactMouseEvent<T>) { event.preventDefault(); },
    onDragStart(event: ReactDragEvent<T>) { event.preventDefault(); },
    onClickCapture(event: ReactMouseEvent<T>) {
      if (!dragged.current) return;
      dragged.current = false;
      event.preventDefault();
      event.stopPropagation();
    },
  };
}

export function Badge({ children, tone = "solid" }: { children: ReactNode; tone?: "solid" | "soft" | "gray" | "danger" }) {
  return <span className={styles.badge} data-tone={tone === "solid" ? undefined : tone}>{children}</span>;
}

/** 관련 작품 칩. 여러 개면 모두 보여준다. 이름이 길어도 칩을 가로 한 줄로 늘어놓고, 넘치면 줄을 옆으로 밀어서 본다. */
export function WorkChips({ works }: { works: DebateWork[] }) {
  const swipe = useSwipeRow<HTMLUListElement>();
  if (works.length === 0) return null;
  return <ul className={`${styles.chips} ${styles.swipe}`} aria-label="관련 작품" {...swipe}>
    {works.map((work) => <li key={work.entityId} className={styles.chip}>{work.name}</li>)}
  </ul>;
}

/** 카드에 보이는 닉네임 글자 수. 넘으면 앞 10자 뒤에 '…' (2026-11-25 디자인 요청) */
const NICKNAME_SHOWN = 10;

/** 카드의 작성자 줄: 얼굴(닉네임 첫 글자)과 닉네임. 화면 읽기 프로그램에는 닉네임 전체를 읽어 준다. */
export function AuthorLine({ debate }: { debate: Pick<DebateSummary, "authorNickname"> }) {
  const letters = Array.from(debate.authorNickname);
  const shown = letters.length > NICKNAME_SHOWN ? `${letters.slice(0, NICKNAME_SHOWN).join("")}…` : debate.authorNickname;
  return <span className={styles.author}>
    <span className={styles.authorFace} aria-hidden="true">{nicknameInitial(debate.authorNickname)}</span>
    <b title={shown === debate.authorNickname ? undefined : debate.authorNickname}>
      <span className={styles.srOnly}>올린 사람 {debate.authorNickname}</span><span aria-hidden="true">{shown}</span>
    </b>
  </span>;
}

function ProgressBar({ value, label }: { value: number; label: string }) {
  return <span className={styles.progress} role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={value}>
    <span className={styles.progressFill} style={{ width: `${value}%`, display: "block" }} />
  </span>;
}

/** 주제 카드의 작은 표 수: "6/10표"와 막대 */
export function VoteMini({ count, threshold }: { count: number; threshold: number }) {
  return <span className={styles.voteMini}>
    <b>{count}/{threshold}표</b>
    <ProgressBar value={Math.min(100, Math.round((count / threshold) * 100))} label="개설까지" />
  </span>;
}

export function InfoNote({ children }: { children: ReactNode }) {
  return <div className={styles.note}><InfoIcon size={17} /><div>{children}</div></div>;
}

export function StatusBadge({ status }: { status: DebateStatus }) {
  if (status === "voting") return <Badge tone="soft">투표 중</Badge>;
  if (status === "open") return <Badge>토론방 열림</Badge>;
  if (status === "closed") return <Badge tone="soft">방 종료</Badge>;
  return <Badge tone="gray">자동 소멸</Badge>;
}

/** 일정 간격(기본 30초)마다 다시 그려서 남은 시간 문구가 흘러가게 한다. */
export function useNow(intervalMs = 30_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}

function refillRule(): string {
  const minutes = RULES.ticketRefillMinutes;
  return `${minutes % 60 === 0 ? `${minutes / 60}시간` : `${minutes}분`}마다 1개 충전`;
}

/** 투표권 카드 (2026-12 피그마 '내 투표권'): 남은 투표권, 충전 규칙·막대, 다음 충전. 막대가 카드 폭을 채운다.
 *  예전에 오른쪽에 있던 '내 활동' 버튼은 찾기 어려워서 아래에 떠 있는 버튼(ActivityFab)으로 옮겼다 (2026-11-25).
 *  규칙 줄의 '・'(띄어 쓰지 않은 가운뎃점)과 12px 시계(선 1.5)는 시안 그대로. */
export function VoteTicketBox({ tickets }: { tickets: VoteTickets }) {
  const now = useNow(15_000);
  const next = refillIn(tickets.nextRefillAt, now);
  return <section className={styles.ticketBox} aria-label="내 투표권">
    <div className={styles.ticketMain}>
      <strong>내 투표권<em>{tickets.balance}/{tickets.max}</em></strong>
      <span className={styles.ticketRule}>{refillRule()}・최대 {tickets.max}개</span>
      <ProgressBar value={Math.round((tickets.balance / tickets.max) * 100)} label="남은 투표권" />
      <span className={styles.refillLine}><ClockIcon size={12} strokeWidth={3} />{next ? `다음 투표권 +1 · ${next}` : "투표권이 가득 찼어요"}</span>
    </div>
  </section>;
}

/** 내 활동 바로가기 (2026-11-25 시안): 토론방 첫 화면의 세 탭(실시간 토론방 · 주제 투표 · 지난 토론방)에서
 *  아래 메뉴 바로 위 오른쪽에 늘 떠 있는 보라 동그라미. */
export function ActivityFab() {
  return <div className={styles.fabLayer}>
    <SlideLink className={styles.activityFab} href="/pivot/debate/activity">내 활동</SlideLink>
  </div>;
}

/** 되돌리기 어려운 일(방 나가기 등) 전에 한 번 더 묻는 창 (2026-11-23 시안: 방 나가기 창). body 의 줄바꿈(\n)은 그대로 보인다. */
export function ConfirmDialog({ title, body, confirmLabel, cancelLabel = "취소", onConfirm, onCancel }: {
  title: string; body: string; confirmLabel: string; cancelLabel?: string; onConfirm: () => void; onCancel: () => void;
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onCancel(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);
  return <div className={styles.modalBackdrop} onClick={onCancel}>
    <section className={styles.confirm} role="alertdialog" aria-modal="true" aria-labelledby="debate-confirm-title"
      aria-describedby="debate-confirm-body" onClick={(event) => event.stopPropagation()}>
      <h2 id="debate-confirm-title">{title}</h2>
      <p id="debate-confirm-body">{body}</p>
      <div className={styles.confirmButtons}>
        <button type="button" className={styles.confirmCancel} onClick={onCancel} autoFocus>{cancelLabel}</button>
        <button type="button" className={styles.confirmOk} onClick={onConfirm}>{confirmLabel}</button>
      </div>
    </section>
  </div>;
}

/** 토론방 이용 안내 창 (머리 부분 ⓘ, 2026-12 피그마 2857:23084 '토론방, 이렇게 이용해요!'): 주제 올리기 → 채팅방 열림 → 실시간 토론
 *  세 단계를 화살표로 잇는다. 숫자는 규칙 값(rules.ts)을 따른다. 투표권 규칙은 주제 투표 탭의 투표권 상자가 보여 준다. */
export function DebateGuide({ onClose }: { onClose: () => void }) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  // 단계 아이콘 · 화살표 · 전구는 피그마에서 내보낸 원본 그대로 (흰 32 상자 포함, docs/asset-provenance/pivot/debate/sources.json)
  const steps: { icon: string; text: ReactNode }[] = [
    { icon: "/pivot/debate/guide-edit.svg", text: <>주제를 올리고<br />투표를 받아요<br />({RULES.votingDays}일)</> },
    { icon: "/pivot/debate/guide-groups.svg", text: <>{RULES.voteThreshold}표가 모이면<br />채팅방이 열려요<br />({RULES.roomHours}시간)</> },
    { icon: "/pivot/debate/guide-chat.svg", text: <>실시간으로<br />자유롭게<br />토론해요!</> },
  ];
  return <div className={styles.modalBackdrop} onClick={onClose}>
    <section className={styles.guide} role="dialog" aria-modal="true" aria-labelledby="debate-guide-title" onClick={(event) => event.stopPropagation()}>
      <h2 id="debate-guide-title"><img src="/pivot/debate/guide-bulb.png" alt="" width={24} height={24} />토론방, 이렇게 이용해요!</h2>
      <button type="button" className={styles.guideClose} aria-label="닫기" onClick={onClose} autoFocus><CloseIcon size={24} /></button>
      <ol className={styles.guideSteps}>
        {steps.map((step, index) => <li key={index}>
          {index ? <img className={styles.guideArrow} src="/pivot/debate/guide-arrow.svg" alt="" width={24} height={24} /> : null}
          <div className={styles.guideStep}><img src={step.icon} alt="" width={32} height={32} /><p>{step.text}</p></div>
        </li>)}
      </ol>
    </section>
  </div>;
}
