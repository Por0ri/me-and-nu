import { ApiError, getSession, type Session } from "./api";
import { adminFailure, loadAdminContent, loadAdminContents, type AdminContentDetail, type AdminFailure } from "./admin-content";
import { withRequestDeadline } from "./request-deadline";

export type ContentEditorSeed = { identity: string; actorUserId: number; detail?: AdminContentDetail };

export function contentEditorAccount(session: Session): number {
  if (!session.authenticated || !Number.isSafeInteger(session.user?.id) || (session.user?.id ?? 0) < 1) {
    throw new ApiError("", 401, "AUTH_REQUIRED");
  }
  return session.user!.id;
}

/** GET-only editor preparation. Session/grant identity never grants saving permission. */
export function loadContentEditorSeed(contentId: number | undefined, session: Session, signal: AbortSignal,
  observeAccount: (actorUserId: number) => void): Promise<ContentEditorSeed> {
  return withRequestDeadline(async requestSignal => {
    requestSignal.throwIfAborted();
    const actorUserId = contentEditorAccount(session);
    observeAccount(actorUserId);
    const detail = contentId === undefined ? undefined : await loadAdminContent(contentId, requestSignal);
    if (contentId === undefined) {
      await loadAdminContents({ q: "", status: "", judgmentStatus: "", page: 1, pageSize: 1 }, requestSignal);
    }
    requestSignal.throwIfAborted();
    // A cookie/account can change while the protected content GET is in flight.
    const currentActor = contentEditorAccount(await getSession({ fresh: true, signal: requestSignal }));
    requestSignal.throwIfAborted();
    observeAccount(currentActor);
    if (currentActor !== actorUserId || (detail?.review?.scope && detail.review.scope.actorUserId !== actorUserId)) {
      throw new ApiError("", 403, "CONTENT_EDITOR_ACCOUNT_CHANGED");
    }
    const grant = detail?.review?.scope?.adminAccountId ?? "read";
    return { identity: `${contentId ?? "new"}:${actorUserId}:${grant}`, actorUserId, detail };
  }, { signal });
}

export function contentEditorFailure(error: unknown): AdminFailure {
  if (error instanceof ApiError) {
    if (error.code === "CONTENT_EDITOR_ACCOUNT_CHANGED") return {
      status: "forbidden", message: "계정 정보가 변경되어 이전 입력을 지웠습니다. 현재 계정으로 다시 확인해 주세요.",
    };
    if ([400, 422].includes(error.status)) return {
      status: "error", message: "콘텐츠 조회 조건을 확인하지 못했습니다. 다시 확인해 주세요. 저장 요청은 보내지 않았습니다.",
    };
    if (error.status === 409) return {
      status: "error", message: "콘텐츠 상태를 다시 확인해야 합니다. 입력 내용은 유지되며 저장 요청은 보내지 않았습니다.",
    };
    if (error.status === 503) return {
      status: "error", message: "현재 콘텐츠와 접근 권한을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    };
  }
  return adminFailure(error);
}
