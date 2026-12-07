const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

const root = path.join(__dirname, '..');
class ApiError extends Error {
  constructor(message, status, code) { super(message); this.status = status; this.code = code; }
}
const modules = new Map();
function load(relative) {
  if (modules.has(relative)) return modules.get(relative).exports;
  const mod = { exports: {} };
  modules.set(relative, mod);
  const output = ts.transpileModule(fs.readFileSync(path.join(root, relative), 'utf8'), { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
  } }).outputText;
  vm.runInNewContext(output, { module: mod, exports: mod.exports, AbortController, URL, setTimeout, clearTimeout, crypto: globalThis.crypto,
    require(name) {
      if (name === '@/lib/api') return { ApiError, apiBaseUrl: 'http://localhost:8100' };
      if (name === './services') return { requirePivotApi() {} };
      if (name === 'react' || name === 'react/jsx-runtime') return require(name);
      if (name.endsWith('.module.css')) return { default: new Proxy({}, { get: (_, key) => String(key) }), __esModule: true };
      const file = name.startsWith('@/') ? name.slice(2) : path.join(path.dirname(relative), name);
      return load(file + (fs.existsSync(path.join(root, file + '.tsx')) ? '.tsx' : '.ts'));
    },
  });
  return mod.exports;
}
const chat = load('lib/pivot/chat-service.ts');
const { ChatSheet, HOME_CHAT_COPY, DETAIL_CHAT_COPY } = load('components/pivot/chat-sheet.tsx');
const { HomeAIChat } = load('components/pivot/home-ai-chat.tsx');

// The modules run in a separate VM realm; compare their values as plain JSON.
const plain = value => JSON.parse(JSON.stringify(value));
const feedCard = (id, extra = {}) => ({
  kind: 'content', id, topicId: 2, recommendationId: null, title: `글 ${id}`, productionType: 'ai', summary: `요약 ${id}`,
  imageUrl: null, sourceName: '에이전트', sourceUrl: 'https://example.com/' + id, publishedAt: '2026-11-13T00:00:00Z',
  saved: false, savedItemId: null, recommendationReason: null, seen: false, isPromotional: false, notices: [],
  myReaction: { liked: false, preference: null }, ...extra,
});
const result = (extra = {}) => ({ type: 'answer', messageId: 9, content: '판타지도 결이 좀 달라.', sources: [], factSources: [],
  contents: [], notices: [], contextCoverage: 'full', targetTopicId: null, ...extra });

test('answer keeps picked cards in order and drops only the broken ones', () => {
  const answer = chat.mapChatAnswer(result({ contents: [
    feedCard(7, { imageUrl: '/api/v1/contents/7/slides/1/image?topicId=2' }), feedCard(8, { topicId: 3 }), feedCard(5, { title: ' ' }), feedCard(4),
  ] }), 2);
  assert.deepEqual(plain(answer.cards.map(card => card.contentId)), ['7', '4']);
  assert.deepEqual(plain(answer.cards[0].image), { src: 'http://localhost:8100/api/v1/contents/7/slides/1/image?topicId=2', alt: '글 7', protected: true });
  assert.equal(answer.cards[1].summary, '요약 4');
  assert.equal(answer.text, '판타지도 결이 좀 달라.');
});

test('references skip the open post and posts already shown as cards; unsafe fact links are dropped', () => {
  const answer = chat.mapChatAnswer(result({
    contents: [feedCard(7)],
    sources: [{ contentId: 3, title: '보고 있는 글', url: '' }, { contentId: 7, title: '카드 글', url: '' }, { contentId: 11, title: '참고 글', url: '' }],
    factSources: [{ name: 'AniList', url: 'https://anilist.co/anime/1' }, { name: '같은 주소', url: 'https://anilist.co/anime/1' },
      { name: '스크립트', url: 'javascript:alert(1)' }, { name: '위키데이터', url: 'https://www.wikidata.org/wiki/Q1' }],
    notices: [{ code: 'EVIDENCE_INSUFFICIENT', message: '확인된 자료가 부족해서 단정하진 않았어.' }],
  }), 2, 3);
  assert.deepEqual(plain(answer.references.map(card => [card.contentId, card.title])), [['11', '참고 글']]);
  assert.deepEqual(plain(answer.facts.map(fact => fact.name)), ['AniList', '위키데이터']);
  assert.deepEqual(plain(answer.notes), ['확인된 자료가 부족해서 단정하진 않았어.']);
});

