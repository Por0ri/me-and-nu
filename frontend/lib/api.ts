import { aiQuestionError } from "@/lib/ai-question";
import { withRequestDeadline } from "./request-deadline";

/** V1 browser client. The server owns the HttpOnly cookie; only CSRF lives in memory. */
export type AccountType = "user";
export type Preference = "positive" | "negative";
export type DevUser = { id: number; email: string; nickname: string; accountType: AccountType };
export type RegisterInput = { email: string; password: string; nickname: string; role: "user" };
export type LoginInput = { email: string; password: string };
export type LoginResponse = { message: string; user: DevUser };
export type Session = {
  authenticated: boolean;
  sessionState: "anonymous" | "onboarding_pending" | "restoration_pending" | "active";
  user: { id: number; accountType: AccountType } | null;
  onboardingCompleted: boolean;
  csrfToken: string;
  scheduledDeleteAt?: string | null;
};
type WithdrawalRestoration = { status: "active"; user: NonNullable<Session["user"]>; onboardingCompleted: boolean };
export type PolicyType = string;
export type Policy = {
  type: PolicyType;
  policyVersion: string;
  required: boolean;
  text: string;
};
export type PoliciesResponse = {
  consentItems: Policy[];
  aiNotice: string;
  chatRetention: { days: number | null; status: string };
};
export type ConsentInput = { type: PolicyType; policyVersion: string; agreed: boolean };
export type ConsentHistoryResponse = {
  items: Array<{
    type: string; policyVersion: string; agreed: boolean;
    agreedAt: string | null; withdrawnAt: string | null;
  }>;
};
export type ConsentPatchResponse = {
  items: Array<{ type: string; agreed: boolean; updatedAt: string }>;
};
// API-068/069: stored internal notification preferences, not inbox/read state.
export type NotificationSettingsResponse = { inAppEnabled: boolean; nightInAppEnabled: boolean; version: number };
export type NotificationSettingsPatch = { version: number; inAppEnabled?: boolean; nightInAppEnabled?: boolean };
export function getNotificationSettings(init: Pick<RequestInit, "signal"> = {}) {
  return apiRequest<NotificationSettingsResponse>("/api/v1/users/me/notification-settings", init, 200);
}
export function patchNotificationSettings(input: NotificationSettingsPatch, init: Pick<RequestInit, "signal" | "headers"> = {}) {
  return apiRequest<NotificationSettingsResponse>("/api/v1/users/me/notification-settings", {
    ...init, method: "PATCH", body: JSON.stringify(input),
  }, 200);
}
export type Topic = { id: number; code: string; name: string };
export type TopicsResponse = { topics: Topic[] };
export type Subtopic = { subtopicId: number; topicId: number; name: string };
export type SubtopicsResponse = { items: Subtopic[]; nextCursor: string | null };
type OnboardingBase = {
  birthDate: string;
  consents: ConsentInput[];
  nickname: string;
  profileImageId?: null;
};
export type OnboardingInput = OnboardingBase & {
  accountType: "user";
  topicId: number;
  subtopicIds: number[];
};
export type OnboardingResponse = {
  user: { id: number; accountType: AccountType };
  onboardingCompleted: boolean;
  activeTopic: (Topic & { subtopicIds: number[] }) | null;
};
export type Profile = {
  userId: number;
  nickname: string;
  birthDate: string | null;
  email: string | null;
  profileImageId: number | null;
  profileImageUrl: string | null;
  accountType: AccountType;
};
export type MyTopic = Topic & { subtopicIds: number[]; status: string; deletedAt: string | null };
export type MyTopicsResponse = { topics: MyTopic[] };
export type MySubtopic = { subtopicId: number; name: string; order: number; subscribedAt: string };
export type MySubtopicsResponse = { items: MySubtopic[]; orderingBasis: string };
export type MyReaction = { liked: boolean; preference: Preference | null; bookmarked?: boolean };
export type CarouselBox = { x: number; y: number; width: number; height: number };
export type CarouselLayout = {
  template: string; fitMode: string; backgroundStyle: "blur" | "palette" | "gradient";
  imageBox: CarouselBox; copyBox: CarouselBox; textOverlayBox: CarouselBox;
  imageScale: number; imageOffsetY: number; contrastMode: string; blurBackground: boolean;
};
export type ContentSlide = {
  imageUrl: string; page: number; role: string; eyebrow: string;
  titleLines: string[]; bodySentences: string[]; layout: CarouselLayout; width: number; height: number;
};
export type ContentSource = { url: string; title: string | null; publisher: string | null; role: string; citationOrder: number | null };
export type ContentImageSource = { label: string; sourceUrl: string; originalUrl: string | null };
export type FeedCard = {
  kind: string; id: number; topicId: number; recommendationId: number | null;
  title: string; productionType: "human" | "ai" | "hybrid";
  summary: string | null; imageUrl: string | null;
  slides?: ContentSlide[];
  sourceName: string; sourceUrl: string; publishedAt: string | null;
  saved: boolean; savedItemId: number | null; recommendationReason: string | null;
  subtopicNames?: string[];
  seen: boolean; isPromotional: boolean; notices: ContentNotice[]; myReaction: MyReaction;
};
export type ContentNotice = { code?: string; message?: string; type?: string };
export type FeedResponse = {
  selectedTopicId: number;
  sections: Array<{ id: string; type: string; title: string; subtopicId: number | null; contents: FeedCard[] }>;
  nextCursor: string | null;
  emptyReason: string | null;
};
export type FeedSearchResponse = { selectedTopicId: number; query: string; works: string[]; contents: FeedCard[] };
export type WorkSuggestionsResponse = { selectedTopicId: number; query: string; works: { entityId: number; name: string }[] };
export type ContentDetail = {
  contentId: number; topicId: number; title: string; sourceUrl: string;
  publisher: string; publishedAt: string | null; displayMode: string;
  productionType: "human" | "ai" | "hybrid";
  excerpt: string | null; body: string | null; contentType: string | null;
  imageUrl: string | null;
  slides?: ContentSlide[];
  sources?: ContentSource[];
  imageSources?: ContentImageSource[] | null;
  subtopicIds: number[];
  subtopicNames?: string[];
  practicalInfo: { startsAt: string | null; endsAt: string | null; ageLimit: string | null; preparation: string | null; price: string | null };
  notices: ContentNotice[];
  isPromotional: boolean;
  share: { url: string; text: string };
  myReaction: MyReaction & { bookmarked: boolean };
  channel: { channelId: number; name: string; topicId: number } | null;
};
export type PreferenceResponse = { contentId: number; topicId: number; value: Preference };
export type BookmarkResponse = {
  savedItemId: number; contentId: number; topicId: number; tags: string[];
  resurfaceEnabled: boolean; savedAt: string;
};
export type SavedBookmark = {
  savedItemId: number; contentId: number; title: string;
  summary: string | null; imageUrl: string | null; sourceName: string | null;
  topicId: number; tags: string[]; resurfaceEnabled: boolean;
  productionType?: string | null; publishedAt?: string | null; subtopicNames?: string[];
  eyebrow?: string | null;
};
export type ChatSessionResponse = {
  sessionId: number; topicId: number; anchorContentId: number | null; aiNotice: string;
};
export type ChatJob = {
  jobId: number;
  status: "processing" | "completed" | "failed";
  result: {
    type: "answer" | "topicSwitchSuggested";
    messageId: number;
    content: string;
    sources: Array<{ contentId: number; title: string; url: string }>;
    /** 정보사전 근거: 출처 이름 · 근거 주소 */
    factSources?: Array<{ name: string; url: string }>;
    /** 글 찾기 답에서 고른 글. 홈 피드와 같은 카드 모양 */
    contents?: FeedCard[];
    notices: Array<{ code?: string; message?: string }>;
    contextCoverage: "full" | "partial" | "none";
    targetTopicId: number | null;
  } | null;
  error: { code: string; message: string } | null;
};
/** 오늘 대화 하나 (API-049). 홈에서 연 대화는 anchorContentId 가 null */
export type ChatSessionSummary = {
  sessionId: number; topicId: number; anchorContentId: number | null; title: string | null; lastMessageAt: string; expiresAt: string;
};
/** 대화 메시지 하나 (API-051). 질문 줄은 content, 답 줄은 job (API-053 과 같은 모양) */
export type ChatHistoryMessage = {
  messageId: number; role: "user" | "assistant"; content: string | null; writtenAt: string; job: ChatJob | null;
};
export type NotificationItem = {
  notificationId: number; type: "system_notice" | "topic_new_post" | "recommended_post" | "debate_opened"; title: string; body: string;
  topicId: number | null; contentId: number | null; imageUrl: string | null;
  /** debate_opened만: 열린 토론방 번호 (토론 기능이 켜진 서버만 보낸다) */
  debateId?: number | null;
  isRead: boolean; readAt: string | null; createdAt: string;
};
export type NotificationsResponse = { items: NotificationItem[]; nextCursor: string | null };
export type BookmarksResponse = { items: SavedBookmark[]; nextCursor: string | null };
export type ActivityContentCard = {
  contentId: number; title: string; topicId: number;
  summary: string | null; imageUrl: string | null; sourceName: string | null;
  eyebrow?: string | null;
  productionType: string | null; publishedAt: string | null; subtopicNames: string[];
};
export type LikedContent = ActivityContentCard & { likedAt: string };
export type ViewedContent = ActivityContentCard & { viewedAt: string };
export type LikedContentsResponse = { items: LikedContent[]; nextCursor: string | null };
export type RecentViewsResponse = { items: ViewedContent[]; nextCursor: string | null };
export type ActivityListQuery = { topicId?: number; cursor?: string; limit?: number };
export type InquiryInput = { inquiryType: "service" | "bug"; detail: string };
export type InquiryResponse = { inquiryId: number; status: "received" };
export type ReportInput = { targetType: "content"; targetId: number; reasonCode: "wrong_info" | "spoiler" | "rights" | "inappropriate" | "other"; detail?: string };
export type ReportResponse = { reportId: number; status: "received" };

