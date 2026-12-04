// Production pages with intercepted synthetic GETs only. No save endpoint or mock write contract is invented.
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const { chromium } = require(process.env.PIVOT_PLAYWRIGHT_MODULE || 'playwright');
const base = process.argv[2] || 'http://127.0.0.1:3240', api = process.env.ADMIN_CONTENT_MOCK_API || 'http://127.0.0.1:8198';
const output = process.argv[3] || path.resolve(__dirname, '../../.preview-pivot/content-save');
for (const value of [base, api]) {
  const url = new URL(value); assert.equal(url.protocol, 'http:'); assert.ok(['127.0.0.1', 'localhost'].includes(url.hostname));
}
const results = [];
async function editor(browser, width, edit) {
  const context = await browser.newContext({ viewport: { width, height: width < 500 ? 844 : 1117 }, serviceWorkers: 'block' });
  const control = { actor: 7, grant: 3, mode: 'normal', revision: 0, hold: false }, calls = [], blocked = [], errors = [];
  let release;
  const item = () => ({ contentId: 7, title: '서버 제목 ' + control.revision, status: 'pending_review', judgmentStatus: 'needs_review',
    createdAt: '2026-11-01T00:00:00Z', publishedAt: null });
  const detail = () => ({ ...item(), updatedAt: '2026-11-26T00:00:00.00000' + (control.revision + 1) + 'Z', summary: '원본 요약', body: '원본 본문',
    sources: [{ url: 'https://example.test/original', title: '출처', publisher: '발행처 ' + control.revision, role: 'primary', citationOrder: 7 }],
    review: { allowedActions: ['approve', 'reject'], disabledReason: null, scope: { actorUserId: control.actor, adminAccountId: control.grant } } });
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    if (![new URL(base).origin, new URL(api).origin].includes(url.origin) || !['GET', 'HEAD'].includes(request.method())) {
      blocked.push(request.method() + ' ' + url.origin + url.pathname); return route.abort();
    }
    if (!url.pathname.startsWith('/api/')) return route.continue();
    if (url.origin !== new URL(api).origin) { blocked.push('wrong API origin'); return route.abort(); }
    calls.push({ method: request.method(), path: url.pathname });
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json',
      headers: { 'Access-Control-Allow-Origin': new URL(base).origin, 'Access-Control-Allow-Credentials': 'true' }, body: JSON.stringify(body) });
    if (url.pathname === '/api/v1/auth/session') return json({ authenticated: true, sessionState: 'active', user: { id: control.actor, accountType: 'user' },
      onboardingCompleted: true, csrfToken: 'synthetic-csrf' });
    if (['/api/v1/admin/contents', '/api/v1/admin/contents/7'].includes(url.pathname)) {
      const mode = control.mode, body = url.pathname.endsWith('/7') ? detail() : {
        items: [item()], total: 1, page: Number(url.searchParams.get('page')), pageSize: Number(url.searchParams.get('pageSize')) };
      if (control.hold) { control.hold = false; await new Promise(resolve => release = resolve); }
      if (mode === 'network') return route.abort('failed');
      if (mode !== 'normal') return json({ code: mode === '401' ? 'AUTH_REQUIRED' : mode === '403' ? 'ADMIN_REQUIRED' : 'UNKNOWN',
        message: 'PRIVATE_BACKEND_ERROR' }, Number(mode));
      return json(body);
    }
    blocked.push('unexpected API: ' + url.pathname); return route.abort();
  });
  const page = await context.newPage(); page.setDefaultTimeout(15000);
  page.on('pageerror', error => errors.push(error.message));
  const ready = () => page.locator('[data-admin-editor="ready"] [data-admin-form]').waitFor();
  const title = () => page.getByLabel('제목 (필수)', { exact: true });
  const readCount = () => calls.filter(call => call.path.startsWith('/api/v1/admin/contents')).length;
  const check = () => page.getByRole('button', { name: '최신 상태 다시 확인', exact: true }).click();
  const screenshot = async name => {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({ path: path.join(output, name + '-' + (edit ? 'edit' : 'create') + '-' + width + '.png'), fullPage: true });
  };
  try {
    await page.goto(base + (edit ? '/admin/contents/7/edit' : '/admin/contents/new')); await ready();
    await title().fill('보존할 입력');
    const beforeValidate = calls.length;
    await page.locator('form[data-admin-form]').evaluate(form => { form.requestSubmit(); form.requestSubmit(); });
    await page.locator('[data-content-input-state="checked"]').waitFor();
    assert.equal(calls.length, beforeValidate, 'input checks must not submit a request');
    assert.equal(await page.getByRole('button', { name: '저장 준비 중' }).isDisabled(), true);
    await page.getByRole('button', { name: '저장 준비 중' }).dispatchEvent('click');
    assert.equal(calls.length, beforeValidate);
    assert.match(await page.locator('form [role="status"]').innerText(), /아직 저장되지 않았습니다/);

    // A synchronous click lock prevents duplicate recheck submissions.
    control.hold = true; const beforeCheck = readCount();
    await page.getByRole('button', { name: '최신 상태 다시 확인', exact: true }).evaluate(button => { button.click(); button.click(); });
    await page.locator('[data-admin-editor="loading"]').waitFor(); await eventually(() => !!release);
    assert.equal(readCount(), beforeCheck + 1);
    assert.equal(await page.locator('[data-admin-form]').isVisible(), false);
    assert.equal(await page.locator('[data-admin-form] input[name="title"]').isDisabled(), true);
    release(); release = null; await ready();
    assert.equal(await title().inputValue(), '보존할 입력');

    // Same-account read failures retain the complete local draft and never become a saved state.
    for (const mode of ['400', '409', '503', 'network']) {
      control.mode = mode; await check(); await page.locator('[data-admin-editor="error"]').waitFor();
      assert.equal(await page.locator('[data-admin-form]').isVisible(), false);
      assert.doesNotMatch(await page.locator('[data-admin-editor]').innerText(), /PRIVATE_BACKEND_ERROR|저장 완료|저장되었습니다/);
      control.mode = 'normal'; await page.getByRole('button', { name: '다시 시도', exact: true }).click(); await ready();
      assert.equal(await title().inputValue(), '보존할 입력');
    }
    if (edit) {
      control.revision = 1; await check(); await page.locator('[data-content-source-changed]').waitFor();
      assert.equal(await title().inputValue(), '보존할 입력');
      await screenshot('changed');
      page.once('dialog', dialog => dialog.dismiss());
      await page.getByRole('button', { name: '최신 내용으로 다시 시작' }).click();
      assert.equal(await title().inputValue(), '보존할 입력');
      page.once('dialog', dialog => dialog.accept());
      await page.getByRole('button', { name: '최신 내용으로 다시 시작' }).click();
      assert.equal(await title().inputValue(), '서버 제목 1');
      assert.equal(await page.locator('[data-content-source-changed]').count(), 0);
      await title().fill('이전 권한 입력');
      control.grant = 4; await check();
      await page.waitForFunction(() => document.querySelector('input[name="title"]')?.value === '서버 제목 1');
    }
    await title().fill('계정 7의 비공개 입력'); control.actor = 8; await check(); await ready();
    await page.waitForFunction(expected => document.querySelector('input[name="title"]')?.value === expected, edit ? '서버 제목 1' : '');
    assert.doesNotMatch(await page.locator('[data-admin-editor]').innerText(), /계정 7의 비공개 입력/);

    // Changing account must clear input even when the new account cannot read yet.
    await title().fill('계정 8의 비공개 입력'); control.actor = 9; control.mode = '503'; await check();
    await page.locator('[data-admin-editor="error"]').waitFor();
    assert.equal(await page.locator('[data-admin-form]').count(), 0);
    control.mode = 'normal'; await page.getByRole('button', { name: '다시 시도', exact: true }).click(); await ready();
    assert.equal(await title().inputValue(), edit ? '서버 제목 1' : '');

    // Account changes while GET is in flight: no cross-account seed can render.
    await title().fill('전환 전 입력'); control.hold = true; await check(); await eventually(() => !!release);
    control.actor = 10; release(); release = null;
    await page.locator('[data-admin-editor="forbidden"]').waitFor();
    assert.equal(await page.locator('[data-admin-form]').count(), 0);
    await page.getByRole('button', { name: '다시 확인', exact: true }).click(); await ready();

    // Cancellation suppresses late data from a previous request/account.
    control.hold = true; await check(); await eventually(() => !!release);
    const oldRelease = release; release = null; control.actor = 11;
    await page.evaluate(() => window.dispatchEvent(new Event('focus'))); await ready();
    await title().fill('현재 계정 입력'); oldRelease(); await page.waitForLoadState('networkidle');
    assert.equal(await title().inputValue(), '현재 계정 입력');
    for (const [mode, state] of [['403', 'forbidden'], ['401', 'login-required']]) {
      control.mode = mode; await check(); await page.locator('[data-admin-editor="' + state + '"]').waitFor();
      assert.equal(await page.locator('[data-admin-form]').count(), 0);
      control.mode = 'normal'; await page.getByRole('button', { name: '다시 확인', exact: true }).click(); await ready();
      assert.equal(await title().inputValue(), edit ? '서버 제목 1' : '');
      await title().fill('권한 재확인 후 입력');
    }
    await screenshot('ready');
    assert.equal(await page.getByRole('button', { name: '저장 준비 중' }).isDisabled(), true);
    assert.deepEqual(errors, []); assert.deepEqual(blocked, []);
    assert.ok(calls.every(call => call.method === 'GET'));
    results.push({ area: edit ? 'edit' : 'create', width, passed: true, apiReads: calls.length, writes: 0, externalRequests: 0, pageErrors: 0,
      checks: 'duplicate input/recheck; 400/401/403/409/503/network; local draft preservation; remote change warning; account/grant isolation; stale cancellation; disabled saving' });
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'failure-' + (edit ? 'edit' : 'create') + '-' + width + '.png'), fullPage: true });
    fs.writeFileSync(path.join(output, 'failure.json'), JSON.stringify({ url: page.url(), calls, blocked, errors }, null, 2));
    throw error;
  } finally { release?.(); await context.close(); }
}
async function otherAdmin(browser, width) {
  const context = await browser.newContext({ viewport: { width, height: 844 }, serviceWorkers: 'block' });
  const blocked = [], errors = [], calls = [];
  await context.route('**/*', route => {
    const request = route.request(), url = new URL(request.url());
    if (![new URL(base).origin, new URL(api).origin].includes(url.origin) || !['GET', 'HEAD'].includes(request.method())) {
      blocked.push(request.method() + ' ' + url.pathname); return route.abort();
    }
    if (!url.pathname.startsWith('/api/')) return route.continue();
    calls.push(url.pathname);
    const body = url.pathname === '/api/v1/auth/session'
      ? { authenticated: true, sessionState: 'active', user: { id: 7, accountType: 'user' }, onboardingCompleted: true, csrfToken: 'synthetic' }
      : url.pathname === '/api/v1/admin/reports'
        ? { items: [], total: 0, page: Number(url.searchParams.get('page')), pageSize: 5,
          periodStart: '2026-11-19T00:00:00Z', periodEnd: '2026-11-26T00:00:00Z',
          statistics: { all: 0, waiting: 0, reviewing: 0, completed: 0 } } : null;
    if (!body) { blocked.push('unexpected API: ' + url.pathname); return route.abort(); }
    return route.fulfill({ status: 200, contentType: 'application/json',
      headers: { 'Access-Control-Allow-Origin': new URL(base).origin, 'Access-Control-Allow-Credentials': 'true' }, body: JSON.stringify(body) });
  });
  const page = await context.newPage(); page.on('pageerror', error => errors.push(error.message));
  try {
    await page.goto(base + '/admin/reports'); await page.locator('[data-report-empty]').waitFor();
    const filtered = page.waitForRequest(request => {
      const url = new URL(request.url());
      return request.method() === 'GET' && url.pathname === '/api/v1/admin/reports' && url.searchParams.get('status') === 'waiting';
    });
    const waitingButton = page.getByRole('group', { name: '신고 처리 상태 필터' }).getByRole('button', { name: '검토 대기', exact: true });
    await waitingButton.click(); await filtered;
    await page.locator('[data-report-list="ready"]').waitFor();
    assert.equal(await waitingButton.getAttribute('aria-pressed'), 'true');
    assert.ok(calls.filter(value => value === '/api/v1/admin/reports').length >= 2);
    assert.deepEqual(errors, []); assert.deepEqual(blocked, []);
    results.push({ area: 'reports-regression', width, passed: true, writes: 0, externalRequests: 0, pageErrors: 0 });
  } finally { await context.close(); }
}
async function consumer(browser, width) {
  const context = await browser.newContext({ viewport: { width, height: 844 }, serviceWorkers: 'block' });
  const blocked = [], errors = [];
  await context.route('**/*', route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== new URL(base).origin || url.pathname.startsWith('/api/') || !['GET', 'HEAD'].includes(request.method())) {
      blocked.push(request.method() + ' ' + url.pathname); return route.abort();
    }
    return route.continue();
  });
  const page = await context.newPage(); page.on('pageerror', error => errors.push(error.message));
  const ready = name => page.locator('[data-' + name + '-state="ready"]').waitFor();
  const nav = () => page.locator('main:visible nav[aria-label="주요 메뉴"]');
  try {
    await page.goto(base + '/pivot/demo?view=home'); await ready('home');
    await nav().getByRole('button', { name: 'SAVE', exact: true }).click(); await ready('saved');
    await page.locator('[data-saved-content]').first().click(); await ready('detail');
    await nav().getByRole('button', { name: 'MY', exact: true }).click(); await ready('my');
    await nav().getByRole('button', { name: 'HOME', exact: true }).click(); await ready('home');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(errors, []); assert.deepEqual(blocked, []);
    results.push({ area: 'consumer-demo', width, passed: true, writes: 0, externalRequests: 0, pageErrors: 0 });
  } finally { await context.close(); }
}
async function eventually(check) {
  for (let n = 0; n < 100; n++) { if (check()) return; await new Promise(resolve => setTimeout(resolve, 50)); }
  assert.ok(check(), 'Expected pending GET');
}
(async () => {
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    for (const width of [375, 390, 1728]) {
      await editor(browser, width, false); await editor(browser, width, true); await otherAdmin(browser, width); await consumer(browser, width);
    }
    fs.writeFileSync(path.join(output, 'results.json'), JSON.stringify({ success: true, results }, null, 2));
    console.log(JSON.stringify({ success: true, results }, null, 2));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
