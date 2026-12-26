import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const stylesheet = readFileSync(new URL("../src/shells/unified/neon-twin.css", import.meta.url), "utf8");
const composerStylesheet = readFileSync(new URL("../src/shells/unified/composer-companion.css", import.meta.url), "utf8");
const baseStylesheet = readFileSync(new URL("../src/shells/unified/unified.css", import.meta.url), "utf8");
const unifiedShell = readFileSync(new URL("../src/shells/unified/index.ts", import.meta.url), "utf8");
const welcomeThemeAssets = [
  ["light", "presence-light.png"],
  ["dark", "presence-dark.png"],
] as const;
const chatThemeAssets = [
  ["light", "chat-background-breeze-day.png"],
  ["dark", "chat-background-breeze-night.png"],
] as const;
const sessionSwitchAssets = [
  ["light", "session-switch-light.jpg"],
  ["dark", "session-switch-dark.jpg"],
] as const;

function assertWallpaperRule(theme: string, asset: string, stateSelector: string): void {
  const rule = new RegExp(
    `html\\[data-theme="${theme}"\\]\\s+\\.unified-shell\\[data-main-focus="chat"\\]\\s+\\.unified-main:has\\(${stateSelector}\\)\\s*\\{([^}]*)\\}`,
    "s",
  );
  const match = stylesheet.match(rule);
  assert.ok(match, `missing ${theme} wallpaper on stable unified-main`);
  assert.match(match[1], new RegExp(`url\\(\"?\\.\\/assets\\/${asset.replaceAll(".", "\\.")}`));
  assert.match(match[1], /var\(--chat-wallpaper-veil,\s*0\)/);
  assert.match(match[1], /clamp\(0,\s*var\(--chat-wallpaper-veil,\s*0\),\s*0\.6\)/);
  assert.match(match[1], /background-size:\s*cover/);
  assert.match(match[1], /background-position:\s*(?:right\s+)?center/);
}

test("welcome wallpapers are anchored to the stable outer main and cover the composer area", () => {
  for (const [theme, asset] of welcomeThemeAssets) {
    assertWallpaperRule(theme, asset, "\\.unified-presence-stage");
  }
});

