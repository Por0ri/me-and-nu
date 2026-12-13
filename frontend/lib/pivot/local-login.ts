import { ApiError, apiBaseUrl, getSession, login, type LoginInput } from "@/lib/api";
import { RequestTimeoutError, withRequestDeadline } from "../request-deadline";
import { isActiveSession, isLocalApiAllowed, isPendingConsumer, isPivotApiAllowed } from "./services";

export function isLocalPasswordLoginAllowed(deployment: string, localEnabled: boolean, browserOrigin: string, baseUrl: string): boolean {
  try {
    return deployment === "local" &&
      isLocalApiAllowed(localEnabled, new URL(browserOrigin).hostname, baseUrl) &&
      isPivotApiAllowed(localEnabled, browserOrigin, baseUrl);
  } catch { return false; }
}

export function canUseLocalPasswordLogin(): boolean {
  return typeof window !== "undefined" && isLocalPasswordLoginAllowed(
    process.env.NEXT_PUBLIC_DEPLOY_ENV ?? "",
    process.env.NEXT_PUBLIC_PIVOT_ENABLE_LOCAL_API === "true",
    window.location.origin, apiBaseUrl,
  );
}

/** Uses the normal HttpOnly session and CSRF flow; never creates another account. */
export async function loginLocalAccount(input: LoginInput, { signal }: { signal?: AbortSignal } = {}): Promise<void> {
  if (!canUseLocalPasswordLogin()) throw new Error("이 주소에서는 로컬 계정으로 로그인할 수 없어요.");
  try {
    await withRequestDeadline(async requestSignal => {
      await getSession({ fresh: true, signal: requestSignal });
      requestSignal.throwIfAborted();
      await login({ email: input.email.trim(), password: input.password }, { signal: requestSignal });
      requestSignal.throwIfAborted();
      const session = await getSession({ fresh: true, signal: requestSignal });
      if (!isPendingConsumer(session) && !isActiveSession(session)) {
        throw new Error("로그인 상태를 확인하지 못했어요. 다시 시도해 주세요.");
      }
    }, { signal });
  } catch (error) {
    if (signal?.aborted) throw error;
    if (error instanceof RequestTimeoutError) {
      throw new Error("로그인 처리 결과를 확인하지 못했어요. 로그인 상태를 다시 확인해 주세요.");
    }
    if (error instanceof ApiError) {
      if (error.status === 401) throw new Error("이메일 또는 비밀번호를 확인해 주세요.");
      if (error.code === "CSRF_INVALID") throw new Error("로그인 상태가 바뀌었어요. 다시 시도해 주세요.");
      if (error.status === 404 || error.status === 405) throw new Error("로컬 로그인이 준비되지 않았어요. 실행 설정을 확인해 주세요.");
      throw new Error("지금은 로그인할 수 없어요. 잠시 후 다시 시도해 주세요.");
    }
    if (error instanceof TypeError) throw new Error("로컬 서버에 연결할 수 없어요. 서버 실행 상태를 확인해 주세요.");
    throw error;
  }
}
