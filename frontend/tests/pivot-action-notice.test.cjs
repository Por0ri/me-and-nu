const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const root = path.join(__dirname, '..');
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');

function loadNotice(window = {}) {
  const mod = { exports: {} };
  const output = ts.transpileModule(read('lib/pivot/action-notice.ts'), { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
  } }).outputText;
  vm.runInNewContext(output, { module: mod, exports: mod.exports, window });
  return mod.exports;
}

test('App toasts last as long as the 임시 저장 toast: 3.6s, about 3s shown then a 0.6s fade (2026-12-04 designer)', () => {
  const delays = [];
  const notice = loadNotice({ setTimeout(_, ms) { delays.push(ms); return 1; }, clearTimeout() {} });
  assert.equal(notice.NOTICE_MS, 3600);
  // 상세 더 볼래요 · 그만 볼래요 와 프로필 사진 변경 안내는 예전에 목록에 없어서 화면에 계속 남았다.
  for (const message of ['콘텐츠 선호를 반영했어요.', '프로필 사진 변경 기능은 준비 중이에요.', '공유 기능은 준비 중이에요. 아직 반영되지 않아요.']) {
    assert.equal(notice.isTimedNotice(message), true, message);
    assert.equal(typeof notice.dismissActionNotice(message, () => {}), 'function', message);
  }
  assert.deepEqual(delays, [3600, 3600, 3600]);
  // 실패 안내는 읽을 수 있게 남긴다.
  assert.equal(notice.isTimedNotice('선호를 저장하지 못했어요.'), false);
  assert.equal(notice.dismissActionNotice('선호를 저장하지 못했어요.', () => {}), undefined);

  const debate = read('components/debate/debate.module.css'), home = read('components/pivot/home.module.css');
  assert.match(debate, /animation: debateToast 3\.6s ease forwards/);
  assert.match(home, /\.pendingNotice\[data-timed\] \{ animation: pendingNoticeTimed 3\.6s ease forwards; \}/);
  const frames = (css, name) => css.match(new RegExp(`@keyframes ${name} \\{([\\s\\S]*?)\\n\\}`))[1].replace(/\s+/g, ' ').trim();
  assert.equal(frames(home, 'pendingNoticeTimed'), frames(debate, 'debateToast'), 'same fade in, hold and fade out');
  assert.match(home, /@media \(prefers-reduced-motion: reduce\) \{ \.pendingNotice\[data-timed\] \{ animation-name: pendingNoticeTimedStill; \} \}/);
});

test('A new notice gets a new key, so the same message shown again restarts its 3.6s', () => {
  const { noticeKey } = loadNotice();
  const first = { message: '콘텐츠 선호를 반영했어요.' }, again = { message: '콘텐츠 선호를 반영했어요.' };
  assert.equal(noticeKey(first), noticeKey(first));
  assert.notEqual(noticeKey(first), noticeKey(again));
});

test('App toasts fill the width less 24px on each side, like the debate toast (Figma fixed width removed 2026-12-04)', () => {
  const pending = read('components/pivot/home.module.css').match(/\n\.pendingNotice \{([^}]*)\}/)[1];
  assert.match(pending, /width: min\(382px, calc\(100vw - 48px\)\)/);
  assert.doesNotMatch(pending, /327px/);
  assert.match(read('components/debate/debate.module.css'), /width: min\(calc\(100% - 48px\), 382px\)/);
});
