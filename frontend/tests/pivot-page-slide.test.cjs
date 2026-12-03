const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');

// 화면 넘김 효과 (2026-12 디자이너 슬랙 ④, lib/pivot/page-slide.ts): View Transition 이 없거나 '동작 줄이기' 면 바로 넘어가고,
// 있으면 html 에 방향을 붙이고 새 화면 (보이는 main) 이 바뀔 때까지 기다린 뒤 끝나면 방향을 뗀다.
const root = path.join(__dirname, '..');
const source = ts.transpileModule(fs.readFileSync(path.join(root, 'lib/pivot/page-slide.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function screen(visible) { return { visible, getClientRects() { return { length: this.visible ? 1 : 0 }; } }; }

function setup({ transitions = true, reduced = false, throws = false } = {}) {
  const attributes = new Map(), mains = [], started = [];
  const documentElement = { setAttribute: (name, value) => attributes.set(name, value), removeAttribute: name => attributes.delete(name) };
  const document = { documentElement, body: {}, querySelectorAll: selector => selector === 'main' ? mains : [] };
  if (transitions) document.startViewTransition = update => {
    if (throws) throw new Error('blocked');
    let finish; const finished = new Promise(resolve => { finish = resolve; });
    const record = { update, skipped: 0, finish, finished, ready: Promise.resolve(), updateCallbackDone: null,
      skipTransition() { record.skipped++; } };
    record.updateCallbackDone = Promise.resolve().then(() => update()).then(() => { record.done = true; });
    started.push(record);
    return record;
  };
  const listeners = new Map();
  const window = { matchMedia: () => ({ matches: reduced }),
    addEventListener: (type, fn) => listeners.set(type, [...(listeners.get(type) || []), fn]),
    removeEventListener: (type, fn) => listeners.set(type, (listeners.get(type) || []).filter(item => item !== fn)),
    dispatch: type => (listeners.get(type) || []).forEach(fn => fn()) };
  class MutationObserver { constructor(callback) { this.callback = callback; } observe() {} disconnect() {} }
  const mod = { exports: {} };
  vm.runInNewContext(source, { module: mod, exports: mod.exports, document, window, MutationObserver, setTimeout, clearTimeout, setInterval, clearInterval });
  return { slide: mod.exports, attributes, mains, started, window, listeners };
}
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

test('Without View Transition or with reduced motion the screen changes at once', () => {
  for (const options of [{ transitions: false }, { reduced: true }]) {
    const { slide, attributes, started } = setup(options);
    let calls = 0;
    slide.slideTo('forward', () => { calls++; });
    assert.equal(calls, 1);
    assert.equal(attributes.size, 0);
    assert.equal(started.length, 0);
  }
});

test('A slide marks its direction, waits for a different visible screen, then clears the mark', async () => {
  const { slide, attributes, mains, started } = setup();
  const home = screen(true), detail = screen(false);
  mains.push(home, detail);
  let calls = 0;
  slide.slideForward(() => { calls++; home.visible = false; setTimeout(() => { detail.visible = true; }, 120); });
  assert.equal(attributes.get('data-pivot-slide'), 'forward');
  assert.equal(started.length, 1);
  await wait(60);
  assert.equal(calls, 1);
  assert.notEqual(started[0].done, true, 'still waiting for the new screen');
  await wait(200);
  assert.equal(started[0].done, true);
  started[0].finish(); await wait(0);
  assert.equal(attributes.has('data-pivot-slide'), false);
});

test('An extra settled condition is awaited, but never longer than the cap', async () => {
  const { slide, mains, started } = setup();
  const list = screen(true), detail = screen(false);
  mains.push(list, detail);
  const begin = Date.now();
  slide.slideBack(() => { list.visible = false; detail.visible = true; }, () => false);
  await started[0].updateCallbackDone;
  const spent = Date.now() - begin;
  assert.ok(spent >= slide.SLIDE_WAIT_MS - 20, `waited ${spent}ms`);
  assert.ok(spent < slide.SLIDE_WAIT_MS + 400, `waited ${spent}ms`);
});

test('A new slide skips the running one and only the latest clears the mark', async () => {
  const { slide, attributes, mains, started } = setup();
  const a = screen(true), b = screen(false), c = screen(false);
  mains.push(a, b, c);
  slide.slideForward(() => { a.visible = false; b.visible = true; });
  slide.slideBack(() => { b.visible = false; c.visible = true; });
  assert.equal(started[0].skipped, 1);
  assert.equal(attributes.get('data-pivot-slide'), 'back');
  started[0].finish(); await wait(0);
  assert.equal(attributes.get('data-pivot-slide'), 'back', 'the skipped transition must not clear the newer mark');
  started[1].finish(); await wait(0);
  assert.equal(attributes.has('data-pivot-slide'), false);
});

test('If the browser refuses the transition the screen still changes exactly once', () => {
  const { slide, attributes } = setup({ throws: true });
  let calls = 0;
  slide.slideTo('back', () => { calls++; });
  assert.equal(calls, 1);
  assert.equal(attributes.size, 0);
});

test('A back gesture during the slide ends the effect, but our own history.back() before the new screen does not', async () => {
  const { slide, mains, started, window, listeners } = setup();
  const detail = screen(true), home = screen(false);
  mains.push(detail, home);
  // slideBack 안의 history.back() 이 popstate 를 일으키고, 그 뒤에 새 화면이 그려지는 순서
  slide.slideBack(() => { setTimeout(() => { window.dispatch('popstate'); detail.visible = false; home.visible = true; }, 30); });
  await started[0].updateCallbackDone;
  assert.equal(started[0].skipped, 0, 'our own popstate must not skip the slide');
  window.dispatch('popstate');  // 미는 도중 사용자가 밀어서 뒤로
  assert.equal(started[0].skipped, 1);
  started[0].finish(); await wait(0);
  assert.equal((listeners.get('popstate') || []).length, 0, 'the listener is removed when the slide ends');
});

test('A back gesture while a forward slide is still waiting ends it at once (forward moves never pop history themselves)', async () => {
  const { slide, mains, started, window } = setup();
  const home = screen(true), detail = screen(false);
  mains.push(home, detail);
  slide.slideForward(() => {}, () => false);  // 상세 글을 기다리는 중
  await wait(80);
  window.dispatch('popstate');
  assert.equal(started[0].skipped, 1);
});
