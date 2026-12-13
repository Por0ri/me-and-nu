const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');

const root = path.resolve(__dirname, '..');
const credentials = { email: 'local-demo@example.com', password: 'fixture-only-password' };
const plain = value => JSON.parse(JSON.stringify(value));

function session(phase = 'anonymous', overrides = {}) {
  return {
    authenticated: phase === 'active' || phase === 'onboarding_pending',
    sessionState: phase,
    onboardingCompleted: phase === 'active',
    user: phase === 'active' ? { id: 12, accountType: 'user' } : null,
    csrfToken: 'fixture-' + phase + '-csrf',
    ...overrides,
  };
}

// Real local-login, API and deadline modules; only transport, browser and clock
// are controlled. No HTTP server, database, actual account or provider is used.
function runtime({ browserOrigin = 'http://localhost:3000', baseUrl = 'http://localhost:8000',
  deployment = 'local', enabled = 'true', demoEnabled = 'false', withWindow = true,
  afterLogin = session('active'), intercept } = {}) {
  const cache = new Map();
  const calls = [];
  const timers = new Map();
  const state = { current: session(), loginCount: 0 };
  let timerId = 0;
  const browser = new EventTarget();
  browser.location = { origin: browserOrigin, hostname: new URL(browserOrigin).hostname, search: '' };
  const context = vm.createContext({
    URL, URLSearchParams, Headers, Response, AbortController, AbortSignal, DOMException, Event,
    queueMicrotask, console,
    process: { env: {
      NEXT_PUBLIC_API_BASE_URL: baseUrl,
      NEXT_PUBLIC_DEPLOY_ENV: deployment,
      NEXT_PUBLIC_PIVOT_ENABLE_LOCAL_API: enabled,
      NEXT_PUBLIC_ENABLE_LOCAL_DEMO_LOGIN: demoEnabled,
    } },
    ...(withWindow ? { window: browser } : {}),
    setTimeout(callback, milliseconds) {
      const id = ++timerId;
      timers.set(id, { callback, milliseconds });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    fetch: async (url, init = {}) => {
      assert.equal(init.credentials, 'include');
      assert.equal(init.cache, 'no-store');
      const call = { url, method: init.method || 'GET', headers: new Headers(init.headers),
        body: init.body ? JSON.parse(init.body) : null, signal: init.signal };
      calls.push(call);
      const overridden = intercept?.(call, calls.length, state);
      if (overridden !== undefined) return overridden;
      const pathname = new URL(url).pathname;
      if (call.method === 'GET' && pathname === '/api/v1/auth/session') {
        return new Response(JSON.stringify(state.current), { status: 200 });
      }
      if (call.method === 'POST' && pathname === '/api/v1/dev/auth/login') {
        assert.equal(call.headers.get('X-CSRF-Token'), state.current.csrfToken,
          'login uses the preflight session CSRF, not a forged or old token');
        state.loginCount++;
        state.current = afterLogin;
        return new Response(JSON.stringify({
          message: 'fixture login accepted',
          user: { id: 12, accountType: 'user', email: credentials.email, nickname: '테스트 계정' },
        }), { status: 200 });
      }
      throw Error('Unexpected request: ' + call.method + ' ' + pathname);
    },
  });
  function load(relative) {
    const file = path.resolve(root, relative);
    if (cache.has(file)) return cache.get(file).exports;
    const mod = { exports: {} };
    cache.set(file, mod);
    const source = fs.readFileSync(file, 'utf8');
    const code = ts.transpileModule(source, { compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
    } }).outputText;
    const run = vm.runInContext('(function(require,module,exports){' + code + '\n})', context, { filename: relative });
    run(specifier => {
      const imported = specifier.startsWith('@/')
        ? path.resolve(root, specifier.slice(2)) : path.resolve(path.dirname(file), specifier);
      const resolved = fs.existsSync(imported + '.ts') ? imported + '.ts' : imported;
      return load(path.relative(root, resolved));
    }, mod, mod.exports);
    return mod.exports;
  }
  return {
    local: load('lib/pivot/local-login.ts'), api: () => load('lib/api.ts'), calls, state, timers,
    expire() {
      const active = [...timers.values()];
      timers.clear();
      active.forEach(({ callback }) => callback());
    },
  };
}

