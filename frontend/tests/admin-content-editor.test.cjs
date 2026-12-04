const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const test = require('node:test'), assert = require('node:assert/strict'), ts = require('typescript');
const root = path.join(__dirname, '..');
const plain = value => JSON.parse(JSON.stringify(value));
const session = id => ({ authenticated: true, user: { id, accountType: 'user' }, sessionState: 'active', csrfToken: 'synthetic', onboardingCompleted: true });
const original = () => ({ contentId: 7, title: '원본', summary: null, body: '본문', status: 'pending_review', judgmentStatus: 'needs_review',
  updatedAt: '2026-11-26T09:00:00.000001+09:00', sources: [{ url: 'https://example.test/source', title: '출처', role: 'primary', publisher: '발행처', citationOrder: 7 }],
  review: { scope: { actorUserId: 7, adminAccountId: 3 }, allowedActions: ['approve', 'reject'], disabledReason: null } });
class ApiError extends Error { constructor(message, status, code) { super(message); this.status = status; this.code = code; } }
function runtime({ actor = 7, detail = original(), onRead } = {}) {
  const calls = [], observed = [], modules = new Map();
  const api = { ApiError, getSession: async ({ signal }) => { signal.throwIfAborted(); calls.push('session'); return session(actor); } };
  const admin = {
    adminFailure: error => ({ status: error.status === 401 ? 'login-required' : error.status === 403 ? 'forbidden' : error.status === 404 ? 'not-found' : 'error', message: 'generic' }),
    loadAdminContent: async (id, signal) => { calls.push(['detail', id]); if (onRead) await onRead(signal); return detail; },
    loadAdminContents: async (query, signal) => { calls.push(['list', query]); if (onRead) await onRead(signal); return { items: [], total: 0 }; },
  };
  const context = vm.createContext({ AbortController, setTimeout, clearTimeout, URL });
  function load(file) {
    if (modules.has(file)) return modules.get(file);
    const mod = { exports: {} }, code = ts.transpileModule(fs.readFileSync(path.join(root, file), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
    vm.runInContext('(function(module,exports,require){' + code + '\n})', context)(mod, mod.exports, name => {
      if (name === './api') return api;
      if (name === './admin-content') return admin;
      return load(path.posix.join(path.posix.dirname(file), name) + '.ts');
    });
    modules.set(file, mod.exports); return mod.exports;
  }
  return { ...load('lib/admin-content-editor.ts'), input: load('lib/admin-content-input.ts'), calls, observed,
    run: (id, before = session(7), controller = new AbortController()) =>
      load('lib/admin-content-editor.ts').loadContentEditorSeed(id, before, controller.signal, actor => observed.push(actor)) };
}
test('create preparation binds current account and uses only the existing protected list and session reads', async () => {
  const env = runtime(), seed = await env.run(undefined);
  assert.deepEqual(plain(seed), { identity: 'new:7:read', actorUserId: 7 });
  assert.deepEqual(env.observed, [7, 7]);
  assert.equal(env.calls[0][0], 'list'); assert.equal(env.calls[0][1].pageSize, 1);
  assert.equal(env.calls[1], 'session'); assert.equal(env.calls.length, 2);
});
test('edit preparation preserves exact detail and grant scope without treating review eligibility as save permission', async () => {
  const detail = original(), env = runtime({ detail }), seed = await env.run(7);
  assert.equal(seed.detail, detail); assert.equal(seed.identity, '7:7:3');
  assert.equal(seed.detail.updatedAt, '2026-11-26T09:00:00.000001+09:00');
  assert.equal(seed.detail.sources[0].role, 'primary');
  assert.deepEqual(env.calls, [['detail', 7], 'session']);
  assert.equal(seed.saveAllowed, undefined);
});
test('invalid or anonymous session cannot reach content reads', async () => {
  for (const before of [{ authenticated: false, user: null }, session(0), session(NaN), session('7'), session(9007199254740992)]) {
    const env = runtime();
    await assert.rejects(env.run(undefined, before), { status: 401 });
    assert.deepEqual(env.calls, []); assert.deepEqual(env.observed, []);
  }
});
test('account change during a content read is denied and both account observations are published for input clearing', async () => {
  const env = runtime({ actor: 8 });
  await assert.rejects(env.run(7), { status: 403, code: 'CONTENT_EDITOR_ACCOUNT_CHANGED' });
  assert.deepEqual(env.observed, [7, 8]);
});
test('detail for another actor is never presented; grant replacement gets a new form identity', async () => {
  const detail = original(); detail.review.scope.actorUserId = 8;
  await assert.rejects(runtime({ detail }).run(7), { code: 'CONTENT_EDITOR_ACCOUNT_CHANGED' });
  detail.review.scope.actorUserId = 7; detail.review.scope.adminAccountId = 4;
  assert.equal((await runtime({ detail }).run(7)).identity, '7:7:4');
});
test('new account observation clears old ownership even when its content GET fails', async () => {
  const env = runtime({ actor: 8, onRead: async () => { throw new ApiError('private error', 503, 'UNAVAILABLE'); } });
  await assert.rejects(env.run(undefined, session(8)), { status: 503 });
  assert.deepEqual(env.observed, [8]);
});
test('aborted content responses cannot publish a late account or editor seed', async () => {
  let release; const started = new Promise(resolve => { release = resolve; });
  const controller = new AbortController(), env = runtime({ onRead: () => started });
  const pending = env.run(7, session(7), controller); controller.abort();
  await assert.rejects(pending); release(); await new Promise(resolve => setTimeout(resolve, 0));
  assert.deepEqual(env.observed, [7]); assert.deepEqual(env.calls, [['detail', 7]]);
});
test('already-aborted preparation performs no reads and exposes no account', async () => {
  const controller = new AbortController(); controller.abort(); const env = runtime();
  await assert.rejects(env.run(undefined, session(7), controller));
  assert.deepEqual(env.calls, []); assert.deepEqual(env.observed, []);
});
test('read failure UI separates 400/401/403/409/503/network without exposing server messages or claiming save success', () => {
  const env = runtime();
  for (const [status, expected] of [[400, 'error'], [401, 'login-required'], [403, 'forbidden'], [409, 'error'], [503, 'error']]) {
    const result = env.contentEditorFailure(new ApiError('PRIVATE_DATABASE_SECRET', status, 'UNKNOWN'));
    assert.equal(result.status, expected); assert.doesNotMatch(result.message, /PRIVATE_DATABASE_SECRET|저장 완료|저장되었습니다/);
  }
  assert.equal(env.contentEditorFailure(new TypeError('offline')).status, 'error');
  assert.match(env.contentEditorFailure(new ApiError('', 409, '')).message, /입력 내용은 유지/);
});
test('revision warning detects microsecond, text, status and source-metadata changes without mutating the server object', () => {
  const { input } = runtime(), detail = original(), before = JSON.stringify(detail);
  const baseline = input.contentInputRevision(detail);
  for (const changed of [
    { ...detail, updatedAt: '2026-11-26T09:00:00.000002+09:00' },
    { ...detail, body: 'new body' }, { ...detail, status: 'hidden' },
    { ...detail, sources: [{ ...detail.sources[0], publisher: 'new publisher' }] },
    { ...detail, sources: [{ ...detail.sources[0], role: 'secondary', citationOrder: 1 }] },
  ]) assert.notEqual(input.contentInputRevision(changed), baseline);
  assert.equal(input.contentInputRevision(plain(detail)), baseline);
  assert.equal(JSON.stringify(detail), before);
});
test('saving remains unavailable even for valid input; no speculative HTTP persistence adapter is present', () => {
  const form = fs.readFileSync(path.join(root, 'components/admin/content-form.tsx'), 'utf8');
  assert.match(form, /data-content-save="unavailable"/);
  assert.match(form, /disabled aria-describedby=.*>저장 준비 중/);
  for (const file of ['lib/admin-content-editor.ts', 'lib/admin-content-input.ts', 'components/admin/content-editor-screen.tsx', 'components/admin/content-form.tsx']) {
    const source = fs.readFileSync(path.join(root, file), 'utf8');
    assert.doesNotMatch(source, /method:\s*["'](?:POST|PATCH|PUT|DELETE)["']|localStorage|sessionStorage|randomUUID/);
  }
});