function fakeApi(jobs, { topics = [{ id: 2, code: 'anime', status: 'active', deletedAt: null }], sendErrors = [], sessions = [], history = {} } = {}) {
  const calls = [];
  return { calls, api: {
    async getMyTopics() { calls.push(['topics']); return { topics }; },
    async createChatSession(topicId, anchor) { calls.push(['session', topicId, anchor]); return { sessionId: 40 + calls.length, topicId, anchorContentId: anchor ?? null, aiNotice: 'AI 안내' }; },
    async sendChatMessage(sessionId, content) {
      calls.push(['send', sessionId, content]);
      const error = sendErrors.shift(); if (error) throw error;
      return { userMessageId: 1, jobId: 77, status: 'processing' };
    },
    async getChatJob(jobId) { calls.push(['job', jobId]); return jobs.shift(); },
    // 오늘 대화 목록 (API-049) · 메시지 목록 (API-051). sessions 에 오류를 넣으면 불러오기가 실패한다
    async listChatSessions() { calls.push(['list']); if (sessions instanceof Error) throw sessions; return { items: sessions }; },
    async getChatMessages(sessionId) { calls.push(['messages', sessionId]); return { sessionId, items: history[sessionId] ?? [] }; },
  } };
}
const deps = (api, clock = { now: 0 }) => ({ api, guard() {}, sleep: async ms => { clock.now += ms; }, now: () => clock.now, newId: () => 'id' });

test('home question finds the active Topic, waits for the job and keeps the conversation', async () => {
  const { api, calls } = fakeApi([{ status: 'processing' }, { status: 'completed', result: result({ contents: [feedCard(7)] }) }]);
  const conversation = chat.createChatConversation({ kind: 'home' }, deps(api));
  const seen = [];
  conversation.subscribe(() => seen.push(conversation.snapshot().busy));
  await conversation.ask('  판타지 애니 찾아줘 ');
  const { turns, busy, aiNotice } = conversation.snapshot();
  assert.deepEqual(calls.map(call => call[0]), ['topics', 'session', 'send', 'job', 'job']);
  assert.deepEqual(calls[1], ['session', 2, undefined]);
  assert.equal(calls[2][2], '판타지 애니 찾아줘');
  assert.equal(busy, false); assert.ok(seen.includes(true));
  // 화면 안내는 서버 세션의 옛 aiNotice ('AI 안내') 대신 2026-12-04 사용자 문구 두 줄을 쓴다.
  assert.equal(aiNotice, 'AI 답변에는 부정확한 정보가 포함될 수 있으니 출처를 확인해주세요.\n대화 기록은 매일 자정에 삭제돼요.');
  assert.match(fs.readFileSync(path.join(root, 'components/pivot/chat.module.css'), 'utf8'), /\.aiNotice \{[^}]*white-space: pre-line;/, 'the line break shows on screen');
  assert.deepEqual(plain(turns.map(turn => turn.role === 'user' ? turn.text : turn.status)), ['판타지 애니 찾아줘', 'answered']);
  assert.deepEqual(plain(turns[1].answer.cards.map(card => card.contentId)), ['7']);
  await conversation.ask('더 보여줘');
  assert.equal(calls.filter(call => call[0] === 'session').length, 1, 'the same session continues');
});

test('detail question uses the open post as the anchor and never asks for Topics', async () => {
  const { api, calls } = fakeApi([{ status: 'completed', result: result() }]);
  await chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api)).ask('이 글 핵심만 알려줘');
  assert.deepEqual(calls.slice(0, 2), [['session', 2, 3], ['send', 41, '이 글 핵심만 알려줘']]);
});

