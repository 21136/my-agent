import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const browserPath = process.env.ISOLATED_TEST_BROWSER || (process.platform === "win32" ? "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" : "");
const css = readFileSync(new URL("../src/shells/unified/dream-composer.css", import.meta.url), "utf8");

test("dream composer defines cool daylight glass, deep night blue, and visible keyboard focus", () => {
  assert.match(css, /html\[data-theme="light"\][\s\S]*?#unified-composer\s*\{[^}]*rgb\(250 253 255/);
  assert.match(css, /html\[data-theme="dark"\][\s\S]*?#unified-composer\s*\{[^}]*rgb\(17 34 58/);
  assert.match(css, /#unified-composer \.unified-input:focus-visible\s*\{[^}]*outline:\s*2px/);
  assert.match(css, /:disabled\s*\{[^}]*cursor:\s*not-allowed/);
  assert.match(css, /max-width:\s*680px/);
  assert.match(css, /max-height:\s*8rem/);
});

test("composer keeps usable input geometry and distinct focused surfaces across themes and widths", {
  skip: !browserPath || !existsSync(browserPath), timeout: 30000,
}, async t => {
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: browserPath, headless: true });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.setContent(`<!doctype html><html data-theme="light"><body style="margin:0"><div class="unified-shell" data-main-focus="chat"><div class="unified-main"><div id="unified-composer-dock"><footer id="unified-composer"><div id="unified-mode-toggle"><button class="unified-mode-seg is-active">动手</button></div><button id="unified-stop">停止</button><textarea id="unified-input" class="unified-input" rows="1" aria-label="输入消息"></textarea><button id="unified-send" aria-label="发送消息">↑</button></footer></div></div></div><style>${css}</style></body></html>`);
  for (const width of [1280, 640, 380]) {
    await page.setViewportSize({ width, height: 800 });
    const geometry = await page.locator("#unified-input").evaluate(el => {
      const rect = el.getBoundingClientRect();
      return { width: rect.width, height: rect.height, maxHeight: getComputedStyle(el).maxHeight };
    });
    assert.ok(geometry.width > 90, `${width}px textarea collapsed: ${JSON.stringify(geometry)}`);
    assert.ok(geometry.height >= 36 && geometry.height <= 130, `unexpected input height: ${JSON.stringify(geometry)}`);
    assert.notEqual(geometry.maxHeight, "none");
  }
  const composer = page.locator("#unified-composer");
  const light = await composer.evaluate(el => getComputedStyle(el).backgroundImage);
  assert.match(light, /linear-gradient/);
  await page.locator("#unified-input").focus();
  assert.equal(await page.evaluate(() => document.activeElement?.id), "unified-input");
  await page.locator("#unified-send").focus();
  assert.equal(await page.evaluate(() => document.activeElement?.id), "unified-send");
  await page.locator("html").evaluate(el => el.dataset.theme = "dark");
  const dark = await composer.evaluate(el => getComputedStyle(el).backgroundImage);
  assert.notEqual(dark, light);
  assert.match(dark, /linear-gradient/);
});
