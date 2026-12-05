"use client";
// My Page 프로필 수정 screen (2026-12 연주님 '추가 수정사항' 3297:24123), apart from loading and saving (profile-edit-route.tsx) so tests can render it.
import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { dismissActionNotice, isTimedNotice, noticeKey } from "@/lib/pivot/action-notice";
import type { EditableProfile, ProfileChanges } from "@/lib/pivot/profile-edit";
import { PROFILE_PHOTO_ACCEPT, prepareProfilePhoto, profilePhotoErrorText } from "@/lib/pivot/profile-photo";
import { HomeHeader } from "./home-screen";
import { NicknameField, useNicknameStatus, type NicknameCheckRequest } from "./nickname-field";
import { PrimaryButton } from "./pivot-ui";
import { ProfileFace } from "./profile-face";
import homeStyles from "./home.module.css";
import onboardingStyles from "./onboarding.module.css";
import styles from "./profile-edit.module.css";

/** 저장하기 turns on for a newly chosen photo, or a changed nickname that passes the onboarding rule and duplicate check.
 *  프로필 사진 (2026-12-05, 시안 없음 → 새 화면 없이): '프로필 사진 변경' → 폰의 사진 고르기 → 동그라미에 미리보기 → 저장하기. */
export function ProfileEditScreen({ profile, onBack, onNotifications, onSave, onType, saving = false, message = "", photoMessage = null, check,
  preparePhoto = prepareProfilePhoto }: {
  profile: EditableProfile; onBack: () => void; onNotifications?: () => void; onSave: (changes: ProfileChanges) => void; onType?: () => void;
  saving?: boolean; message?: string; check?: NicknameCheckRequest;
  /** 사진을 저장하지 못한 이유 (보낼 때마다 새 객체라 같은 문구도 다시 뜬다) */
  photoMessage?: { text: string } | null;
  preparePhoto?: (file: Blob) => Promise<Blob>;
}) {
  const [typed, setTyped] = useState(profile.nickname);
  const [photo, setPhoto] = useState<{ blob: Blob; preview: string } | null>(null);
  const [preparing, setPreparing] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const [noticeState, setNoticeState] = useState({ message: "" });
  const notice = noticeState.message;
  useEffect(() => dismissActionNotice(noticeState.message, () => {
    setNoticeState(current => current === noticeState ? { message: "" } : current);
  }), [noticeState]);
  // 미리보기 주소는 다른 사진을 고르거나 화면을 떠날 때 지운다.
  useEffect(() => photo ? () => URL.revokeObjectURL(photo.preview) : undefined, [photo]);
  useEffect(() => { if (photoMessage) setNoticeState({ message: photoMessage.text }); }, [photoMessage]);
  const status = useNicknameStatus(typed, check, profile.nickname);
  const nicknameChanged = typed !== profile.nickname;
  const ready = !saving && !preparing && (nicknameChanged ? status.ready : photo !== null);
  async function choose(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = ""; // 같은 사진을 다시 골라도 다시 읽는다.
    if (!file) return;
    setNoticeState({ message: "" }); // 지난 사진 안내 (오류는 저절로 안 사라진다) 는 새로 고르면 지운다.
    setPreparing(true);
    try {
      const blob = await preparePhoto(file);
      if (alive.current) setPhoto({ blob, preview: URL.createObjectURL(blob) });
    } catch (reason) {
      if (alive.current) setNoticeState({ message: profilePhotoErrorText(reason) });
    } finally {
      if (alive.current) setPreparing(false);
    }
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready) return;
    setNoticeState({ message: "" }); // 다시 저장하면 지난 실패 안내를 지운다 (또 실패하면 새로 뜬다).
    onSave({ ...(nicknameChanged ? { nickname: typed } : {}), ...(photo ? { photo: photo.blob } : {}) });
  }
  return <main className={`${homeStyles.screen} ${styles.screen}`} data-profile-edit="">
    <HomeHeader title="프로필 수정" showTitle showMascot={false} onBack={onBack} onNotifications={onNotifications} />
    <form className={styles.content} onSubmit={submit} noValidate>
      <h2 className={styles.title}>프로필에 표시되는 닉네임을 변경할 수 있어요</h2>
      <div className={`${onboardingStyles.profileField} ${styles.card}`}>
        <div className={styles.profile}>
          <ProfileFace className={styles.avatar} nickname={profile.nickname} photoUrl={profile.photoUrl} preview={photo?.preview} />
          <div className={styles.who}>
            <p className={styles.name}>{profile.nickname}</p><p className={styles.email}>{profile.maskedEmail}</p>
            <input ref={picker} type="file" accept={PROFILE_PHOTO_ACCEPT} hidden onChange={(event) => void choose(event)} />
            <button type="button" className={styles.photo} disabled={preparing || saving} onClick={() => picker.current?.click()}>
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