export type ApiFieldError = { field: string; code: string; message: string };
type ErrorPayload = { code?: string; message?: string; fields?: ApiFieldError[]; requestId?: string };
export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly code: string,
    public readonly fields?: ApiFieldError[],
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export const apiBaseUrl = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000").replace(/\/$/, "");
export const API_UNAUTHORIZED_EVENT = "api:unauthorized";
let csrfToken: string | null = null;
type SharedSessionRequest = { promise: Promise<Session>; controller: AbortController; readers: Set<symbol>; keepAlive: boolean };
let sessionRequest: SharedSessionRequest | null = null;
let sessionVersion = 0;

function query(params: Record<string, string | number | boolean | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  return search.size ? `?${search}` : "";
}

export async function apiRequest<T>(path: string, init: RequestInit = {}, expectedStatus?: number): Promise<T> {
  init.signal?.throwIfAborted();
  const method = (init.method ?? "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD" && !csrfToken && !new Headers(init.headers).has("X-CSRF-Token")) await getSession();
  init.signal?.throwIfAborted();
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (method !== "GET" && method !== "HEAD" && csrfToken && !headers.has("X-CSRF-Token")) headers.set("X-CSRF-Token", csrfToken);
  const version = sessionVersion;
  const response = await fetch(`${apiBaseUrl}${path}`, {
    ...init, headers, credentials: "include", cache: "no-store",
  });
  init.signal?.throwIfAborted();
  if (response.status === 204 && expectedStatus === undefined) return undefined as T;
  const payload: unknown = await response.json().catch(() => null);
  // A cancelled read must not expire a newer session via a late 401 response.
  init.signal?.throwIfAborted();
  if (!response.ok) {
    const error = payload as ErrorPayload | null;
    if (version === sessionVersion) {
      if (response.status === 401 || error?.code === "CSRF_INVALID") csrfToken = null;
      if (response.status === 401 && typeof window !== "undefined") {
        window.dispatchEvent(new Event(API_UNAUTHORIZED_EVENT));
      }
    }
    throw new ApiError(
      error?.message ?? `요청에 실패했습니다. (HTTP ${response.status})`,
      response.status, error?.code ?? "UNKNOWN_ERROR", error?.fields,
    );
  }
  if (expectedStatus !== undefined && response.status !== expectedStatus) {
    throw new ApiError("접수 응답을 확인하지 못했어요.", response.status, "INVALID_RESPONSE");
  }
  return payload as T;
}

