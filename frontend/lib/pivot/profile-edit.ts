// My Page 프로필 수정 (2026-11 design): change the nickname with the onboarding rule, and the photo (2026-12-05).
import { apiRequest, getProfile, updateProfile, uploadProfileImage } from "@/lib/api";
import { maskProfileEmail } from "./my-page";
import type { NicknameCheck } from "./onboarding-service";
import { requirePivotApi } from "./services";

/** photoUrl: 서버가 준 사진 주소. 없으면 null (얼굴 자리는 닉네임 첫 글자). */
export type EditableProfile = { nickname: string; maskedEmail: string; photoUrl: string | null };
/** 저장하기가 보내는 바뀐 것: 바뀐 닉네임, 새로 고른 사진 (둘 중 하나 이상) */
export type ProfileChanges = { nickname?: string; photo?: Blob };

export async function loadEditableProfile(signal?: AbortSignal): Promise<EditableProfile> {
  requirePivotApi();
  const profile = await getProfile({ signal });
  if (typeof profile?.nickname !== "string" || !profile.nickname.trim()) throw new Error("프로필을 확인하지 못했어요.");
  return { nickname: profile.nickname, maskedEmail: maskProfileEmail(profile.email),
    photoUrl: typeof profile.profileImageUrl === "string" ? profile.profileImageUrl : null };
}

/** GET /users/me/nickname: the onboarding duplicate check for a member; their own nickname counts as available. */
export async function checkMyNickname(nickname: string, signal?: AbortSignal, guard: () => void = requirePivotApi): Promise<NicknameCheck> {
  guard();
  return apiRequest<NicknameCheck>(`/api/v1/users/me/nickname?nickname=${encodeURIComponent(nickname)}`, { signal });
}

/** PATCH /users/me checks the rule and duplicates again (422 / 409 NICKNAME_TAKEN); returns the saved nickname. */
export async function saveMyNickname(nickname: string): Promise<string> {
  requirePivotApi();
  return (await updateProfile({ nickname })).nickname;
}

/** PUT /users/me/profile-image: 서버가 256px 정사각형 WEBP 로 다시 만들고 새 사진 주소를 돌려준다. */
export async function saveMyPhoto(photo: Blob): Promise<string | null> {
  requirePivotApi();
  return (await uploadProfileImage(photo)).profileImageUrl;
}
