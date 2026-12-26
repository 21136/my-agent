import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const ts = createRequire(import.meta.url)("typescript");
const cache = new Map();
function load(url) {
  if (cache.has(url.href)) return cache.get(url.href);
  const exports = {};
  cache.set(url.href, exports);
  const js = ts.transpileModule(readFileSync(url, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  new Function("exports", "require", "window", "WebSocket", "crypto", js)(
    exports,
    (id) => {
      assert.ok(id.startsWith("."), `unexpected runtime dependency ${id}`);
      return load(new URL(id.endsWith(".ts") ? id : `${id}.ts`, url));
    },
    { setTimeout: () => 1, clearTimeout() {}, myAgentDesktop: {} },
    undefined,
    globalThis.crypto,
  );
  return exports;
}

const { formatUserMessageHtml } = load(new URL("../src/user-message.ts", import.meta.url));
const GOAL_ID = "0123456789abcdef0123456789abcdef";

test("historical goal status and abandon commands display as Chinese operations", () => {
  assert.equal(formatUserMessageHtml(`/goal status:${GOAL_ID}`), "查看任务进度");
  assert.equal(formatUserMessageHtml(`/goal abandon:${GOAL_ID}`), "放弃任务");
  assert.equal(formatUserMessageHtml(`/GOAL STATUS:${GOAL_ID.toUpperCase()}`), "查看任务进度");
});

test("only exact 32-hex goal controls are localized; ordinary user content is preserved", () => {
  const lookalike = `/goal status:${GOAL_ID.slice(1)}`;
  assert.equal(formatUserMessageHtml(lookalike), lookalike);
  assert.equal(formatUserMessageHtml(`/goal abandon:${GOAL_ID} please`), `/goal abandon:${GOAL_ID} please`);
  assert.equal(formatUserMessageHtml(`我问的是 /goal status:${GOAL_ID}`), `我问的是 /goal status:${GOAL_ID}`);
  assert.equal(formatUserMessageHtml("继续执行任务"), "继续执行任务");
});

test("localization is applied to the user-message body renderer, without changing attachment markup", () => {
  const html = formatUserMessageHtml(
    `[附件]\n- brief.txt → workspace/brief.txt (text/plain)\n\n/goal status:${GOAL_ID}`,
    (text) => `<strong>${text}</strong>`,
  );
  assert.match(html, /history-attachment-chip/);
  assert.match(html, /<strong>\s*\u67e5\u770b\u4efb\u52a1\u8fdb\u5ea6\s*<\/strong>/);
  assert.doesNotMatch(html, new RegExp(GOAL_ID));
});
