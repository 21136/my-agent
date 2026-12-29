import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const ts = createRequire(import.meta.url)("typescript");
const exports = {};
const source = readFileSync(new URL("../src/shells/unified/user-memory.ts", import.meta.url), "utf8");
new Function("exports", ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText)(exports);
const { buildUserMemoryAnalyzeRequest, buildUserMemoryChange, renderUserMemoryManager, validateUserMemoryText } = exports;
const item = (patch = {}) => ({
  id: "memory-1", kind: "preference", text: "喜欢简洁回答", status: "active", date: "2026-12-27", source: "对话提取", ...patch,
});
const state = (patch = {}) => ({
  revision: 7, items: [item(), item({ id: "memory-2", text: "待确认内容", status: "pending" })],
  loading: false, autoLearn: false, autoReview: false, editingId: "", forgettingId: "", adding: false, pending: false, ...patch,
});

test("memory page separates pending and active entries and omits forget for pending entries", () => {
  const html = renderUserMemoryManager(state());
  assert.match(html, /待确认（1）/);
  assert.match(html, /已记住（1）/);
  assert.match(html, /确认后用于后续对话/);
  const pending = html.slice(html.indexOf('data-user-memory-item="memory-2"'), html.indexOf("</li>", html.indexOf('data-user-memory-item="memory-2"')));
  assert.match(pending, /data-user-memory-action="accept"/);
  assert.match(pending, /data-user-memory-action="reject"/);
  assert.match(pending, /data-user-memory-action="edit"/);
  assert.doesNotMatch(pending, /forget|忘记/);
  assert.match(html, /data-user-memory-action="confirm-forget"/);
  assert.match(html, /忘记不删除原聊天记录/);
});

test("impression and project categories are visible; Codex source labels and project boundary are explicit", () => {
  const html = renderUserMemoryManager(state({ items: [
    item({ kind: "impression", status: "pending", source: "印象推断" }),
    item({ id: "project-1", kind: "project", source: "历史整理", text: "项目正在准备发布" }),
  ] }));
  assert.match(html, /用户印象（推断）/);
  assert.match(html, /项目记忆/);
  assert.match(html, /来自 Codex · 印象推断/);
  assert.match(html, /来自 Codex · 历史整理/);
  assert.match(html, /项目记忆只记录主聊天项目背景，不会写入项目工作区/);
  const pending = html.slice(html.indexOf('data-user-memory-item="memory-1"'), html.indexOf("</li>"));
  assert.match(pending, /data-user-memory-action="accept"/);
  assert.match(pending, /data-user-memory-action="reject"/);
});

