// My Page 프로필 수정 (2026-11 design): the onboarding nickname rule and check, and the calls it makes.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const root = path.join(__dirname, '..');

function loader(overrides = {}) {
  const modules = new Map();
  function load(file) {
    if (modules.has(file)) return modules.get(file).exports;
    const mod = { exports: {} }; modules.set(file, mod);
    const output = ts.transpileModule(fs.readFileSync(path.join(root, file), 'utf8'), { compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
    } }).outputText;
    vm.runInNewContext(output, { module: mod, exports: mod.exports, AbortController, URL, setTimeout, clearTimeout, process: { env: {} },
      require(name) {
        if (name in overrides) return overrides[name];
        if (name === 'react' || name === 'react/jsx-runtime') return require(name);
        if (name.endsWith('.module.css')) return { default: new Proxy({}, { get: (_, key) => String(key) }), __esModule: true };
        const relative = name.startsWith('@/') ? name.slice(2) : path.join(path.dirname(file), name);
        return load(relative + (fs.existsSync(path.join(root, relative + '.tsx')) ? '.tsx' : '.ts'));
      },
    });
    return mod.exports;
  }
  return load;
}

test('the screen shows the member, keeps 저장하기 off for an unchanged nickname and uses the onboarding box', () => {
  const { ProfileEditScreen } = loader()('components/pivot/profile-edit-screen.tsx');
  const html = renderToStaticMarkup(React.createElement(ProfileEditScreen, {
    profile: { nickname: '미뉴', maskedEmail: 'minu***@gmail.com', photoUrl: null }, onBack() {}, onSave() {},
  }));
  assert.match(html, /프로필에 표시되는 닉네임을 변경할 수 있어요/);
  assert.match(html, />미뉴<\/p><p class="email">minu\*\*\*@gmail\.com</);
  assert.match(html, /aria-label="뒤로가기"/);
  // 2026-12 '추가 수정사항' 3297:24123: the screen name replaces the logo; a first-letter circle and the photo button join the card.
  assert.match(html, /<h1 class="headerTitle" tabindex="-1">프로필 수정<\/h1>/);
  assert.doesNotMatch(html, /alt="me;nu"|Little discoveries/);
  assert.match(html, /<span class="avatar" aria-hidden="true">미<\/span>/);
  // 2026-12-05 프로필 사진: the button opens the phone's photo picker (JPEG · PNG · WEBP; iPhones turn HEIC into JPEG).
  assert.match(html, /<input type="file" accept="image\/jpeg,image\/png,image\/webp" hidden=""\/><button type="button" class="photo"><span><img src="\/pivot\/my\/camera\.svg" alt="" width="16" height="16"\/>프로필 사진 변경<\/span><\/button>/);
  assert.doesNotMatch(html, /준비 중/);
  assert.match(html, /<input id="profile-nickname"[^>]*value="미뉴"/);
  assert.match(html, />2\/20</);
  assert.match(html, />2~20자<\/span>, <span>공백·특수문자 제외</);
  assert.match(html, /<button[^>]*disabled=""[^>]*>저장하기<\/button>/);
  // 2026-12-06: the member's own nickname is not marked even when it holds a reserved word (미뉴), so a photo alone can still be saved.
  assert.doesNotMatch(html, /사용할 수 없는 단어/);
  assert.match(html, /aria-invalid="false"/);
  // Onboarding renders the same box, so the two never drift apart.
  const { OnboardingProfileScreen } = loader()('components/pivot/onboarding-profile.tsx');
  const onboarding = renderToStaticMarkup(React.createElement(OnboardingProfileScreen, { profile: { nickname: '' }, onChange() {}, onContinue() {} }));
  assert.match(onboarding, /<input id="onboarding-nickname"/);
  assert.match(onboarding, />2~20자<\/span>, <span>공백·특수문자 제외</);
  assert.match(onboarding, />시작하기</);
});

