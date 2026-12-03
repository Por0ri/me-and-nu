const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');

// Pull to refresh on HOME (2026-11-30 beta feedback "refresh the feed when I pull at the top"): the controller swaps in a
// fresh first page without the entry loading screen, keeps the shown feed when that fails, and the gesture math.
const root = path.join(__dirname, '..');
class ApiError extends Error {
  constructor(message, status, code) { super(message); this.status = status; this.code = code; }
}
function loader() {
  const modules = new Map();
  function load(file) {
    file = file.replaceAll('\\', '/');
    if (modules.has(file)) return modules.get(file).exports;
    const mod = { exports: {} }; modules.set(file, mod);
    const output = ts.transpileModule(fs.readFileSync(path.join(root, file), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText;
    vm.runInNewContext(output, { module: mod, exports: mod.exports, URL, URLSearchParams, AbortController, setTimeout, clearTimeout,
      require(name) {
        if (name === '@/lib/api') return { ApiError };
        if (name === './services') return { requirePivotApi() { throw new Error('Live API forbidden'); } };
        return load(path.join(path.dirname(file), name) + '.ts');
      },
    });
    return mod.exports;
  }
  return load;
}
const load = loader();
const { createServiceHomeSource } = load('lib/pivot/home-service.ts');
const { createHomeRequestController } = load('lib/pivot/home.ts');
const pull = load('lib/pivot/pull-refresh.ts');
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');
const card = id => ({ kind: 'content', id, topicId: 42, title: `Synthetic ${id}`, saved: false });
const topics = { topics: [{ id: 42, code: 'anime', status: 'active', deletedAt: null }] };
const page = (ids, nextCursor = null) => ({ selectedTopicId: 42, sections: [{ contents: ids.map(card) }], nextCursor });
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
function setup(getFeed, timeout = 15000) {
  const states = [];
  const source = createServiceHomeSource({ getMyTopics: async () => topics, getFeed }, () => {});
  const controller = createHomeRequestController(source, state => states.push(state), timeout);
  return { controller, states, latest: () => states.at(-1), ids: () => Array.from(states.at(-1).home.cards, c => c.id) };
}

test('A refresh swaps in a fresh first page without the loading screen, and later pages follow the new list', async () => {
  const cursors = []; let first = true;
  const view = setup(async (_, { cursor }) => {
    cursors.push(cursor);
    if (cursor === undefined) { const fresh = first ? page([1, 2, 3], 'old:3') : page([4, 5, 1], 'new:3'); first = false; return fresh; }
    return cursor === 'new:3' ? page([6, 2]) : page([9]);
  });
  await view.controller.load();
  assert.deepEqual(view.ids(), ['1', '2', '3']);
  const before = view.states.length;
  const result = await view.controller.refresh();
  assert.equal(result.status, 'done');
  assert.ok(view.states.slice(before).every(state => state.status !== 'loading'), 'the shown cards stay on screen while refreshing');
  // The server already moved cards seen today to the back, so the new order replaces the old one (no merging).
  assert.deepEqual(view.ids(), ['4', '5', '1']);
  assert.equal(view.latest().pagination.status, 'idle');
  await view.controller.loadMore();
  assert.deepEqual(view.ids(), ['4', '5', '1', '6', '2']);
  assert.deepEqual(cursors, [undefined, undefined, 'new:3']);
});

test('A failed refresh keeps the shown feed and its next page, and says so', async () => {
  const cursors = []; let calls = 0;
  const view = setup(async (_, { cursor }) => {
    cursors.push(cursor); calls += 1;
    if (cursor === undefined && calls > 1) throw new ApiError('fixture failure', 503, 'UNAVAILABLE');
    return cursor === undefined ? page([1, 2], 'old:2') : page([3]);
  });
  await view.controller.load();
  const result = await view.controller.refresh();
  assert.equal(result.status, 'failed');
  assert.match(result.message, /다시 당겨/);
  assert.deepEqual(view.ids(), ['1', '2']);
  assert.equal(view.latest().pagination.status, 'idle');
  await view.controller.loadMore();
  assert.deepEqual(view.ids(), ['1', '2', '3']);
  assert.deepEqual(cursors, [undefined, undefined, 'old:2']);
});

test('An ownership failure during a refresh clears the cards like a first load', async () => {
  let calls = 0;
  const view = setup(async () => { calls += 1; if (calls > 1) throw new ApiError('expired', 401, 'AUTH_REQUIRED'); return page([1], 'old:1'); });
  await view.controller.load();
  const result = await view.controller.refresh();
  assert.equal(result.status, 'done', 'the screen shows the login message itself, so no extra notice');
  assert.equal(view.latest().status, 'error');
  assert.equal(view.latest().reason, 'unauthorized');
});

test('A refresh started during a next-page request wins', async () => {
  const next = deferred(); let firsts = 0;
  const view = setup(async (_, { cursor }) => {
    if (cursor === undefined) { firsts += 1; return firsts === 1 ? page([1, 2], 'old:2') : page([7, 8]); }
    return next.promise;
  });
  await view.controller.load();
  const more = view.controller.loadMore();
  assert.equal(view.latest().pagination.status, 'loading');
  const result = await view.controller.refresh();
  next.resolve(page([3]));
  await more;
  assert.equal(result.status, 'done');
  assert.deepEqual(view.ids(), ['7', '8'], 'the cancelled next page never lands on the new feed');
  assert.equal(view.latest().pagination, undefined);
});

test('A refresh that takes too long keeps the shown feed', async () => {
  let calls = 0;
  const view = setup(async (_, __, init) => {
    calls += 1;
    if (calls === 1) return page([1, 2]);
    return new Promise(() => {});   // never answers, even when aborted
  }, 20);
  await view.controller.load();
  const result = await view.controller.refresh();
  assert.equal(result.status, 'failed');
  assert.match(result.message, /늦어지고/);
  assert.deepEqual(view.ids(), ['1', '2']);
});

test('The pull starts only at the top, follows a downward drag with resistance and is ready from 64px', () => {
  const { PULL_REFRESH, pullStart, pullMove, pullReady } = pull;
  assert.equal(pullStart(10, 100, false), null, 'scrolled down: the gesture is a normal scroll');
  // Small moves do not decide the direction yet.
  let gesture = pullStart(10, 100, true);
  assert.equal(pullMove(gesture, 14, 105), 0);
  assert.equal(gesture.axis, 'none');
  // Downward first: the indicator follows half the finger, capped.
  assert.equal(pullMove(gesture, 12, 140), (40 - PULL_REFRESH.slop) * PULL_REFRESH.resistance);
  assert.equal(gesture.axis, 'pull');
  assert.equal(pullReady(pullMove(gesture, 12, 100 + PULL_REFRESH.slop + 2 * PULL_REFRESH.threshold - 2)), false);
  assert.equal(pullReady(pullMove(gesture, 12, 100 + PULL_REFRESH.slop + 2 * PULL_REFRESH.threshold)), true);
  assert.equal(pullMove(gesture, 12, 900), PULL_REFRESH.max);
  assert.equal(pullMove(gesture, 12, 60), 0, 'dragging back above the start hides it again');
  // Sideways first (a card carousel swipe) or upward first (a scroll) is never a pull, even if it turns downward later.
  gesture = pullStart(10, 100, true);
  assert.equal(pullMove(gesture, 40, 104), 0);
  assert.equal(gesture.axis, 'other');
  assert.equal(pullMove(gesture, 40, 300), 0);
  gesture = pullStart(10, 100, true);
  assert.equal(pullMove(gesture, 10, 80), 0);
  assert.equal(gesture.axis, 'other');
});

test('HOME sends the cards just seen before asking for the fresh page, only for the service feed', () => {
  const controller = read('components/pivot/home-controller.tsx');
  const boundary = controller.indexOf('dispatchEvent(new Event(ACTIVITY_BOUNDARY_EVENT))');
  const flush = controller.indexOf('activity.flush()');
  const refresh = controller.indexOf('controller.refresh()');
  assert.ok(boundary > 0 && boundary < flush && flush < refresh, 'finish exposures → send them → refresh');
  assert.match(controller, /onRefresh=\{source\.kind === "service" \? refresh : undefined\}/);
  // A refreshed first card must not bring back the entry loading screen; a new load ('다시 시도') still can.
  assert.match(controller, /!entered\.current/);
  assert.match(controller, /entered\.current = false;\s*\n\s*const controller = createHomeRequestController/);
  // TALK and SAVE trips still resume the kept feed (no refresh on coming back).
  assert.match(controller, /controller\.resume\(resumeFirst\.current\)/);
  const screen = read('components/pivot/home-screen.tsx');
  assert.match(screen, /<PullToRefresh enabled=\{state\.status === "ready" && !preparing && !search\?\.open && !result\}/);
  const gesture = read('components/pivot/pull-to-refresh.tsx');
  assert.match(gesture, /addEventListener\("touchmove", move, \{ passive: false \}\)/, 'the pull can stop the scroller bounce');
  // HOME scrolls inside its own fixed screen, so window.scrollY is always 0 there: the top check must read the HOME
  // scroller, or pulling down to scroll back up would refresh instead (found in the touch check, 2026-11-30).
  assert.match(gesture, /const atTop = \(\) => homeScrollY\(\) <= 0;/);
  assert.doesNotMatch(gesture, /window\.scrollY/);
  // The HOME scroller already keeps the browser's own pull-to-refresh away.
  const css = read('components/pivot/home.module.css');
  assert.match(css, /\.screen\[data-home-state\] \{[^}]*overscroll-behavior-y: contain;/);
});