test('an expired session is replaced once', async () => {
  const { api, calls } = fakeApi([{ status: 'completed', result: result() }], { sendErrors: [new ApiError('gone', 404, 'CHAT_SESSION_NOT_FOUND')] });
  const conversation = chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api));
  await conversation.ask('질문');
  assert.deepEqual(calls.map(call => call[0]), ['session', 'send', 'session', 'send', 'job']);
  assert.equal(conversation.snapshot().turns[1].status, 'answered');
});

test('limits, failures and slow answers become retryable messages', async () => {
  const cases = [
    [fakeApi([], { sendErrors: [new ApiError('limit', 429, 'CHAT_DAILY_LIMIT')] }).api, '오늘 물어볼 수 있는 질문을 다 썼어. 내일 다시 물어봐.'],
    [fakeApi([], { sendErrors: [new ApiError('limit', 429, 'CHAT_SERVICE_DAILY_LIMIT')] }).api, '오늘은 챗봇이 쉬는 중이야. 내일 다시 물어봐 줘.'],
    [fakeApi([{ status: 'failed', error: { code: 'GENERATION_FAILED', message: '실패' } }]).api, '답을 만들지 못했어. 다시 물어봐 줘.'],
    [fakeApi(Array.from({ length: 60 }, () => ({ status: 'processing' }))).api, '답이 너무 늦어. 다시 물어봐 줘.'],
    [fakeApi([], { sendErrors: [new TypeError('Failed to fetch')] }).api, '인터넷 연결을 확인하고 다시 물어봐 줘.'],
  ];
  for (const [api, message] of cases) {
    const conversation = chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api));
    await conversation.ask('질문');
    const turn = conversation.snapshot().turns[1];
    assert.equal(turn.status, 'error'); assert.equal(turn.message, message); assert.equal(turn.question, '질문');
    assert.equal(conversation.snapshot().busy, false);
  }
});

test('blank, too long and overlapping questions are not sent', async () => {
  let release;
  const { api, calls } = fakeApi([]);
  api.getChatJob = () => new Promise(resolve => { release = resolve; });
  const conversation = chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api));
  await conversation.ask('   ');
  await conversation.ask('가'.repeat(501));
  const first = conversation.ask('첫 질문');
  await new Promise(resolve => setTimeout(resolve, 0));
  await conversation.ask('겹친 질문');
  release({ status: 'completed', result: result() });
  await first;
  assert.deepEqual(calls.filter(call => call[0] === 'send').map(call => call[2]), ['첫 질문']);
});

// ---------- 오늘 대화 다시 불러오기 (2026-12-07): 같은 날에는 새로고침해도 보이고, 자정이 지나면 비워진다 ----------
const today = (sessionId, anchorContentId = null) => ({ sessionId, topicId: 2, anchorContentId, title: '질문',
  lastMessageAt: '2026-12-07T03:00:00Z', expiresAt: '2026-12-07T15:00:00Z' });
const asked = (messageId, content) => ({ messageId, role: 'user', content, writtenAt: '2026-12-07T03:00:00Z', job: null });
const replied = (messageId, job) => ({ messageId, role: 'assistant', content: null, writtenAt: '2026-12-07T03:00:00Z',
  job: { jobId: messageId, result: null, error: null, ...job } });
const shown = turns => plain(turns.map(turn => turn.role === 'user' ? turn.text : turn.status));