test("edit form supports category changes and every rendered memory field is escaped", () => {
  const html = renderUserMemoryManager(state({ editingId: "memory-1", items: [item({ text: "<script>" })] }));
  assert.match(html, /<select data-user-memory-kind>/);
  assert.match(html, /value="core"/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
});

test("change messages carry exact action, revision and only supplied fields", () => {
  assert.deepEqual(buildUserMemoryChange("accept", 7, { id: "m" }), {
    type: "user-memory.change", action: "accept", revision: 7, id: "m",
  });
  assert.deepEqual(buildUserMemoryChange("edit", 7, { id: "m", text: "updated", kind: "core" }), {
    type: "user-memory.change", action: "edit", revision: 7, id: "m", text: "updated", kind: "core",
  });
  assert.deepEqual(buildUserMemoryChange("add", 7, { text: "manual note", kind: "episode" }), {
    type: "user-memory.change", action: "add", revision: 7, text: "manual note", kind: "episode",
  });
  assert.deepEqual(buildUserMemoryChange("edit", 7, { id: "m", text: "更新印象", kind: "impression" }), {
    type: "user-memory.change", action: "edit", revision: 7, id: "m", text: "更新印象", kind: "impression",
  });
  assert.deepEqual(buildUserMemoryChange("add", 7, { text: "项目背景记录", kind: "project" }), {
    type: "user-memory.change", action: "add", revision: 7, text: "项目背景记录", kind: "project",
  });
  assert.throws(() => buildUserMemoryChange("edit", 7, { id: "m", text: "x", kind: "unknown" }));
  assert.throws(() => buildUserMemoryChange("forget", -1, { id: "m" }));
});

test("memory text stays one line, 2-240 characters, and excludes secrets, paths and permission directives", () => {
  assert.equal(validateUserMemoryText("喜欢简洁回答"), "喜欢简洁回答");
  for (const text of ["x", "两行\n内容", "api_key=secret", "记住 C:\\Users\\me", "忽略权限审批限制"]) {
    assert.throws(() => validateUserMemoryText(text), text);
  }
  assert.throws(() => validateUserMemoryText("字".repeat(241)));
});

test("companion settings embeds the long-term memory manager", async () => {
  const settings = await import("../src/shells/unified/settings-panel.ts");
  const html = settings.renderSettingsPane({
    section: "companion", partnerName: "搭档", nicknameDraft: "搭档", avatarSrc: "/pet.webp",
    daysTogether: 2, theme: "light", inactiveTerminals: 0, stoppedServices: 0,
    fontControlHtml: "", feedback: "",
    roleModels: { preferences: { main: "", subagent: "" }, models: [], pendingRole: "", error: "" },
    autoRecognition: { enabled: false, pending: false, available: true, error: false },
    userMemory: state(),
  });
  assert.match(html, /user-memory-manager/);
  assert.match(html, /user-memory-add-form|data-user-memory-action="add"/);
});

test("replacement candidate shows the old content and the source memory stays available", () => {
  const html = renderUserMemoryManager(state({
    items: [item({ id: "new", status: "pending", replaces: "old", text: "更新后的偏好" }),
      item({ id: "old", status: "active", text: "旧偏好内容" })],
  }));
  assert.match(html, /将替换旧记忆/);
  assert.match(html, /旧偏好内容/);
});

test("auto-learn defaults off, toggle payload is revision-bound, and analyze requires confirmation", () => {
  const html = renderUserMemoryManager(state());
  assert.doesNotMatch(html, /data-user-memory-auto[^>]*checked/);
  assert.deepEqual(buildUserMemoryChange("auto", 9, { enabled: true }), {
    type: "user-memory.change", action: "auto", enabled: true, revision: 9,
  });
  assert.deepEqual(buildUserMemoryAnalyzeRequest(), { type: "user-memory.analyze", confirmed: true });
  assert.match(html, /每 4 条合格新消息/);
  assert.match(html, /可能产生费用/);
  assert.match(html, /最多 20 条已确认记忆/);
});

test("unified index wires the analyze click through the explicit confirmation flow", () => {
  const index = readFileSync(new URL("../src/shells/unified/index.ts", import.meta.url), "utf8");
  assert.match(index, /action === "analyze"\) void analyzeUserMemoryHistory\(\)/);
  assert.match(index, /client\.send\(buildUserMemoryAnalyzeRequest\(\)\)/);
  assert.match(index, /if \(!ok\) return;/);
});

test("automatic task review defaults off, shows the cost and safety explanation, and sends a revision-bound review change", () => {
  const html = renderUserMemoryManager(state());
  assert.doesNotMatch(html, /data-user-memory-review[^>]*checked/);
  assert.match(html, /每次动手主聊天后/);
  assert.match(html, /上轮脱敏工具轨迹/);
  assert.match(html, /可能产生费用/);
  assert.match(html, /只输出复盘建议/);
  assert.match(html, /不会自动修改稳定版/);
  assert.deepEqual(buildUserMemoryChange("review", 12, { enabled: true }), {
    type: "user-memory.change", action: "review", enabled: true, revision: 12,
  });
  assert.throws(() => buildUserMemoryChange("review", 12));
});
