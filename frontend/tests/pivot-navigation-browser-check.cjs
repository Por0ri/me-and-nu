// Existing Playwright + Edge only; loopback fixtures, fresh contexts, no real API.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { installPageScroll } = require('./helpers/pivot-page-scroll.cjs');
const path = require('node:path');
const { chromium } = require(process.env.PIVOT_PLAYWRIGHT_MODULE || 'playwright');
const { createApiFixture } = require('./helpers/pivot-api-fixture.cjs');
const base = process.argv[2] || 'http://127.0.0.1:3195';
assert.ok(['localhost', '127.0.0.1'].includes(new URL(base).hostname));
const out = process.argv[3] || path.join(require('node:os').tmpdir(), 'pivot-navigation');
fs.mkdirSync(out, { recursive: true });
const results = [];
const near = (a, b, label) => assert.ok(Math.abs(a - b) < 1, `${label}: ${a} / ${b}`);
const overlap = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
const nav = page => page.locator('main:visible nav[aria-label="주요 메뉴"]');
async function ready(page, screen, state = 'ready') {
  await page.locator(`[data-${screen}-state="${state}"]`).waitFor();
  await page.evaluate(async () => { await document.fonts.ready; });
  await page.waitForFunction(() => !document.querySelector('main[aria-busy="true"]'));
}
// The compact, inert NAV inside Detail's expanded AI prompt went away with Detail's bottom bar (2026-12, designer request).
async function measure(page, active, { inset = 0, ai = false } = {}) {
  const data = await nav(page).evaluate(el => {
    const rect = node => node.getBoundingClientRect().toJSON();
    const hit = (node, x, y) => node.contains(document.elementFromPoint(x, y));
    return { rect: rect(el), screen: rect(el.closest('main')), home: el.closest('main').hasAttribute('data-home-state'),
      overflow: document.documentElement.scrollWidth > innerWidth,
      buttons: [...el.querySelectorAll('button')].map(button => {
        const span = button.querySelector('span'), css = getComputedStyle(span), box = rect(button);
        return { label: button.textContent, active: button.getAttribute('aria-current'), rect: box, span: rect(span),
          font: css.fontFamily, size: css.fontSize, line: css.lineHeight, weight: css.fontWeight, background: css.backgroundColor,
          hits: [1, box.width * .15, box.width * .5, box.width * .85, box.width - 1].map(x => hit(button, box.x + x, box.y + box.height / 2)) };
      }), inert: !!el.closest('[inert]') };
  });
  const { width, height } = page.viewportSize();
  const narrow = width <= (data.home ? 374 : 340);
  near(data.rect.width, narrow ? 180 : 200, 'NAV width');
  near(data.rect.height, 48, 'NAV height');
  near(data.rect.bottom, height - Math.max(12, inset), 'NAV bottom');
  if (width === 375 && height === 812 && inset === 0) near(data.rect.y, 752, 'Figma y');
  assert.equal(data.overflow, false);
  assert.ok(data.rect.left >= 0 && data.rect.right <= width);
  const centerX = ai && narrow ? Math.max(90, Math.min(width / 2, width - 180)) : width / 2;
  near(data.rect.x + data.rect.width / 2, centerX, 'NAV center');
  for (const [index, button] of data.buttons.entries()) {
    assert.equal(button.size, '12px'); assert.equal(button.line, '18px'); assert.match(button.font, /PivotPretendard/);
    assert.equal(button.weight, button.label === active ? '600' : '400');
    assert.equal(button.active, button.label === active ? 'page' : null);
    if (button.label === active) assert.equal(button.background, 'rgb(239, 231, 255)');
    assert.ok(button.span.left >= button.rect.left - .1 && button.span.right <= button.rect.right + .1, 'Pill stays inside its target');
    assert.ok(button.rect.top >= data.rect.top && button.rect.bottom <= data.rect.bottom);
    if (index) assert.equal(overlap(data.buttons[index - 1].rect, button.rect), false, 'Disjoint NAV targets');
    assert.ok(button.hits.every(Boolean), `${button.label} hit targets`);
  }
  assert.equal(data.inert, false);
  if (ai) {
    const control = page.locator('main:visible').locator('[data-home-ai], button[aria-label="AI 질문 안내"]');
    await page.waitForFunction(() => {
      const main = [...document.querySelectorAll('main')].find(el => el.getBoundingClientRect().width > 0);
      const n = main.querySelector('nav').getBoundingClientRect();
      const a = main.querySelector('[data-home-ai], button[aria-label="AI 질문 안내"]').getBoundingClientRect();
      return !(a.left < n.right && a.right > n.left && a.top < n.bottom && a.bottom > n.top);
    });
    data.ai = await control.evaluate(el => el.getBoundingClientRect().toJSON());
    near(data.ai.width, 48, 'Figma AI width'); near(data.ai.height, 48, 'Figma AI height');
    assert.equal(overlap(data.rect, data.ai), false);
  }
  return data;
}
// Detail has no bottom NAV since 2026-12 (designer request), so it no longer shares HOME's NAV + AI dock.
// Only its AI mascot stays fixed: HOME's AI column, 34px above the bottom (plus the safe area).
const detailAI = page => page.locator('[data-detail-state]:visible').getByRole('button', { name: 'AI 질문 안내', exact: true });
async function detailDock(page, inset = 0) {
  assert.equal(await page.locator('[data-detail-state]:visible').locator('nav').count(), 0, 'Detail has no bottom NAV');
  // A just-collapsed mascot slides back for 340ms; measure where it rests.
  await detailAI(page).evaluate(el => Promise.all(el.getAnimations().map(animation => animation.finished.catch(() => {}))));
  const ai = await detailAI(page).boundingBox(), { width, height } = page.viewportSize();
  near(ai.width, 48, 'Figma AI width'); near(ai.height, 48, 'Figma AI height');
  near(ai.x, width / 2 + Math.min(307, width - 68) / 2 - 48, 'Detail AI keeps the HOME AI anchor');
  near(ai.y + ai.height, height - 34 - inset, 'Detail AI sits 34px above the bottom');
  return { ai };
}
async function narrowHomeDock(page) {
  const original = page.viewportSize(), samples = [];
  try {
    for (const width of [340, 341, 359, 360, 363, 364, 374, 375]) {
      await page.setViewportSize({ ...original, width });
      const data = await measure(page, 'HOME', { ai: true });
      const card = await page.locator('[data-home-post]').first().boundingBox();
      near(card.width, width - 48, 'Narrow HOME keeps full card width');
      near(data.ai.x, width / 2 + Math.min(307, width - 68) / 2 - 48, 'Narrow HOME keeps the Detail AI anchor');
      const gap = data.ai.x - data.rect.right;
      assert.ok(gap >= (width < 375 ? 8 : 5.5), 'Narrow HOME NAV clears AI');
      samples.push({ width, cardWidth: card.width, nav: data.rect, ai: data.ai, gap });
    }
  } finally { await page.setViewportSize(original); }
  return samples;
}
async function lastContent(page, selector) {
  await page.evaluate(() => window.pivotScrollRoot().scrollTo(0, window.pivotScrollRoot().scrollHeight));
  const last = await page.locator(selector).last().boundingBox();
  const n = await nav(page).boundingBox();
  assert.ok(last.y + last.height <= n.y, `${selector} can scroll clear of NAV`);
  return { contentBottom: last.y + last.height, navTop: n.y };
}
async function detailLast(page) {
  await page.evaluate(() => window.pivotScrollRoot().scrollTo(0, window.pivotScrollRoot().scrollHeight));
  const last = await page.locator('[aria-labelledby="detail-feedback-title"]').last().boundingBox();
  const ai = await detailAI(page).boundingBox();
  // The article is designed to end right at the mascot's top edge, so allow sub-pixel rounding.
  assert.ok(last.y + last.height <= ai.y + 1, 'Detail feedback can scroll clear of the AI mascot');
  return { contentBottom: last.y + last.height, aiTop: ai.y };
}
async function expanded(page, inset = 0) {
  const toggle = page.getByRole('button', { name: 'AI 질문 안내', exact: true });
  await toggle.click();
  await page.waitForFunction(() => document.querySelector('button[aria-label="AI 질문 안내"]')?.getAttribute('aria-expanded') === 'true');
  // The pill and the mascot slide for 340ms; measure and press the targets where they rest.
  await toggle.evaluate(el => Promise.all([el, el.previousElementSibling].flatMap(node => node.getAnimations({ subtree: true }))
    .map(animation => animation.finished.catch(() => {}))));
  const target = await toggle.boundingBox();
  near(target.width, 40, 'Figma expanded AI width'); near(target.height, 40, 'Figma expanded AI height');
  assert.equal(await toggle.locator('img').getAttribute('src'), '/pivot/detail/ai-expanded.svg');
  // Detail has no bottom NAV since 2026-12 (designer request), so the former checks of a compact, inert NAV
  // inside the expanded prompt are gone; the prompt and the toggle remain.
  const prompt = page.getByRole('button', { name: '이 콘텐츠에서 어떤 점이 궁금하세요?', exact: true });
  const promptTarget = await prompt.boundingBox();
  assert.ok(promptTarget.x + promptTarget.width <= target.x, 'AI prompt and toggle targets do not overlap');
  const originalUrl = page.url();
  await toggle.focus(); await page.keyboard.press('Shift+Tab');
  assert.equal(await prompt.evaluate(el => el === document.activeElement), true, 'Shift+Tab reaches the AI prompt');
  await page.keyboard.press('Tab'); assert.equal(await toggle.evaluate(el => el === document.activeElement), true);
  // The Demo prompt is aria-disabled (no chat), so press it by its coordinates like a pointer would.
  await page.mouse.click(promptTarget.x + promptTarget.width / 2, promptTarget.y + promptTarget.height / 2);
  assert.equal(page.url(), originalUrl, 'Demo AI prompt does not navigate');
  const notice = page.getByRole('status').filter({ hasText: 'AI 질문 기능은 준비 중이에요.' });
  assert.equal(await notice.evaluate(el => getComputedStyle(el).pointerEvents), 'none', 'AI notice lets input reach content');
  await page.screenshot({ path: path.join(out, `detail-expanded-${page.viewportSize().width}-inset${inset}.png`) });
  await toggle.click();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  return { toggle: target, prompt: promptTarget };
}
async function run(browser, viewport) {
  const context = await browser.newContext({ viewport, isMobile: viewport.width < 600, hasTouch: viewport.width < 600, serviceWorkers: 'block' });
  await installPageScroll(context);
  const page = await context.newPage(); page.setDefaultTimeout(15000);
  const errors = [], blocked = [], checks = {};
  const fixture = createApiFixture({ apiOrigin: 'http://127.0.0.1:8195', frontendOrigin: base }); fixture.rotate('active');
  let service = false;
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    if (service && url.origin === 'http://127.0.0.1:8195' && url.pathname.startsWith('/api/')) {
      const reply = fixture.dispatch(url.href, { method: req.method(), headers: req.headers(), body: req.postData() });
      return route.fulfill({ status: reply.status, headers: reply.headers, contentType: 'application/json', body: reply.body === undefined ? undefined : JSON.stringify(reply.body) });
    }
    if (url.origin !== base || url.pathname.startsWith('/api/')) { blocked.push(url.href); return route.abort(); }
    if (url.pathname === '/favicon.ico') return route.fulfill({ status: 204 });
    return route.continue();
  });
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.goto(base + '/pivot/demo?view=home'); await ready(page, 'home');
    checks.home = await measure(page, 'HOME', { ai: true });
    if (viewport.width === 320) checks.narrowHomeDock = await narrowHomeDock(page);
    await page.screenshot({ path: path.join(out, `home-${viewport.width}.png`) });
    checks.homeLast = await lastContent(page, '[data-home-post]');
    await nav(page).getByRole('button', { name: 'HOME', exact: true }).click();
    assert.equal(await page.evaluate(() => window.pivotScrollRoot().scrollTop), 0, 'HOME resets the active scroll owner');
    assert.ok(await page.locator('[data-home-state] h1').evaluate(el => el === document.activeElement));
    checks.homeReset = true;
    // Native Tab / Shift+Tab, Enter and Space exercise the actual button handlers.
    await nav(page).getByRole('button', { name: 'HOME', exact: true }).focus();
    await page.keyboard.press('Tab'); assert.equal(await page.evaluate(() => document.activeElement.textContent), 'SAVE');
    await page.keyboard.press('Tab'); assert.equal(await page.evaluate(() => document.activeElement.textContent), 'MY');
    await page.keyboard.press('Shift+Tab'); assert.equal(await page.evaluate(() => document.activeElement.textContent), 'SAVE');
    await page.keyboard.press('Enter'); await ready(page, 'saved');
    checks.saved = await measure(page, 'SAVE');
    checks.savedLast = await lastContent(page, '[data-saved-content]');
    await page.screenshot({ path: path.join(out, `saved-${viewport.width}.png`) });
    await page.locator('[data-saved-content]').first().click(); await ready(page, 'detail');
    checks.detailFromSaved = await detailDock(page);
    checks.detailLast = await detailLast(page);
    checks.expanded = await expanded(page);
    checks.collapsed = await detailDock(page);
    await page.screenshot({ path: path.join(out, `detail-${viewport.width}.png`) });
    // Detail lost its NAV (2026-12): go back to SAVE first, then its NAV reaches MY with the keyboard as before.
    await page.locator('[data-detail-state]:visible').getByRole('button', { name: '뒤로가기', exact: true }).click(); await ready(page, 'saved');
    await nav(page).getByRole('button', { name: 'MY', exact: true }).focus();
    await page.keyboard.press('Space'); await ready(page, 'my');
    checks.my = await measure(page, 'MY');
    checks.myLast = await lastContent(page, '#my-demo-help');
    await page.screenshot({ path: path.join(out, `my-${viewport.width}.png`) });
    await nav(page).getByRole('button', { name: 'HOME', exact: true }).click(); await ready(page, 'home');
    for (const control of await page.locator('[data-demo-bookmark]').all()) {
      if (await control.getAttribute('aria-pressed') === 'true') await control.click();
    }
    await nav(page).getByRole('button', { name: 'SAVE', exact: true }).click(); await ready(page, 'saved', 'empty');
    checks.empty = await measure(page, 'SAVE');
    // Real CSS env() override in Chromium; this is emulation, not physical-device evidence.
    const cdp = await context.newCDPSession(page);
    for (const inset of [16, 34]) {
      await cdp.send('Emulation.setSafeAreaInsetsOverride', { insets: { bottom: inset } });
      checks[`safeEmpty${inset}`] = await measure(page, 'SAVE', { inset });
      await nav(page).getByRole('button', { name: 'HOME', exact: true }).click(); await ready(page, 'home');
      checks[`safeHome${inset}`] = await measure(page, 'HOME', { inset, ai: true });
      checks[`safeHomeLast${inset}`] = await lastContent(page, '[data-home-post]');
      const anchor = await page.locator('[data-home-ai]').boundingBox();
      near(anchor.y, viewport.height - Math.max(12, inset) - 48, 'Fixed AI follows safe area');
      await page.locator('[data-demo-bookmark]').first().click();
      await nav(page).getByRole('button', { name: 'SAVE', exact: true }).click(); await ready(page, 'saved');
      checks[`safeSaved${inset}`] = await measure(page, 'SAVE', { inset });
      await page.locator('[data-saved-content]').first().click(); await ready(page, 'detail');
      checks[`safeDetail${inset}`] = await detailDock(page, inset);
      checks[`safeDetailLast${inset}`] = await detailLast(page);
      checks[`safeExpanded${inset}`] = await expanded(page, inset);
      await page.locator('[data-detail-state]:visible').getByRole('button', { name: '뒤로가기', exact: true }).click(); await ready(page, 'saved');
      await nav(page).getByRole('button', { name: 'MY', exact: true }).click(); await ready(page, 'my');
      checks[`safeMy${inset}`] = await measure(page, 'MY', { inset });
      checks[`safeMyLast${inset}`] = await lastContent(page, '#my-demo-help');
      await nav(page).getByRole('button', { name: 'HOME', exact: true }).click(); await ready(page, 'home');
      await page.locator('[data-demo-bookmark][aria-pressed="true"]').first().click();
      await nav(page).getByRole('button', { name: 'SAVE', exact: true }).click(); await ready(page, 'saved', 'empty');
    }
    await cdp.send('Emulation.setSafeAreaInsetsOverride', { insets: {} });
    service = true;
    fixture.state.failNext = { path: '/api/v1/users/me/bookmarks', status: 503, code: 'FIXTURE_UNAVAILABLE' };
    await page.goto(base + '/pivot/home?view=saved'); await ready(page, 'saved', 'error');
    checks.error = await measure(page, 'SAVE');
    await page.getByRole('button', { name: '다시 시도', exact: true }).click(); await ready(page, 'saved', 'empty');
    checks.recovered = await measure(page, 'SAVE');
    assert.deepEqual(errors, []); assert.deepEqual(blocked, []);
    results.push({ viewport, status: 'pass', checks, errors, blocked });
    console.log(`PASS NAV ${viewport.width}x${viewport.height}: ${Object.keys(checks).length} checks`);
  } catch (error) {
    results.push({ viewport, status: 'fail', error: error.stack, checks, errors, blocked });
    await page.screenshot({ path: path.join(out, `failure-${viewport.width}.png`) });
    console.error(`FAIL NAV ${viewport.width}: ${error.stack}`);
  } finally { await context.close(); }
}
(async () => {
  const browser = await chromium.launch({ headless: true, channel: process.env.PIVOT_BROWSER_CHANNEL || 'msedge' });
  try {
    for (const viewport of [{ width: 320, height: 568 }, { width: 375, height: 812 }, { width: 390, height: 844 },
      { width: 430, height: 932 }, { width: 1280, height: 900 }, { width: 1440, height: 1000 }]) {
      if (!process.env.PIVOT_VIEWPORT_WIDTH || viewport.width === Number(process.env.PIVOT_VIEWPORT_WIDTH)) await run(browser, viewport);
    }
  } finally { await browser.close(); fs.writeFileSync(path.join(out, 'results.json'), JSON.stringify(results, null, 2)); }
  if (results.some(result => result.status === 'fail')) process.exitCode = 1;
})().catch(error => { console.error(error); process.exitCode = 1; });