test("restore fills today's home conversation and the next question continues it", async () => {
  const { api, calls } = fakeApi([{ status: 'completed', result: result() }], {
    sessions: [today(51, 3), today(50)],
    history: { 50: [asked(1, '체인소맨 같은 애니 찾아줘'), replied(2, { status: 'completed', result: result({ contents: [feedCard(7)] }) }),
      asked(3, '실패한 질문'), replied(4, { status: 'failed', error: { code: 'GENERATION_FAILED', message: '실패' } })] },
  });
  const conversation = chat.createChatConversation({ kind: 'home' }, deps(api));
  const loading = [];
  conversation.subscribe(() => loading.push(conversation.snapshot().loading));
  await conversation.restore();
  const { turns, busy } = conversation.snapshot();
  assert.deepEqual(calls, [['topics'], ['list'], ['messages', 50]], 'the home conversation, not the one of post 3');
  assert.deepEqual(shown(turns), ['체인소맨 같은 애니 찾아줘', 'answered', '실패한 질문', 'error']);
  assert.deepEqual(plain(turns[1].answer.cards.map(card => card.contentId)), ['7']);
  assert.equal(turns[3].message, '답을 만들지 못했어. 다시 물어봐 줘.'); assert.equal(turns[3].question, '실패한 질문');
  assert.equal(busy, false); assert.ok(loading.includes(true)); assert.equal(conversation.snapshot().loading, false);
  await conversation.ask('하나 더 찾아줘');
  assert.deepEqual(calls.slice(3), [['send', 50, '하나 더 찾아줘'], ['job', 77]], 'no new session: the same conversation goes on');
  assert.deepEqual(shown(conversation.snapshot().turns).slice(-2), ['하나 더 찾아줘', 'answered']);
});

test('detail restore picks only the conversation of the open post and never asks for Topics', async () => {
  const { api, calls } = fakeApi([], { sessions: [today(52, 4), today(51, 3), today(50)], history: { 51: [asked(5, '이 글 핵심만 알려줘')] } });
  const conversation = chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api));
  await conversation.restore();
  assert.deepEqual(calls, [['list'], ['messages', 51]]);
  assert.deepEqual(shown(conversation.snapshot().turns), ['이 글 핵심만 알려줘']);
});

test('with no conversation today the sheet stays empty and the first question opens a new session', async () => {
  const { api, calls } = fakeApi([{ status: 'completed', result: result() }], { sessions: [today(51, 3)] });
  const conversation = chat.createChatConversation({ kind: 'home' }, deps(api));
  await conversation.restore();
  assert.deepEqual(plain(conversation.snapshot().turns), []);
  await conversation.ask('판타지 애니 찾아줘');
  assert.deepEqual(calls.map(call => call[0]), ['topics', 'list', 'topics', 'session', 'send', 'job']);
});

test('after midnight the server lists no conversation, so the next open shows an empty sheet', async () => {
  const sessions = [today(41, 3)];
  const { api } = fakeApi([], { sessions, history: { 41: [asked(1, '어제 질문'), replied(2, { status: 'completed', result: result() })] } });
  const conversation = chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api));
  await conversation.restore();
  assert.deepEqual(shown(conversation.snapshot().turns), ['어제 질문', 'answered']);
  sessions.length = 0; // 자정: 대화가 끝나 목록에서 빠진다
  await conversation.restore();
  assert.deepEqual(plain(conversation.snapshot().turns), []);
});

test('an answer still being made when the page reloaded is followed to the end', async () => {
  const { api, calls } = fakeApi([{ status: 'processing' }, { status: 'completed', result: result({ content: '이어서 받은 답' }) }], {
    sessions: [today(50)], history: { 50: [asked(1, '방금 한 질문'), replied(2, { status: 'processing' })] },
  });
  const conversation = chat.createChatConversation({ kind: 'home' }, deps(api));
  const busy = [];
  conversation.subscribe(() => busy.push(conversation.snapshot().busy));
  await conversation.restore();
  assert.deepEqual(calls.slice(-2), [['job', 2], ['job', 2]]);
  const { turns } = conversation.snapshot();
  assert.deepEqual(shown(turns), ['방금 한 질문', 'answered']);
  assert.equal(turns[1].answer.text, '이어서 받은 답');
  assert.ok(busy.includes(true)); assert.equal(conversation.snapshot().busy, false);
});

