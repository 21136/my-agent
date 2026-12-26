import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const ts = createRequire(import.meta.url)("typescript");
const ws = readFileSync(new URL("../src/api/ws.ts", import.meta.url), "utf8");
const shell = readFileSync(new URL("../src/shells/unified/index.ts", import.meta.url), "utf8");
const css = readFileSync(new URL("../src/shells/unified/unified.css", import.meta.url), "utf8");
const ast = ts.createSourceFile("index.ts", shell, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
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

test("session.memory contract accepts optional compaction and recall metadata", () => {
  const start = ws.indexOf('type: "session.memory"');
  const body = ws.slice(start, ws.indexOf('type: "turn.start"', start));
  assert.match(body, /compact_count\?: number/);
  assert.match(body, /compact_status\?: string/);
  assert.match(body, /recall_sources\?: string\[\]/);
  assert.match(body, /compact_background\?: string/);
  assert.match(body, /compact_experiment\?: string/);
});

test("token summary preserves context occupancy and reveals details only on demand", () => {
  const update = findFunction("updateTokenBar");
  assert.match(update, /上下文 \${Math\.round\(ratio \* 100\)}%/);
  assert.match(update, /已压缩 \${lastMemoryDetails\.compactCount} 次/);
  assert.match(update, /<details class=\"unified-memory-details\"/);
  assert.match(update, /最近压缩：/);
  assert.match(update, /记忆来源：/);
  assert.match(update, /escapeHtml\(source\)/);
  assert.match(update, /slice\(0, 20\)/);
  assert.match(update, /后台压缩：/);
  assert.match(update, /自动策略实验：/);
  assert.match(update, /escapeHtml\(lastMemoryDetails\.compactBackground\)/);
  assert.match(update, /escapeHtml\(lastMemoryDetails\.compactExperiment\)/);
  assert.match(update, /detailsWereOpen \? " open" : ""/);
  assert.match(update, /querySelector<HTMLDetailsElement>\("\.unified-memory-details"\)\?\.open/);
});

test("memory details stay compact and wrap safely without a blocking overlay", () => {
  assert.match(css, /\.unified-memory-details > summary\s*\{[^}]*cursor:\s*pointer/s);
  assert.match(css, /\.unified-memory-details > p\s*\{[^}]*overflow-wrap:\s*anywhere/s);
  assert.doesNotMatch(css, /\.unified-memory-details\s*\{[^}]*position:\s*fixed/s);
});
