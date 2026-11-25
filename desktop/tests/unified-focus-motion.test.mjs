import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const ts = require('typescript');
const source = readFileSync(new URL('../src/shells/unified/index.ts', import.meta.url), 'utf8');
const ast = ts.createSourceFile('index.ts', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
const functions = new Map();
function visit(node) {
  if (ts.isFunctionDeclaration(node) && node.name) functions.set(node.name.text, node.getText(ast));
  ts.forEachChild(node, visit);
}
visit(ast);
function loadFunction(name, args) {
  assert.ok(functions.has(name), `expected ${name} helper in unified shell`);
  const js = ts.transpileModule(functions.get(name), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  return new Function(...args, `${js}; return ${name};`)(...args.map((_, i) => `arg${i}`));
}

test('composer focus is restored only for an explicit chat return and does not scroll', () => {
  const focusComposerAfterExplicitReturn = loadFunction('focusComposerAfterExplicitReturn', ['input', 'explicitReturn']);
  const calls = [];
  const input = { focus: (options) => calls.push(options) };
  focusComposerAfterExplicitReturn(input, false);
  assert.deepEqual(calls, []);
  focusComposerAfterExplicitReturn(input, true);
  assert.deepEqual(calls, [{ preventScroll: true }]);
  focusComposerAfterExplicitReturn({ disabled: true, focus: () => calls.push('disabled') }, true);
  assert.deepEqual(calls, [{ preventScroll: true }]);
  assert.match(source, /showNowChat\(true\)/);
  assert.match(source, /showNowChat\(restoreComposerFocus\)/);
});

test('settings rebuild preserves focus only from a visible active category control', () => {
  const capture = loadFunction('captureVisibleSettingsCategoryControl', ['settingsEl', 'activeElement']);
  const restore = loadFunction('restoreSettingsCategoryFocusAfterRebuild', ['settingsEl', 'section', 'sourceControl', 'currentActiveElement', 'body']);
  const focused = [];
  const tab = { isConnected: true, getClientRects: () => [1], matches: selector => selector === '[data-settings-section]' };
  const mobileSelect = { isConnected: true, getClientRects: () => [1], matches: selector => selector === '.settings-category-mobile' };
  const settingsEl = {
    contains: element => element === tab || element === mobileSelect,
    querySelector: selector => ({ focus: options => focused.push([selector, options]) }),
  };
  const body = {};
  assert.equal(capture(settingsEl, tab), 'tab');
  assert.equal(capture(settingsEl, mobileSelect), 'mobile');
  assert.equal(capture(settingsEl, { ...tab, getClientRects: () => [] }), null);
  assert.equal(capture(settingsEl, { ...tab, isConnected: false }), null);
  assert.equal(capture(settingsEl, { isConnected: true, getClientRects: () => [1], matches: () => false }), null);

  restore(settingsEl, 'models', 'tab', body, body);
  assert.deepEqual(focused, [['[data-settings-section="models"]', { preventScroll: true }]]);
  const elsewhere = { isConnected: true };
  restore(settingsEl, 'runtime', 'mobile', elsewhere, body);
  assert.equal(focused.length, 1, 'do not steal focus after it moved elsewhere');
  assert.match(source, /captureVisibleSettingsCategoryControl\(settingsEl, document\.activeElement\)/);
  assert.match(source, /restoreSettingsCategoryFocusAfterRebuild\(settingsEl, section, categoryFocus, document\.activeElement, document\.body\)/);
});
test('all shell reveal scrolls respect reduced-motion preference', () => {
  const scrollBehaviorForMotion = loadFunction('scrollBehaviorForMotion', ['prefersReducedMotion']);
  assert.equal(scrollBehaviorForMotion(false), 'smooth');
  assert.equal(scrollBehaviorForMotion(true), 'auto');
  assert.doesNotMatch(source, /behavior:\s*['"]smooth['"]/);
  assert.match(source, /motionQuery\.matches\s*\?\s*"auto"\s*:\s*"smooth"/);
});
