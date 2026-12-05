// 프로필 사진 (2026-12-05): 보여 줄 주소, 올리기 전 손보기, 안내 문구, 얼굴 동그라미, 올리기 요청.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const root = path.join(__dirname, '..');

function loader(context = {}) {
  const modules = new Map();
  function load(file) {
    if (modules.has(file)) return modules.get(file).exports;
    const mod = { exports: {} }; modules.set(file, mod);
    const output = ts.transpileModule(fs.readFileSync(path.join(root, file), 'utf8'), { compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
    } }).outputText;
    vm.runInNewContext(output, { module: mod, exports: mod.exports, AbortController, URL, Headers, setTimeout, clearTimeout,
      process: { env: {} }, ...context,
      require(name) {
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

const load = loader();
const photoLib = load('lib/pivot/profile-photo.ts');
const { ApiError } = load('lib/api.ts');
const { profilePhotoSrc, prepareProfilePhoto, profilePhotoErrorText, ProfilePhotoError, PROFILE_PHOTO_ACCEPT, PROFILE_PHOTO_MAX_BYTES } = photoLib;
const PHOTO = '/api/v1/users/23/profile-image?v=0123456789abcdef';
const bytes = (size, type) => new Blob([new Uint8Array(size)], { type });

test('only our own versioned photo path becomes an image address', () => {
  assert.equal(profilePhotoSrc(PHOTO), `http://localhost:8000${PHOTO}`);
  for (const value of [null, undefined, 7, '', 'https://elsewhere.example/a.png', '//elsewhere.example/a.png', 'javascript:alert(1)',
    'data:image/png;base64,AAAA', '/api/v1/users/0/profile-image?v=0123456789abcdef', '/api/v1/users/23/profile-image',
    '/api/v1/users/23/profile-image?v=0123456789ABCDEF', `${PHOTO}&x=1`, '/api/v1/users/me/profile-image?v=0123456789abcdef']) {
    assert.equal(profilePhotoSrc(value), null, String(value));
  }
});

test('JPEG · PNG · WEBP up to 5MB and 4 million pixels go as they are; reading them only measures their size', async () => {
  let released = 0;
  const measured = (width, height) => ({
    async decode() { return { source: 'decoded', width, height, release() { released++; } }; },
    encode() { throw new Error('must not encode'); },
  });
  for (const type of ['image/jpeg', 'image/png', 'image/webp']) {
    const file = bytes(1024, type);
    assert.equal(await prepareProfilePhoto(file, measured(1200, 900)), file);
    const limit = bytes(PROFILE_PHOTO_MAX_BYTES, type);
    assert.equal(await prepareProfilePhoto(limit, measured(2000, 2000)), limit);
  }
  assert.equal(released, 6);
  assert.equal(PROFILE_PHOTO_ACCEPT, 'image/jpeg,image/png,image/webp');
  assert.equal(PROFILE_PHOTO_MAX_BYTES, 5 * 1024 * 1024);
});

test('a usual phone photo under 5MB (12 to 24 million pixels) is shrunk too, because the server takes at most 12 million', async () => {
  for (const [type, width, height] of [['image/jpeg', 4032, 3024], ['image/png', 4000, 4000], ['image/webp', 5712, 4284]]) {
    const calls = [];
    const shrunk = await prepareProfilePhoto(bytes(2_000_000, type), {
      async decode() { return { source: 'decoded', width, height, release() { calls.push('release'); } }; },
      async encode(photo, outWidth, outHeight) { calls.push([outWidth, outHeight]); return bytes(600_000, 'image/jpeg'); },
    });
    assert.equal(shrunk.type, 'image/jpeg');
    const [outWidth, outHeight] = calls[0];
    assert.ok(outWidth * outHeight <= 4_000_000 && outWidth * outHeight > 3_990_000, `${type} ${outWidth}x${outHeight}`);
    assert.deepEqual(calls.slice(1), ['release']);
  }
});

test('a photo over 5MB, a HEIC or an untyped file is shrunk to about 4 million pixels as JPEG and its decode is let go', async () => {
  const calls = [];
  const tools = (width, height) => ({
    async decode(file) { calls.push(['decode', file.type]); return { source: 'decoded', width, height, release() { calls.push(['release']); } }; },
    async encode(photo, outWidth, outHeight) {
      calls.push(['encode', photo.source, outWidth, outHeight]);
      return bytes(700_000, 'image/jpeg');
    },
  });
  const shrunk = await prepareProfilePhoto(bytes(PROFILE_PHOTO_MAX_BYTES + 1, 'image/jpeg'), tools(8064, 6048));
  assert.equal(shrunk.type, 'image/jpeg');
  const [, source, width, height] = calls.find(call => call[0] === 'encode');
  assert.equal(source, 'decoded');
  assert.ok(width * height <= 4_000_000 && width * height > 3_990_000, `${width}x${height}`);
  assert.ok(Math.abs(width / height - 8064 / 6048) < 0.001);
  assert.deepEqual(calls.at(-1), ['release']);
  // HEIC (아이폰이 안 바꿔 준 경우) 와 형식을 모르는 파일도 브라우저가 읽을 수 있으면 JPEG 로 바꾼다. 작은 사진은 늘리지 않는다.
  for (const type of ['image/heic', '']) {
    calls.length = 0;
    await prepareProfilePhoto(bytes(10, type), tools(1200, 900));
    assert.deepEqual(calls.map(call => call[0]), ['decode', 'encode', 'release']);
    assert.deepEqual(calls[1].slice(2), [1200, 900]);
  }
});

test('unreadable photos, failed drawings and results still over 5MB become a short guide, never the raw error', async () => {
  const unreadable = 'ProfilePhotoError: 사진을 읽지 못했어요. JPG · PNG · WEBP 사진을 골라 주세요.';
  const check = async (tools, expected) => {
    try {
      await prepareProfilePhoto(bytes(10, 'image/heic'), tools);
      assert.fail('must reject');
    } catch (error) {
      assert.ok(error instanceof ProfilePhotoError);
      assert.equal(`ProfilePhotoError: ${error.message}`, expected);
    }
  };
  await check({ async decode() { throw new Error('EncodingError: private detail'); }, async encode() { return null; } }, unreadable);
  let released = 0;
  const decoded = (encode) => ({ async decode() { return { source: 'decoded', width: 4000, height: 3000, release() { released++; } }; }, encode });
  await check(decoded(async () => null), unreadable);
  await check(decoded(async () => bytes(10, 'image/png')), unreadable); // 캔버스가 JPEG 를 못 만들면
  await check(decoded(async () => { throw new Error('canvas too big'); }), unreadable);
  await check(decoded(async () => bytes(PROFILE_PHOTO_MAX_BYTES + 1, 'image/jpeg')), 'ProfilePhotoError: 사진이 너무 커요. 다른 사진을 골라 주세요.');
  await check({ async decode() { return { source: 'decoded', width: 0, height: 0, release() { released++; } }; }, async encode() { return null; } }, unreadable);
  assert.equal(released, 5);
});

test('server photo refusals keep their own words, an older server says 준비 중, and anything else asks to retry', () => {
  const error = (status, code, message = '서버 문구') => new ApiError(message, status, code);
  for (const [code, message] of [['PROFILE_IMAGE_TOO_LARGE', '사진이 너무 커요. 5MB 이하 사진을 골라 주세요.'],
    ['PROFILE_IMAGE_TYPE_UNSUPPORTED', 'JPG · PNG · WEBP 사진만 올릴 수 있어요.'], ['PROFILE_IMAGE_INVALID', '사진을 읽지 못했어요. 다른 사진을 골라 주세요.']]) {
    assert.equal(profilePhotoErrorText(error(422, code, message)), message);
  }
  // 화면이 먼저 배포된 몇 분: 옛 서버는 JSON 이 아닌 본문에 415, 경로가 없으면 404 · 405
  for (const reason of [error(415, 'UNSUPPORTED_MEDIA_TYPE'), error(404, 'NOT_FOUND'), error(405, 'UNKNOWN_ERROR')]) {
    assert.equal(profilePhotoErrorText(reason), '프로필 사진 변경 기능은 준비 중이에요.');
  }
  assert.equal(profilePhotoErrorText(error(413, 'UNKNOWN_ERROR')), '사진이 너무 커요. 다른 사진을 골라 주세요.');
  assert.equal(profilePhotoErrorText(new ProfilePhotoError('사진을 읽지 못했어요.')), '사진을 읽지 못했어요.');
  for (const reason of [error(500, 'INTERNAL_ERROR', 'Traceback: private'), error(403, 'CSRF_INVALID'), new Error('Failed to fetch'), null]) {
    assert.equal(profilePhotoErrorText(reason), '사진을 저장하지 못했어요. 잠시 후 다시 시도해주세요.');
  }
  // 준비 중 안내는 다른 준비 중 안내처럼 저절로 사라진다.
  assert.equal(load('lib/pivot/action-notice.ts').isTimedNotice('프로필 사진 변경 기능은 준비 중이에요.'), true);
});

test('the face shows our photo, a preview before saving, or the first letter', () => {
  const { ProfileFace } = load('components/pivot/profile-face.tsx');
  // React 19 는 서버 그리기에서 그림 앞에 미리 받기 줄 (link rel=preload) 을 붙인다. 화면 모양만 본다.
  const face = (props) => renderToStaticMarkup(React.createElement(ProfileFace, { className: 'avatar', nickname: ' 미뉴', ...props }))
    .replace(/^<link rel="preload" as="image" href="[^"]*"\/>/, '');
  assert.equal(face({}), '<span class="avatar" aria-hidden="true">미</span>');
  assert.equal(face({ photoUrl: 'https://elsewhere.example/a.png' }), '<span class="avatar" aria-hidden="true">미</span>');
  assert.equal(face({ photoUrl: PHOTO }),
    `<span class="avatar" aria-hidden="true"><img class="photo" src="http://localhost:8000${PHOTO}" alt="" decoding="async"/></span>`);
  assert.equal(face({ photoUrl: PHOTO, preview: 'blob:http://localhost:3000/chosen' }),
    '<span class="avatar" aria-hidden="true"><img class="photo" src="blob:http://localhost:3000/chosen" alt="" decoding="async"/></span>');
  const css = fs.readFileSync(path.join(root, 'components/pivot/profile-face.module.css'), 'utf8');
  // min-height 0: 고른 세로 사진 미리보기가 grid 동그라미 밖으로 늘어나지 않게 (브라우저 점검이 실제 크기를 잰다).
  for (const part of [/width: 100%/, /height: 100%/, /min-width: 0/, /min-height: 0/, /border-radius: 50%/, /object-fit: cover/]) {
    assert.match(css, part);
  }
});

test('uploadProfileImage sends the photo itself with its own type, the CSRF token and the session cookie', async () => {
  const calls = [];
  const fetch = async (url, init) => {
    calls.push({ url, init });
    if (url.endsWith('/api/v1/auth/session')) return { ok: true, status: 200, json: async () => ({ csrfToken: 'csrf-photo' }) };
    return { ok: true, status: 200, json: async () => ({ nickname: '미뉴', profileImageUrl: PHOTO }) };
  };
  const api = loader({ fetch, window: { dispatchEvent() {} }, Event })('lib/api.ts');
  const photo = bytes(2048, 'image/webp');
  const profile = await api.uploadProfileImage(photo);
  const put = calls.find(call => call.init.method === 'PUT');
  assert.equal(put.url, 'http://localhost:8000/api/v1/users/me/profile-image');
  assert.equal(put.init.body, photo);
  assert.equal(put.init.headers.get('Content-Type'), 'image/webp');
  assert.equal(put.init.headers.get('X-CSRF-Token'), 'csrf-photo');
  assert.equal(put.init.credentials, 'include');
  assert.equal(put.init.cache, 'no-store');
  assert.equal(profile.profileImageUrl, PHOTO);
});
