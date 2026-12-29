import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import path from "node:path";
const require = createRequire(import.meta.url);
const esbuild = require("esbuild");
async function loadTimeline() {
  const result = await esbuild.build({ entryPoints: [path.resolve(import.meta.dirname, "../src/shells/activity-timeline.ts")], bundle: true, write: false, platform: "node", format: "esm", logLevel: "silent" });
  return import("data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64"));
}
const { renderActivityTimeline } = await loadTimeline();

test("history uses concrete Chinese actions and no companion narration", () => {
  const html = renderActivityTimeline({ kind: "process", lines: [], reasoning: "", collapsed: false, turnKey: "history-copy", entries: [
    { kind: "tool", callId: "read", tool: "read_file", path: "workspace/src/feature.ts", summary: "workspace/src/feature.ts", status: "ok", startedAt: 1, endedAt: 2 },
    { kind: "tool", callId: "write", tool: "patch_file", path: "workspace/src/feature.ts", summary: "workspace/src/feature.ts", endSummary: "完成", status: "ok", startedAt: 3, endedAt: 4 },
  ] }, { liveTurn: false, toolsFoldOpen: true });
  assert.match(html, /读取 feature\.ts/);
  assert.match(html, /修补 feature\.ts/);
  assert.match(html, /workspace\/src\/feature\.ts/);
  assert.match(html, /已完成/);
  assert.doesNotMatch(html, /小魔王|打工仔|提笔把新内容|仔细核对一下上下文/);
});

test("history preserves rename, failure logs and complete diff evidence", () => {
  const filePath = "workspace/src/private-view.ts";
  const diff = "--- a/private-view.ts\n+++ b/private-view.ts\n@@ -1 +1 @@\n-old\n+new";
  const html = renderActivityTimeline({ kind: "process", lines: [], reasoning: "", collapsed: false, turnKey: "history-evidence", entries: [
    { kind: "tool", callId: "failure", tool: "patch_file", path: filePath, summary: filePath, endSummary: "权限拒绝", status: "fail", logsTail: "DENIED: permission\ntrace line", diff, startedAt: 10, endedAt: 11 },
  ] }, { liveTurn: false, toolsFoldOpen: true });
  assert.match(html, /data-tool-rename="patch_file"/);
  assert.match(html, /title="workspace\/src\/private-view\.ts">workspace\/src\/private-view\.ts/);
  assert.match(html, /未完成/);
  assert.match(html, /权限拒绝/);
  assert.match(html, /DENIED: permission/);
  assert.match(html, /查看改动 · \+1 −1/);
  assert.match(html, /-old/);
  assert.match(html, /\+new/);
});

test("history styling is scoped and uses a fine scrollbar", async () => {
  const css = await (await import("node:fs/promises")).readFile(path.resolve(import.meta.dirname, "../src/shells/unified/history-refine.css"), "utf8");
  assert.match(css, /work-activity-history-body/);
  assert.match(css, /scrollbar-width:\s*thin/);
  assert.match(css, /@media \(max-width: 620px\)/);
});