test('the member check and save go to /users/me with the onboarding rule; the email is masked or explained', async () => {
  const calls = [];
  const api = {
    async apiRequest(url, init) { calls.push([url, init]); return { nickname: '미뉴덕후', available: true, reason: null }; },
    async getProfile() { return { nickname: '미뉴', email: null }; },
    async updateProfile(input) { calls.push(['PATCH /api/v1/users/me', input]); return { nickname: input.nickname }; },
  };
  const load = loader({ '@/lib/api': api, './services': { requirePivotApi() {} } });
  const { checkMyNickname, saveMyNickname, loadEditableProfile } = load('lib/pivot/profile-edit.ts');
  const signal = new AbortController().signal;
  await checkMyNickname('미뉴 덕후', signal, () => {});
  assert.equal(calls[0][0], '/api/v1/users/me/nickname?nickname=' + encodeURIComponent('미뉴 덕후'));
  assert.equal(calls[0][1].signal, signal);
  assert.equal(await saveMyNickname('미뉴덕후'), '미뉴덕후');
  // Objects made inside the vm have another realm's prototype, so compare their contents.
  assert.equal(JSON.stringify(calls[1]), JSON.stringify(['PATCH /api/v1/users/me', { nickname: '미뉴덕후' }]));
  assert.equal(JSON.stringify(await loadEditableProfile(signal)), JSON.stringify({ nickname: '미뉴', maskedEmail: '이메일 정보를 확인할 수 없어요', photoUrl: null }));
  api.getProfile = async () => ({ nickname: ' ', email: 'minu.kim@gmail.com' });
  await assert.rejects(loadEditableProfile(signal));
});

test('a saved photo fills the 80px circle, and having one does not turn 저장하기 on by itself (2026-12-05)', () => {
  const { ProfileEditScreen } = loader()('components/pivot/profile-edit-screen.tsx');
  const html = renderToStaticMarkup(React.createElement(ProfileEditScreen, {
    profile: { nickname: '미뉴', maskedEmail: 'minu***@gmail.com', photoUrl: '/api/v1/users/23/profile-image?v=0123456789abcdef' },
    onBack() {}, onSave() {},
  }));
  assert.match(html, /<span class="avatar" aria-hidden="true"><img class="photo" src="http:\/\/localhost:8000\/api\/v1\/users\/23\/profile-image\?v=0123456789abcdef" alt="" decoding="async"\/><\/span>/);
  assert.match(html, /<button[^>]*disabled=""[^>]*>저장하기<\/button>/);
  // While saving, the photo button waits too.
  const saving = renderToStaticMarkup(React.createElement(ProfileEditScreen, {
    profile: { nickname: '미뉴', maskedEmail: 'minu***@gmail.com', photoUrl: null }, onBack() {}, onSave() {}, saving: true,
  }));
  assert.match(saving, /<button type="button" class="photo" disabled="">/);
  assert.match(saving, />저장하고 있어요…</);
});

test('the photo goes to PUT /users/me/profile-image as it is, and the saved profile keeps its photo address', async () => {
  const sent = [];
  const photoUrl = '/api/v1/users/23/profile-image?v=0123456789abcdef';
  const api = {
    async getProfile() { return { nickname: '미뉴', email: null, profileImageUrl: photoUrl }; },
    async uploadProfileImage(photo) { sent.push(photo); return { nickname: '미뉴', profileImageUrl: photoUrl }; },
  };
  const load = loader({ '@/lib/api': api, './services': { requirePivotApi() {} } });
  const { saveMyPhoto, loadEditableProfile } = load('lib/pivot/profile-edit.ts');
  const photo = new Blob(['jpeg bytes'], { type: 'image/jpeg' });
  assert.equal(await saveMyPhoto(photo), photoUrl);
  assert.equal(sent.length, 1);
  assert.equal(sent[0], photo);
  assert.equal((await loadEditableProfile()).photoUrl, photoUrl);
  api.getProfile = async () => ({ nickname: '미뉴', email: null, profileImageUrl: 42 });
  assert.equal((await loadEditableProfile()).photoUrl, null);
});