test('an answer stuck in the middle becomes a late answer that can be asked again', async () => {
  const { api, calls } = fakeApi([], { sessions: [today(50)], history: { 50: [
    asked(1, '멈춘 질문'), replied(2, { status: 'processing' }), asked(3, '다음 질문'), replied(4, { status: 'completed', result: result() })] } });
  const conversation = chat.createChatConversation({ kind: 'home' }, deps(api));
  await conversation.restore();
  const { turns } = conversation.snapshot();
  assert.deepEqual(shown(turns), ['멈춘 질문', 'error', '다음 질문', 'answered']);
  assert.equal(turns[1].message, '답이 너무 늦어. 다시 물어봐 줘.'); assert.equal(turns[1].question, '멈춘 질문');
  assert.ok(!calls.some(call => call[0] === 'job'), 'only the last answer is followed');
});

test('restoring waits for a pending answer, and questions wait for restoring', async () => {
  let release;
  const { api, calls } = fakeApi([]);
  api.getChatJob = () => new Promise(resolve => { release = resolve; });
  const conversation = chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api));
  const asking = conversation.ask('첫 질문');
  await new Promise(resolve => setTimeout(resolve, 0));
  await conversation.restore();
  assert.ok(!calls.some(call => call[0] === 'list'), 'no restore while an answer is on its way');
  release({ status: 'completed', result: result() });
  await asking;

  let listed;
  api.listChatSessions = () => new Promise(resolve => { listed = resolve; });
  const restoring = conversation.restore();
  assert.equal(conversation.snapshot().loading, true);
  await conversation.ask('불러오는 중 질문');
  assert.equal(calls.filter(call => call[0] === 'send').length, 1, 'no question is sent while restoring');
  listed({ items: [] });
  await restoring;
  assert.equal(conversation.snapshot().loading, false);
});

test('a failed restore keeps the screen as it was and questions still work', async () => {
  const { api } = fakeApi([{ status: 'completed', result: result() }, { status: 'completed', result: result() }],
    { sessions: new TypeError('Failed to fetch') });
  const conversation = chat.createChatConversation({ kind: 'detail', topicId: 2, contentId: 3 }, deps(api));
  await conversation.ask('먼저 한 질문');
  await conversation.restore();
  assert.deepEqual(shown(conversation.snapshot().turns), ['먼저 한 질문', 'answered']);
  assert.equal(conversation.snapshot().loading, false);
  await conversation.ask('그다음 질문');
  assert.deepEqual(shown(conversation.snapshot().turns).slice(-2), ['그다음 질문', 'answered']);
});

test('the sheet restores today on every open and keeps examples and sending off while it loads', () => {
  const sheet = fs.readFileSync(path.join(root, 'components/pivot/chat-sheet.tsx'), 'utf8');
  assert.match(sheet, /useEffect\(\(\) => \{ void conversation\.restore\(\); \}, \[conversation\]\);/);
  assert.match(sheet, /snapshot\.loading \? null : <ul className=\{styles\.examples\}/);
  assert.match(sheet, /disabled=\{!draft\.trim\(\) \|\| snapshot\.busy \|\| snapshot\.loading\}/);
});

