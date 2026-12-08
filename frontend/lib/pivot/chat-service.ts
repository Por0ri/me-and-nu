import {
  createChatSession, getChatJob, getChatMessages, getMyTopics, listChatSessions, sendChatMessage,
  type ChatHistoryMessage, type ChatJob, type FeedCard,
} from "@/lib/api";
import { aiQuestionError } from "@/lib/ai-question";
import { requirePivotApi } from "./services";
import { mapFeedCard } from "./home-service";
import { mapCoverImage } from "./carousel-data";
import { activeTopicId, isPositiveId } from "./service-data";
import type { SavedCard } from "./saved";

/** 챗봇을 연 곳. 홈은 우리 글 찾기, 상세는 지금 보는 글이 기준이다. */
export type ChatPlace = { kind: "home" } | { kind: "detail"; topicId: number; contentId: number };
export type ChatFact = { name: string; url: string };
export type ChatAnswer = {
  text: string;
  /** 글 찾기 답에서 고른 글 (고른 순서) */
  cards: SavedCard[];
  /** 답에 참고한 우리 글 (보고 있는 글 · 카드로 이미 보인 글은 뺀다) */
  references: SavedCard[];
  /** 정보사전 근거 */
  facts: ChatFact[];
  /** 자료 부족 같은 안내 문구 */
  notes: string[];
};
export type ChatTurn =
  | { id: number; role: "user"; text: string }
  | { id: number; role: "assistant"; status: "pending" }
  | { id: number; role: "assistant"; status: "answered"; answer: ChatAnswer }
  | { id: number; role: "assistant"; status: "error"; message: string; question: string };
export type ChatSnapshot = {
  readonly turns: readonly ChatTurn[]; readonly busy: boolean;
  /** 서버에서 오늘 대화를 불러오는 중 (이때는 질문을 받지 않는다) */
  readonly loading: boolean;
  readonly aiNotice: string;
};
export type ChatApi = {
  createChatSession: typeof createChatSession;
  sendChatMessage: typeof sendChatMessage;
  getChatJob: typeof getChatJob;
  getMyTopics: typeof getMyTopics;
  listChatSessions: typeof listChatSessions;
  getChatMessages: typeof getChatMessages;
};
export type ChatConversation = {
  snapshot(): ChatSnapshot;
  subscribe(listener: () => void): () => void;
  ask(question: string): Promise<void>;
  /** 이 곳의 오늘 대화를 서버에서 다시 채운다. 창을 열 때마다 부른다. */
  restore(): Promise<void>;
};

export const POLL_INTERVAL_MS = 800;
// 답은 보통 6~10초. LLM 이 느린 날도 기다리되 끝없이 기다리지는 않는다.
export const ANSWER_TIMEOUT_MS = 40_000;
// 대화 창 맨 위 안내 두 줄 (2026-12-04 사용자 문구, 줄바꿈 그대로 보임). 서버 세션 응답의 aiNotice 는 옛 문구라 화면에서는 이 글을 쓴다.
// 둘째 줄대로 대화는 한국 시각 자정에 끝나서 다음 날에는 다시 불러오지 않는다 (2026-12-07).
// 서버에 남은 글은 매시 7분 45초 정리 작업이 비운다 (backend/app/services/chat_purge_service.py). 개인정보 처리방침 (챗봇 대화 30일 보관) 수정은 따로 남아 있다.
export const DEFAULT_AI_NOTICE = "AI 답변에는 부정확한 정보가 포함될 수 있으니 출처를 확인해주세요.\n대화 기록은 매일 자정에 삭제돼요.";

class ChatTimeout extends Error {}

