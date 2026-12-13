const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');

// Exercise the real component's handlers with persistent hook slots.
function componentHarness(login = async () => {}) {
  const slots = [], effects = [], cleanups = [], calls = [];
  let cursor = 0, mounted = true, lateStateWrites = 0, successes = 0;
  const react = {
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = initial;
      return [slots[index], value => {
        if (!mounted) lateStateWrites++;
        slots[index] = typeof value === 'function' ? value(slots[index]) : value;
      }];
    },
    useRef(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = { current: initial };
      return slots[index];
    },
    useEffect(effect, dependencies) {
      const index = cursor++;
      if (!(index in slots) || dependencies.some((value, i) => value !== slots[index][i])) {
        slots[index] = dependencies;
        effects.push(() => { cleanups[index]?.(); cleanups[index] = effect(); });
      }
    },
  };
  const dependencies = {
    react,
    'react/jsx-runtime': require('react/jsx-runtime'),
    '@/lib/pivot/local-login': {
      loginLocalAccount(input, options) {
        calls.push({ input, options });
        return login(input, options);
      },
    },
    './pivot-ui': { PrimaryButton: 'button' },
    './pivot.module.css': { default: {}, __esModule: true },
  };
  const source = fs.readFileSync(path.join(__dirname, '../components/pivot/local-password-login.tsx'), 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
  } }).outputText;
  const mod = { exports: {} };
  vm.runInNewContext(code, {
    module: mod, exports: mod.exports, AbortController, Error,
    require(name) {
      if (!(name in dependencies)) throw Error('Unexpected local login dependency: ' + name);
      return dependencies[name];
    },
  });
  function render(props = {}) {
    cursor = 0;
    const view = mod.exports.LocalPasswordLogin({
      disabled: false, onSuccess() { successes++; }, ...props,
    });
    effects.splice(0).forEach(effect => effect());
    return view;
  }
  function find(view, predicate) {
    if (!view || typeof view !== 'object') return null;
    if (predicate(view)) return view;
    for (const child of [view.props?.children].flat(Infinity)) {
      const found = find(child, predicate);
      if (found) return found;
    }
    return null;
  }
  const field = (view, name) => find(view, element => element.type === 'input' && element.props.name === name);
  return {
    render, find, field, calls,
    input(name, value, props = {}) {
      field(render(props), name).props.onChange({ target: { value } });
    },
    submit(view = render()) { return view.props.onSubmit({ preventDefault() {} }); },
    unmount() { cleanups.forEach(cleanup => cleanup?.()); mounted = false; },
    get successes() { return successes; },
    get lateStateWrites() { return lateStateWrites; },
  };
}

test('local password form starts with an empty masked password and refuses incomplete or disabled submissions', async () => {
  const app = componentHarness();
  const view = app.render();
  assert.equal(app.field(view, 'password').props.type, 'password');
  assert.equal(app.field(view, 'password').props.value, '');
  assert.equal(app.field(view, 'password').props.autoComplete, 'current-password');
  await app.submit(view);
  app.input('password', 'fixture-only-password');
  await app.submit(app.render({ disabled: true }));
  app.input('email', ' ');
  await app.submit();
  app.input('email', 'local-demo@example.com');
  app.input('password', 'x'.repeat(129));
  await app.submit();
  assert.equal(app.calls.length, 0);
  app.unmount();
});

test('repeated submit before React renders sends one request and disables controls while pending', async () => {
  let release;
  const app = componentHarness(() => new Promise(resolve => { release = resolve; }));
  app.input('password', 'fixture-only-password');
  const before = app.render();
  const attempt = app.submit(before);
  await app.submit(before);
  const busy = app.render();
  assert.equal(app.calls.length, 1);
  assert.equal(busy.props['aria-busy'], true);
  assert.equal(app.field(busy, 'password').props.disabled, true);
  assert.equal(app.field(busy, 'email').props.disabled, true);
  assert.equal(app.find(busy, element => element.type === 'button' && element.props.type === 'submit').props.disabled, true);
  release();
  await attempt;
  assert.equal(app.successes, 1);
  assert.equal(app.field(app.render(), 'password').props.value, '');
  assert.equal(app.render().props['aria-busy'], false);
  app.unmount();
});

test('a rejected login shows its user message and allows an explicit retry', async () => {
  let attempt = 0;
  const app = componentHarness(async () => {
    if (++attempt === 1) throw new Error('이메일 또는 비밀번호를 확인해 주세요.');
  });
  app.input('password', 'fixture-only-password');
  await app.submit();
  let view = app.render();
  assert.equal(app.successes, 0);
  assert.match(app.find(view, element => element.props?.role === 'alert').props.children, /비밀번호/);
  assert.equal(app.field(view, 'password').props.disabled, false);
  await app.submit(view);
  view = app.render();
  assert.equal(app.calls.length, 2);
  assert.equal(app.successes, 1);
  assert.equal(app.field(view, 'password').props.value, '');
  assert.equal(app.find(view, element => element.props?.role === 'alert').props.children, '');
  app.unmount();
});

test('unmount aborts the active request and a late success cannot refresh or change state', async () => {
  let release;
  const app = componentHarness(() => new Promise(resolve => { release = resolve; }));
  app.input('password', 'fixture-only-password');
  const attempt = app.submit();
  app.unmount();
  assert.equal(app.calls[0].options.signal.aborted, true);
  release();
  await attempt;
  assert.equal(app.successes, 0);
  assert.equal(app.lateStateWrites, 0);
});

test('unmount ignores a late failed request instead of publishing an error after navigation', async () => {
  let reject;
  const app = componentHarness(() => new Promise((resolve, fail) => { reject = fail; }));
  app.input('password', 'fixture-only-password');
  const attempt = app.submit();
  app.unmount();
  reject(new Error('late fixture failure'));
  await attempt;
  assert.equal(app.successes, 0);
  assert.equal(app.lateStateWrites, 0);
});

test('session recheck after a failure invokes refresh without sending another password request', async () => {
  const app = componentHarness(async () => { throw new Error('로그인 상태를 다시 확인해 주세요.'); });
  app.input('password', 'fixture-only-password');
  await app.submit();
  const button = app.find(app.render(), element =>
    element.type === 'button' && element.props.type === 'button');
  assert.ok(button);
  button.props.onClick();
  assert.equal(app.successes, 1);
  assert.equal(app.calls.length, 1);
  app.unmount();
});
