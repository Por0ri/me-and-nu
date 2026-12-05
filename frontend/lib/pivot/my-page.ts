import type { NotificationSettingsSource } from "./notification-settings";
import { RequestTimeoutError, withRequestDeadline } from "../request-deadline";

// FE display model only. This is not an agreed server DTO or API contract.
// photoUrl: 서버가 준 프로필 사진 주소 (2026-12-05). 없으면 얼굴 자리는 닉네임 첫 글자.
export type MyPageProfile = { origin: "demo" | "service"; nickname: string; maskedEmail: string; photoUrl?: string | null };
export type MyPageResult =
  | { status: "ready"; profile: MyPageProfile }
  | { status: "unconfigured"; message: string };
export type MyPageState = MyPageResult | { status: "loading" } | { status: "error"; message: string };
export type MyPageDataSource = {
  kind: "demo" | "service";
  notificationSettings?: NotificationSettingsSource;
  load(options: { signal: AbortSignal }): Promise<MyPageResult>;
};

export function maskProfileEmail(email: unknown): string {
  const unavailable = "이메일 정보를 확인할 수 없어요";
  if (typeof email !== "string" || email.length > 254) return unavailable;
  const [local, domain, extra] = email.split("@");
  if (!local || local.length > 64 || !domain || extra !== undefined
    || !/^[a-zA-Z0-9!#$%&'*+/=?^_`{|}~.-]+$/.test(local)
    || local.startsWith(".") || local.endsWith(".") || local.includes("..")) return unavailable;
  const labels = domain.split(".");
  if (labels.length < 2 || labels.some((label) => !/^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/.test(label))) {
    return unavailable;
  }
  // Even a one-character local part must not be exposed in full.
  return `${local.slice(0, Math.min(4, local.length - 1))}***@${domain}`;
}

export function createMyPageRequestController(source: MyPageDataSource, publish: (state: MyPageState) => void) {
  let active: AbortController | undefined;
  return {
    async load() {
      active?.abort();
      const request = new AbortController(); active = request;
      publish({ status: "loading" });
      try {
        const result = await withRequestDeadline(signal => source.load({ signal }), { signal: request.signal });
        if (request.signal.aborted) return;
        // Never substitute a Mock identity for an unavailable/failed Service.
        if (result.status === "ready" && (result.profile.origin !== source.kind
          || !result.profile.nickname.trim() || !result.profile.maskedEmail.trim())) throw new Error("Invalid profile source");
        publish(result);
      } catch (error) {
        if (!request.signal.aborted) publish({ status: "error", message: error instanceof RequestTimeoutError
          ? "프로필을 불러오는 시간이 길어지고 있어요. 다시 시도해 주세요." : "프로필을 불러오지 못했어요. 다시 시도해주세요." });
      } finally { if (active === request) active = undefined; }
    },
    cancel() { active?.abort(); active = undefined; },
  };
}