/** 화면에 보일 오류 문구. 답 말투(반말)에 맞춘다. */
export function chatErrorMessage(error: unknown): string {
  if (error instanceof ChatTimeout) return "답이 너무 늦어. 다시 물어봐 줘.";
  const status = typeof error === "object" && error !== null && "status" in error ? (error as { status: unknown }).status : undefined;
  if (status === 429) {
    const code = typeof error === "object" && error !== null && "code" in error ? (error as { code: unknown }).code : undefined;
    // 모든 사용자를 합친 하루 상한에 닿았을 때는 그 사람 탓이 아니라서 문구를 따로 둔다
    if (code === "CHAT_SERVICE_DAILY_LIMIT") return "오늘은 챗봇이 쉬는 중이야. 내일 다시 물어봐 줘.";
    return "오늘 물어볼 수 있는 질문을 다 썼어. 내일 다시 물어봐.";
  }
  if (status === 401) return "로그인이 끝났어. 다시 로그인하고 물어봐 줘.";
  if (status === 403 || status === 404) return "지금 화면에서는 물어볼 수 없어. 홈에서 다시 열어 줘.";
  if (typeof status === "number") return "지금은 답을 가져오지 못했어. 잠시 뒤에 다시 물어봐 줘.";
  const { name, message } = typeof error === "object" && error !== null ? error as { name?: unknown; message?: unknown } : {};
  // fetch 는 연결이 끊기면 TypeError 를 던진다.
  if (name === "TypeError") return "인터넷 연결을 확인하고 다시 물어봐 줘.";
  if (typeof message === "string" && message.trim()) return message;
  return "지금은 답을 가져오지 못했어. 잠시 뒤에 다시 물어봐 줘.";
}

/** 고른 글 카드: 홈 피드 카드와 같은 검사를 거친 뒤 작은 목록 카드로 바꾼다. */
export function mapChatCard(card: FeedCard, topicId: number): SavedCard {
  const home = mapFeedCard(card, topicId);
  const cover = home.slides[0];
  const eyebrow = cover && typeof cover.eyebrow === "string" && cover.eyebrow.trim() ? cover.eyebrow : undefined;
  return {
    postId: home.id, contentId: home.detailContentId, topicId, title: home.title,
    image: mapCoverImage(card.imageUrl, home.title, card.id, topicId) ?? cover?.image,
    summary: typeof card.summary === "string" ? card.summary.trim() || undefined : undefined,
    eyebrow,
  };
}

function safeUrl(value: unknown): string | null {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    return (url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

/** 완료된 답을 화면 모양으로 바꾼다. 잘못된 카드 · 근거는 그것만 빼고 답은 살린다. */
export function mapChatAnswer(result: NonNullable<ChatJob["result"]>, topicId: number, anchorContentId?: number): ChatAnswer {
  const text = typeof result.content === "string" ? result.content.trim() : "";
  const cards: SavedCard[] = [];
  for (const card of Array.isArray(result.contents) ? result.contents : []) {
    try { cards.push(mapChatCard(card, topicId)); } catch { /* 이 카드만 뺀다 */ }
  }
  const shown = new Set(cards.map(card => card.contentId));
  if (anchorContentId !== undefined) shown.add(String(anchorContentId));
  const references: SavedCard[] = [];
  for (const source of Array.isArray(result.sources) ? result.sources : []) {
    if (!source || !isPositiveId(source.contentId) || typeof source.title !== "string" || !source.title.trim()) continue;
    const contentId = String(source.contentId);
    if (shown.has(contentId)) continue;
    shown.add(contentId);
    references.push({ postId: contentId, contentId, topicId, title: source.title.trim() });
  }
  const facts: ChatFact[] = [];
  const urls = new Set<string>();
  for (const fact of Array.isArray(result.factSources) ? result.factSources : []) {
    const url = safeUrl(fact?.url);
    if (!url || urls.has(url) || typeof fact.name !== "string" || !fact.name.trim()) continue;
    urls.add(url);
    facts.push({ name: fact.name.trim(), url });
  }
  const notes = (Array.isArray(result.notices) ? result.notices : [])
    .map(notice => typeof notice?.message === "string" ? notice.message.trim() : "")
    .filter(Boolean);
  return { text: text || "답을 비워 보냈어. 다시 물어봐 줘.", cards, references, facts, notes };
}

const browserApi: ChatApi = { createChatSession, sendChatMessage, getChatJob, getMyTopics, listChatSessions, getChatMessages };
const wait = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms));
const ANSWER_FAILED = "답을 만들지 못했어. 다시 물어봐 줘.";

