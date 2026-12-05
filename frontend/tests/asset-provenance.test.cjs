const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');

const root = path.join(__dirname, '..');
const provenanceRoot = path.join(root, 'docs/asset-provenance');
const publicRoot = path.join(root, 'public');
const readJson = file => JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
function filesIn(folder) {
  return fs.readdirSync(folder, { withFileTypes: true }).flatMap(entry => {
    const file = path.join(folder, entry.name);
    return entry.isDirectory() ? filesIn(file) : [file];
  });
}
const provenanceFiles = filesIn(provenanceRoot).filter(file => file.endsWith('.json'));
const manifests = provenanceFiles.map(readJson);

test('design records are retained outside public and no public JSON carries Figma identities', () => {
  const retained = provenanceFiles.map(file => path.relative(provenanceRoot, file).replaceAll('\\', '/'));
  for (const expected of [
    'admin/sources.json', 'admin/member-sources.json', 'admin/notice-sources.json',
    'admin/report-sources.json', 'admin/statistics-sources.json',
    'pivot/sources.json', 'pivot/bc-sources.json', 'pivot/debate/sources.json', 'pivot/detail/sources.json',
    'pivot/home/sources.json', 'pivot/home/chrome/sources.json', 'pivot/home/search/sources.json',
    'pivot/inquiry/sources.json', 'pivot/loading/sources.json', 'pivot/my/sources.json',
    'pivot/report/sources.json', 'pivot/saved/sources.json', 'pivot/splash/sources.json',
    'pivot/moving-gradient/source.json', 'pivot/moving-gradient/features.json',
  ]) {
    assert.ok(retained.includes(expected), 'Missing retained design record: ' + expected);
  }
  for (const relative of retained) {
    assert.equal(fs.existsSync(path.join(publicRoot, relative)), false, 'Design record is publicly served: ' + relative);
  }
  function rejectDesignIdentity(value, file) {
    if (!value || typeof value !== 'object') return;
    for (const [key, child] of Object.entries(value)) {
      assert.ok(!['fileKey', 'nodeId', 'frameId', 'figmaAsset', 'figmaImageHash'].includes(key), 'Design metadata in public JSON: ' + file);
      rejectDesignIdentity(child, file);
    }
  }
  for (const file of filesIn(publicRoot).filter(file => file.endsWith('.json'))) rejectDesignIdentity(readJson(file), file);
});

test('onboarding runtime mapping contains only required asset fields and preserves every asset lookup', () => {
  const runtime = readJson(path.join(root, 'lib/pivot/onboarding-assets.json'));
  const source = readJson(path.join(provenanceRoot, 'pivot/bc-sources.json'));
  assert.deepEqual(runtime, source.assets.map(({ screen, variable, file }) => ({ screen, variable, file })));
  assert.ok(runtime.length > 0);
  const lookups = new Set();
  for (const asset of runtime) {
    assert.deepEqual(Object.keys(asset).sort(), ['file', 'screen', 'variable']);
    const lookup = asset.screen + '/' + asset.variable;
    assert.ok(!lookups.has(lookup), 'Ambiguous onboarding asset: ' + lookup);
    lookups.add(lookup);
    assert.equal(path.basename(asset.file), asset.file);
    assert.ok(fs.statSync(path.join(publicRoot, 'pivot', asset.file)).size > 0, 'Missing onboarding image: ' + lookup);
  }
});

function runtimeImports(source, file) {
  const parsed = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
  const imports = [];
  function inspect(node) {
    if ((ts.isImportDeclaration(node) && !node.importClause?.isTypeOnly) || (ts.isExportDeclaration(node) && !node.isTypeOnly)) {
      if (node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) imports.push(node.moduleSpecifier.text);
    } else if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
      (ts.isIdentifier(node.expression) && node.expression.text === 'require')) && node.arguments[0] && ts.isStringLiteral(node.arguments[0])) {
      imports.push(node.arguments[0].text);
    }
    ts.forEachChild(node, inspect);
  }
  inspect(parsed);
  return imports;
}

test('client import graph cannot bundle provenance documents or their Figma identifiers', () => {
  const sourceFiles = ['app', 'components', 'lib', 'mocks'].flatMap(folder => filesIn(path.join(root, folder)))
    .filter(file => /\.(?:[cm]?js|tsx?)$/.test(file));
  const queue = sourceFiles.filter(file => /^\s*["']use client["']/.test(fs.readFileSync(file, 'utf8')));
  const seen = new Set();
  const identities = [...new Set(manifests.map(manifest => manifest.fileKey).filter(Boolean))];
  const resolve = (file, name) => {
    const base = name.startsWith('@/') ? path.join(root, name.slice(2)) : name.startsWith('.') ? path.resolve(path.dirname(file), name) : null;
    if (!base) return null;
    return [base, ...['.ts', '.tsx', '.js', '.json'].map(ext => base + ext), ...['index.ts', 'index.tsx', 'index.js'].map(index => path.join(base, index))]
      .find(candidate => fs.existsSync(candidate) && fs.statSync(candidate).isFile());
  };
  while (queue.length) {
    const file = queue.pop();
    if (seen.has(file)) continue;
    seen.add(file);
    const relative = path.relative(root, file).replaceAll('\\', '/');
    assert.ok(!relative.startsWith('docs/asset-provenance/'), 'Client imports a design record: ' + relative);
    const source = fs.readFileSync(file, 'utf8');
    for (const identity of identities) assert.ok(!source.includes(identity), 'Client module contains a Figma file identity: ' + relative);
    assert.doesNotMatch(source, /https:\/\/www\.figma\.com\/api\/mcp\/asset\//, 'Client module contains a design download URL: ' + relative);
    if (!/\.(?:[cm]?js|tsx?)$/.test(file)) continue;
    for (const name of runtimeImports(source, file)) {
      const dependency = resolve(file, name);
      if (dependency) queue.push(dependency);
    }
  }
  assert.ok(seen.has(path.join(root, 'lib/pivot/onboarding-assets.json')), 'Onboarding must use the minimal runtime mapping');
});