test('the sheet opens like the design: handle, centred title, examples and input, no notice before a question', () => {
  const home = renderToStaticMarkup(React.createElement(ChatSheet, { place: { kind: 'detail', topicId: 2, contentId: 99 }, copy: HOME_CHAT_COPY, onClose() {} }));
  assert.match(home, /<dialog/);
  assert.match(home, /aria-label="AI 대화 닫기"/);
  assert.ok(home.includes('어떤 콘텐츠를 찾고 계시나요?'));
  assert.ok(home.includes('placeholder="보고싶은 콘텐츠가 무엇인가요?"'));
  for (const example of HOME_CHAT_COPY.examples) assert.ok(home.includes(example), example);
  assert.ok(HOME_CHAT_COPY.examples.includes('‘나루토’ 관련 카드뉴스 보여줘'));
  assert.ok(!home.includes('AI 답변에는'), 'the AI notice appears only after the first question');
  assert.equal(DETAIL_CHAT_COPY.placeholder, '콘텐츠 내용 중 궁금한 점이 있나요?');
  // 보내기 비행기는 토론방 채팅창의 보내기 아이콘과 같은 선 그림, 같은 크기 (2026-11-25 사용자 요청)
  const plane = 'M20.5 3.5 10 14M20.5 3.5 14 20.5l-4-6.5-6.5-4z';
  assert.match(home, new RegExp(`aria-label="보내기"[^>]*><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"[^>]*><path d="${plane}"></path></svg></button>`));
  assert.ok(fs.readFileSync(path.join(root, 'components/debate/debate-icons.tsx'), 'utf8').includes(`SendIcon = (props: IconProps) => <Icon {...props}><path d="${plane}" /></Icon>`));
  assert.match(fs.readFileSync(path.join(root, 'components/pivot/chat.module.css'), 'utf8'), /\.send:disabled \{ color: #a1a1aa; \}/);
});

test('the home dock keeps its AI label; the face and the bar share one 48px circle and appear only when expanded', () => {
  const open = renderToStaticMarkup(React.createElement(HomeAIChat, { expanded: true, onExpandedChange() {} }));
  assert.match(open, /aria-label="AI 콘텐츠 탐색" aria-expanded="true"/);
  assert.ok(open.includes('/pivot/detail/ai-expanded.svg'));
  assert.ok(open.includes('어떤 콘텐츠를 찾고 계시나요? 무엇이든 물어보세요!'));
  assert.doesNotMatch(open, /<dialog|inert=""/);
  const closed = renderToStaticMarkup(React.createElement(HomeAIChat, { expanded: false, onExpandedChange() {} }));
  assert.match(closed, /aria-expanded="false"/);
  assert.ok(closed.includes('/pivot/home/chrome/ai.svg'));
  assert.match(closed, /inert=""/, 'the folded bar cannot be focused or clicked');
  const css = fs.readFileSync(path.join(root, 'components/pivot/chat.module.css'), 'utf8');
  assert.match(css, /\.dockFace \{[^}]*width: 48px; height: 48px;/);
  assert.match(css, /\.dockLayer \{[^}]*height: 48px;/);
});

test('The chat sheet rises at most to 48px from the top: it covers the home search bar but not the header mascot, on every device (2026-12-04)', () => {
  const css = fs.readFileSync(path.join(root, 'components/pivot/chat.module.css'), 'utf8');
  const home = fs.readFileSync(path.join(root, 'components/pivot/home.module.css'), 'utf8');
  const detail = fs.readFileSync(path.join(root, 'components/pivot/detail.module.css'), 'utf8');
  const panel = css.match(/\n\.panel \{([^}]*)\}/)[1];
  assert.match(panel, /max-height: calc\(var\(--report-viewport-height, 100dvh\) - 48px - env\(safe-area-inset-top, 0px\)\);/);
  assert.doesNotMatch(panel, /720px/, 'no fixed cap that stops lower on tall PC screens');
  // 홈: 머리줄 40px 안에서 캐릭터가 위 12px · 높이 36px → 아래 끝 48px, 검색창 (위아래 안쪽 8px) 입력칸도 48px 에서 시작한다.
  assert.match(home, /\.header \{[^}]*height: 40px;/);
  assert.match(home, /\.headerMascot \{[^}]*top: 12px; width: 68px; height: 36px;/);
  assert.match(home, /\.search \{[^}]*height: 52px; padding-block: 8px;/);
  assert.match(home, /\.stickyHeader \{[^}]*padding: env\(safe-area-inset-top, 0px\) 24px 0;/);
  // 상세: 머리줄 48px 바로 아래에서 멈춘다.
  assert.match(detail, /\.header \{[^}]*height: 48px;/);
});
