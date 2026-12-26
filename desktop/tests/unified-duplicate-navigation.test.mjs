import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const base = new URL("../src/shells/unified/", import.meta.url);
const read = (name) => readFileSync(new URL(name, base), "utf8");
const settings = read("settings-panel.ts");
const settingsCss = read("settings-panel.css");
const toolsCss = read("single-chat-tools.css");
const devPanel = read("shell-dev-panel.ts");
const devCss = read("shell-dev-panel.css");

test("settings exposes one keyboard-accessible category control at compact widths", () => {
  assert.match(settings, /<nav class="settings-category-nav" aria-label="设置分类">[\s\S]*?data-settings-section=/);
  assert.match(settings, /<select class="settings-category-mobile" aria-label="设置分类">/);
  assert.match(settingsCss, /\.settings-category-mobile\s*\{\s*display:\s*none\s*;?\s*\}/,
    "wide layouts keep the native select out of the focus order");
  assert.match(settingsCss, /\.settings-pane :is\(button, input, select, summary\):focus-visible/);
  assert.match(settingsCss, /\.settings-category-nav button:focus-visible/);

  const compactRules = `${settingsCss}\n${toolsCss}`.split(/@media\s*\(max-width:\s*720px\)/).slice(1).join("\n");
  assert.match(compactRules, /\.settings-category-nav[^{}]*\{[^}]*display:\s*none\s*!important/i,
    "tabs must leave the focus order when the compact dropdown is active");
  assert.match(compactRules, /\.settings-category-mobile[^{}]*\{[^}]*display:\s*block/i,
    "native select must be the sole compact-width navigation control");
});

test("dual-lane keeps its standalone return control but hides it beside the canonical shell header", () => {
  assert.match(devPanel, /data-shell-dev-back-chat[^>]*title="standalone 时返回聊天">回到对话/,
    "standalone rendering and the existing event target remain available");
  assert.match(devPanel, /id="shell-dev-page-heading">进化空间/);
  assert.match(devPanel, /data-space-phase-label/);
  assert.match(devPanel, /<ol[^>]*data-space-milestones/);
  assert.match(devPanel, /data-space-chat-review/);
  assert.match(devPanel, /<pre[^>]*data-shell-dev-stable-files/);
  assert.match(devPanel, /<pre[^>]*data-shell-dev-sandbox-files/);
  assert.match(devPanel, /<pre[^>]*data-space-history/);
  assert.match(devPanel, /<button[^>]*data-shell-dev-restore-snapshot[^>]*hidden/);
  assert.match(devPanel, /data-shell-dev-sync-stable[^>]*title="把当前稳定版同步进实验区"[^>]*>同步到实验/);
  assert.match(devCss, /\.unified-tool-region[^{}]*:has\(#unified-shell-dev[^{}]*\)\s+\.dual-lane-back-chat\s*\{[^}]*display:\s*none\s*!important/s,
    "mounted dual-lane must not duplicate the shell header return button");
});