export function getSession({ fresh, signal, shared }: Pick<RequestInit, "signal"> & { fresh?: boolean; shared?: boolean } = {}): Promise<Session> {
  if (signal?.aborted) return Promise.reject(signal.reason);
  const version = sessionVersion;
  const read = (requestSignal = signal) => apiRequest<Session>("/api/v1/auth/session", { signal: requestSignal }).then(session => {
    requestSignal?.throwIfAborted();
    if (version === sessionVersion) csrfToken = session.csrfToken;
    return session;
  });
  // A dialog-owned preflight must be cancellable without cancelling shared bootstrap reads.
  if (fresh || (signal && !shared)) return read();
  // Concurrent first reads (including Strict Mode) must share one cookie issuance.
  if (!sessionRequest) {
    const controller = new AbortController();
    const request: SharedSessionRequest = { controller, readers: new Set(), keepAlive: false,
      promise: withRequestDeadline(read, { signal: controller.signal }).finally(() => { if (sessionRequest === request) sessionRequest = null; }) };
    sessionRequest = request;
  }
  const request = sessionRequest;
  if (!signal) { request.keepAlive = true; return request.promise; }
  return new Promise<Session>((resolve, reject) => {
    const reader = Symbol(); request.readers.add(reader);
    const release = () => {
      signal.removeEventListener("abort", cancel);
      request.readers.delete(reader);
      // Strict Mode re-subscribes in the same turn; do not issue two cookies.
      queueMicrotask(() => {
        if (sessionRequest === request && !request.keepAlive && !request.readers.size) {
          sessionRequest = null; request.controller.abort();
        }
      });
    };
    const cancel = () => { release(); reject(signal.reason); };
    signal.addEventListener("abort", cancel, { once: true });
    request.promise.then(
      session => { release(); if (!signal.aborted) resolve(session); },
      error => { release(); reject(error); },
    );
  });
}
export function register(input: RegisterInput): Promise<DevUser> {
  return apiRequest("/api/v1/dev/auth/register", { method: "POST", body: JSON.stringify(input) });
}
export async function login(input: LoginInput): Promise<LoginResponse> {
  const result = await apiRequest<LoginResponse>("/api/v1/dev/auth/login", { method: "POST", body: JSON.stringify(input) });
  invalidateSessionToken(); // Login rotates the HttpOnly session cookie.
  await getSession();
  return result;
}
export async function logout(): Promise<void> {
  await apiRequest<void>("/api/v1/auth/logout", { method: "POST" });
  invalidateSessionToken();
}
export async function requestWithdrawal(csrf: string): Promise<void> {
  await apiRequest("/api/v1/users/me?mode=grace", { method: "DELETE", headers: { "X-CSRF-Token": csrf } }, 202);
  invalidateSessionToken();
}
export async function restoreWithdrawal(csrf: string): Promise<WithdrawalRestoration> {
  const result = await apiRequest<WithdrawalRestoration>(
    "/api/v1/auth/withdrawal-restorations", { method: "POST", headers: { "X-CSRF-Token": csrf } }, 200,
  );
  invalidateSessionToken();
  return result;
}
function invalidateSessionToken() {
  sessionVersion++;
  sessionRequest?.controller.abort();
  sessionRequest = null;
  csrfToken = null;
}
export function getPolicies(signal?: AbortSignal): Promise<PoliciesResponse> { return apiRequest("/api/v1/policies", { signal }); }
export function getConsents(): Promise<ConsentHistoryResponse> {
  return apiRequest("/api/v1/users/me/consents");
}
export function updateConsents(items: ConsentInput[]): Promise<ConsentPatchResponse> {
  return apiRequest("/api/v1/users/me/consents", { method: "PATCH", body: JSON.stringify({ items }) });
}
export function getTopics(options: { q?: string } = {}): Promise<TopicsResponse> {
  return apiRequest(`/api/v1/topics${query(options)}`);
}
export function getSubtopics(
  topicId: number,
  options: { q?: string; cursor?: string; limit?: number } = {},
): Promise<SubtopicsResponse> {
  return apiRequest(`/api/v1/topics/${topicId}/subtopics${query(options)}`);
}
export function getSubtopic(subtopicId: number): Promise<Subtopic> {
  return apiRequest(`/api/v1/subtopics/${subtopicId}`);
}
export async function onboard(input: OnboardingInput): Promise<OnboardingResponse> {
  const result = await apiRequest<OnboardingResponse>("/api/v1/onboarding", { method: "POST", body: JSON.stringify(input) });
  invalidateSessionToken(); // Onboarding rotates the cookie; the next write reloads its CSRF token.
  return result;
}
export function getProfile(options: { signal?: AbortSignal } = {}): Promise<Profile> {
  return apiRequest("/api/v1/users/me", { signal: options.signal });
}
export function updateProfile(input: { nickname: string; profileImageId?: null } | { nickname?: string; profileImageId: null }): Promise<Profile> {
  return apiRequest("/api/v1/users/me", { method: "PATCH", body: JSON.stringify(input) });
}
/** 프로필 사진 올리기 (2026-12-05): 본문은 JSON 이 아니라 사진 파일 그대로. 서버가 256px 정사각형으로 다시 만든다. */
export function uploadProfileImage(photo: Blob): Promise<Profile> {
  return apiRequest("/api/v1/users/me/profile-image", { method: "PUT", body: photo, headers: { "Content-Type": photo.type } });
}
export function getMyTopics(options: { includeDeleted?: boolean } = {}, init: Pick<RequestInit, "signal"> = {}): Promise<MyTopicsResponse> {
  return apiRequest(`/api/v1/me/topics${query(options)}`, init);
}
export function addMyTopic(topicId: number, subtopicIds: number[]): Promise<{ topic: MyTopic }> {
  return apiRequest("/api/v1/me/topics", { method: "POST", body: JSON.stringify({ topicId, subtopicIds }) });
}
export function getMySubtopics(topicId: number): Promise<MySubtopicsResponse> {
  return apiRequest(`/api/v1/me/topics/${topicId}/subtopics`);
}
export function subscribeSubtopic(topicId: number, subtopicId: number): Promise<{ topicId: number; subtopicId: number; subscribed: boolean }> {
  return apiRequest(`/api/v1/me/topics/${topicId}/subtopics/${subtopicId}`, { method: "PUT" });
}
export function unsubscribeSubtopic(topicId: number, subtopicId: number): Promise<void> {
  return apiRequest<void>(`/api/v1/me/topics/${topicId}/subtopics/${subtopicId}`, { method: "DELETE" });
}
export function getFeed(
  topicId: number, options: { subtopicId?: number; cursor?: string; limit?: number } = {},
  init: Pick<RequestInit, "signal"> = {},
): Promise<FeedResponse> {
  return apiRequest(`/api/v1/topics/${topicId}/feed${query(options)}`, init);
}
export function searchFeed(topicId: number, q: string, init: Pick<RequestInit, "signal"> = {}, workId?: number): Promise<FeedSearchResponse> {
  return apiRequest(`/api/v1/topics/${topicId}/search${query({ q, workId })}`, init);
}
export function searchWorks(topicId: number, q: string, init: Pick<RequestInit, "signal"> = {}): Promise<WorkSuggestionsResponse> {
  return apiRequest(`/api/v1/topics/${topicId}/search/works${query({ q })}`, init);
}
export function getContent(contentId: number, topicId: number, init: Pick<RequestInit, "signal"> = {}): Promise<ContentDetail> {
  return apiRequest(`/api/v1/contents/${contentId}${query({ topicId })}`, init);
}
export function setPreference(contentId: number, topicId: number, value: Preference, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<PreferenceResponse> {
  return apiRequest(`/api/v1/contents/${contentId}/preference`, { ...init, method: "PUT", body: JSON.stringify({ topicId, value }) });
}
export function clearPreference(contentId: number, topicId: number, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<void> {
  return apiRequest<void>(`/api/v1/contents/${contentId}/preference${query({ topicId })}`, { ...init, method: "DELETE" });
}
export function likeContent(contentId: number, topicId: number, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<{ contentId: number; liked: boolean }> {
  return apiRequest(`/api/v1/contents/${contentId}/like`, { ...init, method: "PUT", body: JSON.stringify({ topicId }) });
}
export function unlikeContent(contentId: number, topicId: number, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<void> {
  return apiRequest<void>(`/api/v1/contents/${contentId}/like${query({ topicId })}`, { ...init, method: "DELETE" });
}
export function bookmarkContent(contentId: number, topicId: number, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<BookmarkResponse> {
  return apiRequest(`/api/v1/contents/${contentId}/bookmark`, { ...init, method: "PUT", body: JSON.stringify({ topicId }) });
}
export function unbookmarkContent(contentId: number, topicId: number, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<void> {
  return apiRequest<void>(`/api/v1/contents/${contentId}/bookmark${query({ topicId })}`, { ...init, method: "DELETE" });
}
export function getBookmarks(
  options: { q?: string; topicId?: number; cursor?: string; limit?: number } = {},
  init: Pick<RequestInit, "signal"> = {},
): Promise<BookmarksResponse> {
  return apiRequest(`/api/v1/users/me/bookmarks${query(options)}`, init);
}
export function getMyLikes(options: ActivityListQuery = {}, init: Pick<RequestInit, "signal"> = {}): Promise<LikedContentsResponse> {
  return apiRequest(`/api/v1/users/me/likes${query(options)}`, init);
}
export function getMyRecentViews(options: ActivityListQuery = {}, init: Pick<RequestInit, "signal"> = {}): Promise<RecentViewsResponse> {
  return apiRequest(`/api/v1/users/me/recent-views${query(options)}`, init);
}
export function submitInquiry(input: InquiryInput, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<InquiryResponse> {
  return apiRequest("/api/v1/inquiries", { ...init, method: "POST", body: JSON.stringify(input) }, 201);
}
export function submitReport(input: ReportInput, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<ReportResponse> {
  return apiRequest("/api/v1/reports", { ...init, method: "POST", body: JSON.stringify(input) }, 201);
}
export function createChatSession(topicId: number, anchorContentId?: number): Promise<ChatSessionResponse> {
  return apiRequest("/api/v1/chat/sessions", { method: "POST", body: JSON.stringify({ topicId, anchorContentId }) });
}
export function sendChatMessage(sessionId: number, content: string, clientMessageId: string): Promise<{ userMessageId: number; jobId: number; status: string }> {
  const validationError = aiQuestionError(content);
  if (validationError) return Promise.reject(new Error(validationError));
  return apiRequest(`/api/v1/chat/sessions/${sessionId}/messages`, { method: "POST", body: JSON.stringify({ content: content.trim(), clientMessageId }) });
}
export function getChatJob(jobId: number): Promise<ChatJob> {
  return apiRequest(`/api/v1/chat/jobs/${jobId}`);
}
/** 내 오늘 AI 대화 목록 (API-049). 대화는 다음 날 0시(한국)에 끝나서 어제 대화는 나오지 않는다 */
export function listChatSessions(): Promise<{ items: ChatSessionSummary[] }> {
  return apiRequest("/api/v1/chat/sessions");
}
/** AI 대화 메시지 목록 (API-051), 오래된 순 */
export function getChatMessages(sessionId: number): Promise<{ sessionId: number; items: ChatHistoryMessage[] }> {
  return apiRequest(`/api/v1/chat/sessions/${sessionId}/messages`);
}
export function getNotifications({ cursor, limit = 50, unreadOnly, signal }: {
  cursor?: string; limit?: number; unreadOnly?: boolean; signal?: AbortSignal;
} = {}): Promise<NotificationsResponse> {
  return apiRequest(`/api/v1/users/me/notifications${query({ cursor, limit, unreadOnly })}`, { signal });
}
export function getUnreadNotificationCount(signal?: AbortSignal): Promise<{ unreadCount: number }> {
  return apiRequest("/api/v1/users/me/notifications/unread-count", { signal });
}
export function markNotificationRead(notificationId: number, init: Pick<RequestInit, "signal" | "headers"> = {}): Promise<{ notificationId: number; isRead: boolean; readAt: string | null }> {
  return apiRequest(`/api/v1/users/me/notifications/${notificationId}`, { ...init, method: "PATCH", body: JSON.stringify({ isRead: true }) });
}
