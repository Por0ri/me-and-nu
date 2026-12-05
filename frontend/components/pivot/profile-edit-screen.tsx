"use client";
// My Page 프로필 수정 screen (2026-12 연주님 '추가 수정사항' 3297:24123), apart from loading and saving (profile-edit-route.tsx) so tests can render it.
import { useEffect, useState, type FormEvent } from "react";
import { dismissActionNotice, isTimedNotice, noticeKey } from "@/lib/pivot/action-notice";
import type { EditableProfile } from "@/lib/pivot/profile-edit";
import { HomeHeader } from "./home-screen";
import { NicknameField, useNicknameStatus, type NicknameCheckRequest } from "./nickname-field";
import { PrimaryButton } from "./pivot-ui";
import homeStyles from "./home.module.css";
import onboardingStyles from "./onboarding.module.css";
import styles from "./profile-edit.module.css";

/** 저장하기 turns on only for a changed nickname that passes the onboarding rule and duplicate check. */
export function ProfileEditScreen({ profile, onBack, onNotifications, onSave, onType, saving = false, message = "", check }: {
  profile: EditableProfile; onBack: () => void; onNotifications?: () => void; onSave: (nickname: string) => void; onType?: () => void;
  saving?: boolean; message?: string; check?: NicknameCheckRequest;
}) {
  const [typed, setTyped] = useState(profile.nickname);
  const [noticeState, setNoticeState] = useState({ message: "" });
  const notice = noticeState.message;
  useEffect(() => dismissActionNotice(noticeState.message, () => {
    setNoticeState(current => current === noticeState ? { message: "" } : current);
  }), [noticeState]);
  const status = useNicknameStatus(typed, check, profile.nickname);
  const ready = typed !== profile.nickname && status.ready && !saving;
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (ready) onSave(typed);
  }
  return <main className={`${homeStyles.screen} ${styles.screen}`} data-profile-edit="">
    <HomeHeader title="프로필 수정" showTitle showMascot={false} onBack={onBack} onNotifications={onNotifications} />
    <form className={styles.content} onSubmit={submit} noValidate>
      <h2 className={styles.title}>프로필에 표시되는 닉네임을 변경할 수 있어요</h2>
      <div className={`${onboardingStyles.profileField} ${styles.card}`}>
        <div className={styles.profile}>
          {/* No photo upload yet (API-096): the nickname's first letter fills the circle, as on My Page. */}
          <span className={styles.avatar} aria-hidden="true">{Array.from(profile.nickname)[0] ?? ""}</span>
          <div className={styles.who}>
            <p className={styles.name}>{profile.nickname}</p><p className={styles.email}>{profile.maskedEmail}</p>
            <button type="button" className={styles.photo} onClick={() => setNoticeState({ message: "프로필 사진 변경 기능은 준비 중이에요." })}>
              <span><img src="/pivot/my/camera.svg" alt="" width={16} height={16} />프로필 사진 변경</span>
            </button>
          </div>
        </div>
        <div className={styles.nickname}>
          <NicknameField id="profile-nickname" value={typed} onChange={(value) => { setTyped(value); onType?.(); }}
            breaks={status.breaks} error={status.problem || message} />
        </div>
      </div>
      <div className={styles.actions}><PrimaryButton type="submit" disabled={!ready}>{saving ? "저장하고 있어요…" : "저장하기"}</PrimaryButton></div>
    </form>
    {notice ? <p key={noticeKey(noticeState)} role="status" className={homeStyles.pendingNotice} data-timed={isTimedNotice(notice) || undefined}>{notice}</p> : null}
  </main>;
}