test("active-chat wallpapers are anchored to the stable outer main, not the scroll viewport", () => {
  for (const [theme, asset] of chatThemeAssets) {
    assertWallpaperRule(theme, asset, "\\.unified-turn-user,\\s*\\.unified-turn-assistant");
  }
  assert.doesNotMatch(stylesheet, /\.unified-chat:has\(/);
});

test("wallpaper veil is opt-in and local welcome copy has theme-aware contrast", () => {
  assert.match(stylesheet, /url\("\.\/assets\/chat-background-breeze-day\.png"\)/);
  assert.doesNotMatch(stylesheet, /linear-gradient\(90deg,\s*rgb\(246 249 255/);
  assert.doesNotMatch(baseStylesheet, /\.unified-shell\[data-main-focus="chat"\]\[data-perspective="project"\]\s+\.unified-stage\s*\{[^}]*38%/s);
  assert.doesNotMatch(baseStylesheet, /\.unified-shell\[data-main-focus="chat"\]\s+\.unified-composer-dock\s*\{[^}]*border-top:\s*1px[^}]*background:\s*color-mix/s);
  assert.match(stylesheet, /background-position:\s*right center/);
  assert.match(stylesheet, /html\[data-theme="light"\][\s\S]*?\.unified-presence-greeting[\s\S]*?text-shadow:/);
  assert.match(stylesheet, /html\[data-theme="dark"\][\s\S]*?\.unified-presence-greeting[\s\S]*?text-shadow:/);
  assert.match(stylesheet, /\.unified-presence-chip\s*\{[^}]*background:\s*color-mix\(in srgb, var\(--ma-surface\) 94%, transparent\)/s);
});

test("chat shell removes the global stage veil and bottom composer band", () => {
  assert.match(
    stylesheet,
    /html\[data-theme\]\s+\.unified-shell\[data-main-focus="chat"\]\[data-perspective="project"\]\s+\.unified-composer-dock\s*\{[^}]*background:\s*transparent[^}]*border-top:\s*0/s,
  );
  assert.doesNotMatch(stylesheet, /linear-gradient\(90deg,\s*rgb\(246 249 255/);
});
test("chat stage and transcript are transparent so the fixed main wallpaper remains continuous", () => {
  assert.match(
    stylesheet,
    /html\[data-theme\]\s+\.unified-shell\[data-main-focus="chat"\]\[data-perspective="project"\]\s+\.unified-stage,\s*html\[data-theme\]\s+\.unified-shell\[data-main-focus="chat"\]\s+\.unified-chat\s*\{\s*background:\s*transparent/s,
  );
  const mainRule = baseStylesheet.match(/\.unified-main\s*\{([^}]*)\}/s);
  const chatRule = baseStylesheet.match(/(?:^|\r?\n)\.unified-chat\s*\{([^}]*)\}/s);
  assert.ok(mainRule && /height:\s*100%/.test(mainRule[1]) && /overflow:\s*hidden/.test(mainRule[1]));
  assert.ok(chatRule && /overflow-y:\s*auto/.test(chatRule[1]));
});

test("composer stays centered and legible without changing the continuous chat wallpaper", () => {
  const widthRule = composerStylesheet.match(
    /html\[data-theme\]\s+\.unified-shell\[data-main-focus="chat"\]\s+\.unified-composer-dock\s*>\s*\*\s*\{([^}]*)\}/s,
  );
  assert.ok(widthRule, "missing bounded composer width");
  assert.match(widthRule[1], /max-width:\s*920px/);
  assert.match(widthRule[1], /width:\s*100%/);
  assert.match(widthRule[1], /margin-inline:\s*auto/);
  assert.match(composerStylesheet, /background:\s*color-mix\(in srgb, var\(--ma-surface\) 97%, var\(--ma-accent\) 3%\)/);
  assert.match(composerStylesheet, /#unified-composer-dock\s*\{[^}]*background:\s*transparent/s);
});
test("session switch surfaces reference themed JPG wallpapers", () => {
  for (const [theme, asset] of sessionSwitchAssets) {
    const rule = new RegExp(
      `html\\[data-theme="${theme}"\\]\\s+\\.sidebar-sessions,[\\s\\S]*?url\\(\"?\\.\\/assets\\/${asset.replaceAll(".", "\\.")}`,
    );
    assert.match(stylesheet, rule);
  }
});

test("both welcome and active-chat background assets are valid 16:9 PNG images", () => {
  for (const [, asset] of [...welcomeThemeAssets, ...chatThemeAssets]) {
    const bytes = readFileSync(new URL(`../src/shells/unified/assets/${asset}`, import.meta.url));
    assert.equal(bytes.subarray(1, 4).toString("ascii"), "PNG");
    const width = bytes.readUInt32BE(16);
    const height = bytes.readUInt32BE(20);
    assert.ok(Math.abs(width / height - 16 / 9) < 0.01, `${asset} should be 16:9`);
  }
});

test("empty presence content still renders before turn-card layout handles project chats", () => {
  const renderStart = unifiedShell.indexOf("function doRender(): void");
  const emptyGuard = unifiedShell.indexOf("if (!curPrints.length && !chat.isWorking())", renderStart);
  const turnCardBranch = unifiedShell.indexOf("if (useTurnCardLayout())", renderStart);
  assert.ok(renderStart >= 0, "doRender must exist");
  assert.ok(emptyGuard > renderStart && emptyGuard < turnCardBranch, "empty state must be handled before project turn-card rendering");
  const emptyBranch = unifiedShell.slice(emptyGuard, turnCardBranch);
  assert.match(emptyBranch, /const presenceHtml = renderBlocksGrouped\(\[\]\)/);
  assert.match(emptyBranch, /chatEl\.innerHTML\s*=\s*presenceHtml/);
});

test("initial shell marks its default chat focus before any navigation event", () => {
  const shellOpen = unifiedShell.match(/<div class="unified-shell"[^>]*>/);
  assert.ok(shellOpen, "unified shell root must exist");
  assert.match(shellOpen[0], /data-main-focus="chat"/);
});