async function until(predicate) {
  for (let attempt = 0; attempt < 40 && !predicate(); attempt++) await Promise.resolve();
  assert.equal(Boolean(predicate()), true, 'expected asynchronous request boundary was reached');
}

test('password login gate accepts only explicit local mode and matching loopback origins', () => {
  const { isLocalPasswordLoginAllowed: allowed } = runtime().local;
  for (const host of ['localhost', '127.0.0.1', '[::1]']) {
    assert.equal(allowed('local', true, 'http://' + host + ':3000', 'http://' + host + ':8000'), true);
    assert.equal(allowed('local', true, 'https://' + host + ':3000', 'https://' + host + ':8000'), true);
  }
  const denied = [
    ['production', true, 'http://localhost:3000', 'http://localhost:8000'],
    ['preview', true, 'http://localhost:3000', 'http://localhost:8000'],
    ['local', false, 'http://localhost:3000', 'http://localhost:8000'],
    ['local', true, 'https://www.me-nu.kr', 'https://api.me-nu.kr'],
    ['local', true, 'http://localhost:3000', 'http://127.0.0.1:8000'],
    ['local', true, 'http://localhost:3000', 'https://localhost:8000'],
    ['local', true, 'http://localhost.evil.example:3000', 'http://localhost.evil.example:8000'],
    ['local', true, 'http://localhost:3000', 'http://localhost:8000/path'],
    ['local', true, 'http://localhost:3000/path', 'http://localhost:8000'],
    ['local', true, 'http://localhost:3000?state=fixture', 'http://localhost:8000'],
    ['local', true, 'http://localhost:3000', 'http://localhost:8000#fragment'],
    ['local', true, 'http://user:fixture@localhost:3000', 'http://localhost:8000'],
    ['local', true, 'http://localhost:3000', 'http://user:fixture@localhost:8000'],
    ['local', true, 'not-a-url', 'http://localhost:8000'],
  ];
  for (const inputs of denied) assert.equal(allowed(...inputs), false, JSON.stringify(inputs));
});

test('runtime local gate is unavailable without a browser or explicit local API opt-in', () => {
  assert.equal(runtime().local.canUseLocalPasswordLogin(), true);
  assert.equal(runtime({ withWindow: false }).local.canUseLocalPasswordLogin(), false);
  assert.equal(runtime({ deployment: 'production' }).local.canUseLocalPasswordLogin(), false);
  assert.equal(runtime({ enabled: 'false' }).local.canUseLocalPasswordLogin(), false);
});

test('remote or mismatched runtime refuses login before any HTTP request', async () => {
  for (const options of [
    { deployment: 'production' },
    { enabled: 'false' },
    { browserOrigin: 'https://www.me-nu.kr', baseUrl: 'https://api.me-nu.kr' },
    { browserOrigin: 'http://127.0.0.1:3000' },
    { baseUrl: 'http://localhost:8000/api' },
    { withWindow: false },
  ]) {
    const app = runtime(options);
    await assert.rejects(app.local.loginLocalAccount(credentials));
    assert.equal(app.calls.length, 0, JSON.stringify(options));
  }
});

for (const phase of ['onboarding_pending', 'active']) {
  test('local login accepts a verified ' + phase + ' session after cookie rotation', async () => {
    const app = runtime({ afterLogin: session(phase) });
    await app.local.loginLocalAccount(credentials);
    const loginIndex = app.calls.findIndex(call => call.method === 'POST');
    assert.ok(loginIndex > 0, 'a session preflight happens before the login POST');
    assert.equal(new URL(app.calls[0].url).pathname, '/api/v1/auth/session');
    assert.deepEqual(plain(app.calls[loginIndex].body), credentials);
    assert.equal(new URL(app.calls[loginIndex].url).pathname, '/api/v1/dev/auth/login');
    assert.ok(app.calls.slice(loginIndex + 1).some(call =>
      call.method === 'GET' && new URL(call.url).pathname === '/api/v1/auth/session'),
    'rotated session is read after login');
    assert.equal(app.state.loginCount, 1);
    assert.ok(app.calls.every(call => call.signal instanceof AbortSignal));
    assert.equal(app.timers.size, 0, 'deadline timers are cleaned up after success');
  });
}

