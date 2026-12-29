import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const ts = createRequire(import.meta.url)("typescript");
const ws = readFileSync(new URL("../src/api/ws.ts", import.meta.url), "utf8");
const shell = readFileSync(new URL("../src/shells/unified/index.ts", import.meta.url), "utf8");
const css = readFileSync(new URL("../src/shells/unified/unified.css", import.meta.url), "utf8");
const meter = readFileSync(new URL('../src/shells/unified/memory-meter.ts', import.meta.url), 'utf8');
const ast = ts.createSourceFile("index.ts", shell + '\n' + meter, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
function findFunction(name) {
  let found = null;
  const visit = node => {
    if (ts.isFunctionDeclaration(node) && node.name?.text === name) found = node.getText(ast);
    ts.forEachChild(node, visit);
  };
  visit(ast);
  assert.ok(found, `${name} exists`);
  return found;
}

function createTokenBar() {
  return {
    className: "",
    innerHTML: "",
    title: "",
    classList: { add() {} },
    querySelector(selector) {
      if (selector !== ".unified-memory-details") return null;
      return this.innerHTML.includes('<details class="unified-memory-details" open>') ? { open: true } : null;
    },
  };
}

function extractUpdateTokenBar(tokenBar, state = {}) {
  const source = ts.transpile(findFunction("updateTokenBar"), { target: ts.ScriptTarget.ES2020 });
  const factory = new Function("tokenBar", "escapeHtml", "syncComposerMetaVisibility", "state", `
    let lastTokenUsage = state.lastTokenUsage;
    let lastTokenLimit;
    let lastMemoryDetails = {};
    ${source}
    return { updateTokenBar, get lastTokenUsage() { return lastTokenUsage; } };
  `);
  return factory(tokenBar, value => String(value).replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]), () => {}, state);
}

test("session.memory contract accepts optional compaction and recall metadata", () => {
  const start = ws.indexOf('type: "session.memory"');
  const body = ws.slice(start, ws.indexOf('type: "turn.start"', start));
  assert.match(body, /compact_count\?: number/);
  assert.match(body, /compact_status\?: string/);
  assert.match(body, /recall_sources\?: string\[\]/);
  assert.match(body, /compact_background\?: string/);
  assert.match(body, /compact_experiment\?: string/);
});

test("token summary renders exact occupancy and memory details, and preserves open state", () => {
  const tokenBar = createTokenBar();
  const { updateTokenBar } = extractUpdateTokenBar(tokenBar);

  updateTokenBar(3000, 1000000, {
    compactCount: 0,
    compactStatus: '<done & "safe">',
    recallSources: ['source <one> & "two"'],
    compactBackground: "background <ok>",
    compactExperiment: "experiment & ok",
  });
  assert.match(tokenBar.innerHTML, /上下文 0\.3%/);
  assert.doesNotMatch(tokenBar.innerHTML, /上下文 0%/);
  assert.match(tokenBar.innerHTML, /已压缩 0 次/);
  assert.match(tokenBar.innerHTML, /3,000 \/ 1,000,000 tokens/);
  assert.match(tokenBar.innerHTML, /最近压缩：&lt;done &amp; &quot;safe&quot;&gt;/);
  assert.match(tokenBar.innerHTML, /记忆来源：source &lt;one&gt; &amp; &quot;two&quot;/);
  assert.match(tokenBar.innerHTML, /后台压缩：background &lt;ok&gt;/);
  assert.match(tokenBar.innerHTML, /自动策略实验：experiment &amp; ok/);

  tokenBar.innerHTML = tokenBar.innerHTML.replace('<details class="unified-memory-details">', '<details class="unified-memory-details" open>');
  updateTokenBar(3000, 1000000, { compactCount: 0, compactStatus: "updated" });
  assert.match(tokenBar.innerHTML, /<details class="unified-memory-details" open>/);
  assert.match(tokenBar.innerHTML, /最近压缩：updated/);
  assert.match(tokenBar.innerHTML, /已压缩 0 次/);
});

test("memory details summary remains compact and content wraps safely", () => {
  assert.match(css, /\.unified-memory-details > summary\s*\{[^}]*cursor:\s*pointer/s);
  assert.match(css, /\.memory-panel > p\s*\{[^}]*overflow-wrap:\s*anywhere/s);
  assert.doesNotMatch(css, /\.unified-memory-details\s*\{[^}]*position:\s*fixed/s);
});

test('context stays inside composer and cannot activate a separate status row', () => {
  const footer = shell.slice(shell.indexOf('<footer class="unified-composer"'),shell.indexOf('</footer>',shell.indexOf('<footer class="unified-composer"')));
  assert.match(footer,/id="unified-token-bar"[\s\S]*id="unified-mode-toggle"/);
  assert.doesNotMatch(findFunction('syncComposerMetaVisibility'),/tokenBar|tokenVisible/);
  const bar = createTokenBar();
  extractUpdateTokenBar(bar).updateTokenBar(1,1000000);
  assert.match(bar.innerHTML,/&lt;0\.1%/);
});