/** 한 곳(홈 · 글 하나)의 대화. 시트를 닫았다 열어도 이어지고, 닫은 사이에 온 답도 남는다.
 *  창을 열 때마다 서버의 오늘 대화로 다시 채워서, 새로고침하거나 다른 기기에서 열어도 그날 대화가 보이고 자정이 지나면 비워진다. */
export function createChatConversation(place: ChatPlace, deps: {
  api?: ChatApi; guard?: () => void; sleep?: (ms: number) => Promise<void>; now?: () => number; newId?: () => string;
} = {}): ChatConversation {
  const api = deps.api ?? browserApi, guard = deps.guard ?? requirePivotApi, sleep = deps.sleep ?? wait;
  const now = deps.now ?? (() => Date.now()), newId = deps.newId ?? (() => crypto.randomUUID());
  const anchor = place.kind === "detail" ? place.contentId : undefined;
  let state: ChatSnapshot = { turns: [], busy: false, loading: false, aiNotice: DEFAULT_AI_NOTICE };
  let session: { sessionId: number; topicId: number } | null = null;
  let nextId = 1;
  const listeners = new Set<() => void>();
  function update(next: Partial<ChatSnapshot>) {
    state = { ...state, ...next };
    for (const listener of listeners) listener();
  }
  function replace(id: number, turn: ChatTurn) {
    update({ turns: state.turns.map(item => item.id === id ? turn : item) });
  }
  function answered(id: number, result: NonNullable<ChatJob["result"]>, topic: number): ChatTurn {
    return { id, role: "assistant", status: "answered", answer: mapChatAnswer(result, topic, anchor) };
  }
  function failed(id: number, error: unknown, question: string): ChatTurn {
    return { id, role: "assistant", status: "error", message: chatErrorMessage(error), question };
  }
  /** 서버가 준 메시지를 화면 차례로 바꾼다. 맨 끝 답이 아직 만드는 중이면 그 작업도 돌려준다. */
  function toTurns(messages: readonly ChatHistoryMessage[], topic: number) {
    const turns: ChatTurn[] = [];
    const jobs = new Map<number, { jobId: number; question: string }>();
    let question = "";
    for (const message of messages) {
      if (message?.role === "user") {
        question = typeof message.content === "string" ? message.content : "";
        turns.push({ id: nextId++, role: "user", text: question });
        continue;
      }
      const job = message?.role === "assistant" ? message.job : null;
      if (!job) continue;
      const id = nextId++;
      if (job.status === "completed" && job.result) turns.push(answered(id, job.result, topic));
      else if (job.status === "processing" && isPositiveId(job.jobId)) {
        turns.push({ id, role: "assistant", status: "pending" });
        jobs.set(id, { jobId: job.jobId, question });
      } else turns.push(failed(id, new Error(ANSWER_FAILED), question));
    }
    // 만드는 중인 답은 맨 끝 것만 이어서 기다린다. 중간에 멈춘 답은 늦은 답으로 보여 다시 물을 수 있게 한다.
    const last = turns.at(-1);
    const waiting = last && jobs.has(last.id) ? { id: last.id, ...jobs.get(last.id)! } : null;
    return {
      turns: turns.map(turn => turn !== last && jobs.has(turn.id) ? failed(turn.id, new ChatTimeout(), jobs.get(turn.id)!.question) : turn),
      waiting,
    };
  }
  async function topicId(): Promise<number> {
    if (place.kind === "detail") return place.topicId;
    const topic = activeTopicId(await api.getMyTopics());
    if (!topic) throw new Error("구독한 분야가 없어서 물어볼 수 없어.");
    return topic;
  }
  async function openSession(): Promise<{ sessionId: number; topicId: number }> {
    const topic = await topicId();
    const created = await api.createChatSession(topic, place.kind === "detail" ? place.contentId : undefined);
    if (!created || !isPositiveId(created.sessionId)) throw new Error("대화를 시작하지 못했어. 다시 물어봐 줘.");
    session = { sessionId: created.sessionId, topicId: topic };
    return session;
  }
  async function send(question: string) {
    let current = session ?? await openSession();
    try {
      return { current, accepted: await api.sendChatMessage(current.sessionId, question, newId()) };
    } catch (error) {
      // 대화가 만료됐거나 계정이 바뀌면 예전 대화는 404 가 된다. 새 대화로 한 번만 다시 보낸다.
      if (!(typeof error === "object" && error !== null && (error as { status?: unknown }).status === 404)) throw error;
      session = null;
      current = await openSession();
      return { current, accepted: await api.sendChatMessage(current.sessionId, question, newId()) };
    }
  }
  async function answer(jobId: number) {
    const deadline = now() + ANSWER_TIMEOUT_MS;
    while (now() < deadline) {
      await sleep(POLL_INTERVAL_MS);
      const job = await api.getChatJob(jobId);
      if (job?.status === "completed" && job.result) return job.result;
      if (job?.status === "failed") throw new Error(ANSWER_FAILED);
    }
    throw new ChatTimeout();
  }
  return {
    snapshot: () => state,
    subscribe(listener) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    async ask(raw) {
      const question = raw.trim();
      const invalid = aiQuestionError(question);
      if (state.busy || state.loading || invalid) return;
      const userTurn: ChatTurn = { id: nextId++, role: "user", text: question };
      const pendingId = nextId++;
      update({ busy: true, turns: [...state.turns, userTurn, { id: pendingId, role: "assistant", status: "pending" }] });
      try {
        guard();
        const { current, accepted } = await send(question);
        if (!accepted || !isPositiveId(accepted.jobId)) throw new Error("질문을 보내지 못했어. 다시 물어봐 줘.");
        replace(pendingId, answered(pendingId, await answer(accepted.jobId), current.topicId));
      } catch (error) {
        replace(pendingId, failed(pendingId, error, question));
      } finally {
        update({ busy: false });
      }
    },
    async restore() {
      // 답을 기다리는 중이면 지금 화면이 서버보다 앞서 있으니 그대로 둔다.
      if (state.busy || state.loading) return;
      update({ loading: true });
      let waiting: { id: number; jobId: number; question: string; topic: number } | null = null;
      try {
        guard();
        const topic = await topicId();
        const listed = await api.listChatSessions();
        const found = (Array.isArray(listed?.items) ? listed.items : []).find(item => item?.topicId === topic
          && (item.anchorContentId ?? undefined) === anchor && isPositiveId(item.sessionId));
        if (!found) {
          // 오늘 이 곳에서 나눈 대화가 없다 (처음이거나 자정이 지났다). 화면만 비우고, 예전 대화로 질문하면 서버가 404 를 줘서 새 대화를 연다.
          update({ turns: [] });
        } else {
          const history = await api.getChatMessages(found.sessionId);
          const restored = toTurns(Array.isArray(history?.items) ? history.items : [], topic);
          session = { sessionId: found.sessionId, topicId: topic };
          waiting = restored.waiting && { ...restored.waiting, topic };
          update({ turns: restored.turns, busy: waiting !== null });
        }
      } catch {
        // 불러오지 못하면 지금 화면을 그대로 둔다. 질문은 계속 할 수 있다.
      } finally {
        update({ loading: false });
      }
      if (!waiting) return;
      const { id, jobId, question, topic } = waiting;
      try {
        replace(id, answered(id, await answer(jobId), topic));
      } catch (error) {
        replace(id, failed(id, error, question));
      } finally {
        update({ busy: false });
      }
    },
  };
}

const conversations = new Map<string, ChatConversation>();

/** 같은 곳의 대화는 페이지를 새로 열기 전까지 하나만 쓴다. */
export function chatConversation(place: ChatPlace): ChatConversation {
  const key = place.kind === "home" ? "home" : `${place.topicId}:${place.contentId}`;
  let conversation = conversations.get(key);
  if (!conversation) {
    conversation = createChatConversation(place);
    conversations.set(key, conversation);
  }
  return conversation;
}