test('POST success alone cannot accept an anonymous, restoration or malformed active session', async () => {
  for (const afterLogin of [
    session('anonymous'),
    session('restoration_pending'),
    session('active', { user: { id: 0, accountType: 'user' } }),
    session('active', { authenticated: false }),
  ]) {
    const app = runtime({ afterLogin });
    await assert.rejects(app.local.loginLocalAccount(credentials));
    assert.equal(app.state.loginCount, 1, 'a rejected session does not cause an automatic repeated POST');
    assert.equal(app.timers.size, 0);
  }
});

test('invalid credentials produce a useful message without exposing the server error detail', async () => {
  const detail = 'fixture-server-private-error-detail';
  const app = runtime({ intercept(call) {
    if (call.method === 'POST') return new Response(JSON.stringify({
      code: 'INVALID_CREDENTIALS', message: detail,
    }), { status: 401 });
  } });
  await assert.rejects(app.local.loginLocalAccount(credentials), error => {
    assert.match(error.message, /이메일|비밀번호|로그인/);
    assert.equal(error.message.includes(detail), false);
    assert.equal(error.message.includes(credentials.password), false);
    return true;
  });
  assert.equal(app.calls.filter(call => call.method === 'POST').length, 1);
  assert.equal(app.timers.size, 0);
});

test('already aborted attempt never sends session or login requests', async () => {
  const controller = new AbortController();
  controller.abort();
  const app = runtime();
  await assert.rejects(app.local.loginLocalAccount(credentials, { signal: controller.signal }),
    error => error.name === 'AbortError');
  assert.equal(app.calls.length, 0);
  assert.equal(app.timers.size, 0);
});

test('cancelling an unresolved preflight blocks a late response from starting login', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const app = runtime({ intercept(call, number) { if (number === 1) return held; } });
  const controller = new AbortController();
  const attempt = app.local.loginLocalAccount(credentials, { signal: controller.signal });
  await until(() => app.calls.length === 1);
  controller.abort();
  await assert.rejects(attempt, error => error.name === 'AbortError');
  assert.equal(app.calls[0].signal.aborted, true);
  release(new Response(JSON.stringify(session()), { status: 200 }));
  for (let i = 0; i < 15; i++) await Promise.resolve();
  assert.equal(app.calls.filter(call => call.method === 'POST').length, 0);
  assert.equal(app.timers.size, 0);
});

test('login timeout aborts the transport and never retries the password POST', async () => {
  const app = runtime({ intercept(call) {
    if (call.method === 'POST') return new Promise(() => {});
  } });
  const attempt = app.local.loginLocalAccount(credentials);
  await until(() => app.calls.some(call => call.method === 'POST'));
  app.expire();
  await assert.rejects(attempt, error => {
    assert.match(error.message, /시간|지연|다시|확인/);
    assert.equal(error.message.includes(credentials.password), false);
    return true;
  });
  assert.equal(app.calls.filter(call => call.method === 'POST').length, 1);
  assert.equal(app.calls.find(call => call.method === 'POST').signal.aborted, true);
  assert.equal(app.timers.size, 0);
});

test('api.login passes cancellation to its cookie-rotation session read', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const app = runtime({ intercept(call, number) {
    if (call.method === 'GET' && number > 1) return held;
  } });
  await app.api().getSession({ fresh: true });
  const controller = new AbortController();
  const attempt = app.api().login(credentials, { signal: controller.signal });
  await until(() => app.calls.length >= 3);
  controller.abort();
  release(new Response(JSON.stringify(session('active')), { status: 200 }));
  await assert.rejects(attempt, error => error.name === 'AbortError');
  assert.equal(app.calls[1].signal, controller.signal);
  assert.equal(app.calls[2].signal.aborted, true, 'cancellation propagates into the shared rotated-session request');
  assert.equal(app.state.loginCount, 1);
});
