import assert from "node:assert/strict";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { createRequire } from "node:module";
import { buildIsolatedShellStyles } from "./isolated-shell-styles.mjs";
import { renderMusicPanel } from "../src/shells/unified/music-panel.ts";

const here = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(here, "..");
const req = createRequire(path.join(desktop, "package.json"));
const playwrightPath = process.env.CODEX_PLAYWRIGHT_PATH
  || path.join(os.homedir(), ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");
let chromium;
try { ({ chromium } = req(playwrightPath)); } catch { try { ({ chromium } = req("playwright")); } catch {} }

function startServer(css) {
  const html = `<!doctype html><html data-theme="light"><head><meta charset="utf-8"><style>${css}\n#fixture{position:fixed;inset:0}</style></head><body class="unified-shell" data-perspective="project" data-main-focus="chat" data-rail="music"><div id="fixture"></div></body></html>`;
  const server = http.createServer((_req, res) => { res.writeHead(200, { "content-type": "text/html" }); res.end(html); });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve({ url: `http://127.0.0.1:${server.address().port}`, close: () => new Promise(done => server.close(done)) })));
}

test("music empty state is themed, yields to Bilibili, and does not cover feedback", { skip: chromium ? false : "playwright not installed" }, async () => {
  const { injectCss } = buildIsolatedShellStyles(desktop);
  const host = await startServer(injectCss);
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CODEX_EDGE_PATH || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 947, height: 714 } });
    await page.goto(host.url);
    await page.evaluate((musicMarkup) => {
      document.body.classList.add("is-tool-fullpage");
      document.querySelector("#fixture").innerHTML = `
        <div class="unified-main"><section class="unified-tool-region" style="height:calc(100vh - 40px);display:flex;flex-direction:column">
          <main class="unified-music">${musicMarkup}</main>
        </section></div>`;
    }, renderMusicPanel());

    const empty = page.locator("[data-music-empty-state]");
    assert.equal(await empty.count(), 1, "renderer should include one empty state");
    assert.equal(await empty.isVisible(), true, "empty state should appear before a search");
    const emptyTheme = await empty.evaluate((el) => ({
      display: getComputedStyle(el).display,
      textColor: getComputedStyle(el).color,
      icon: Boolean(el.querySelector("svg[aria-hidden='true']")),
      slotHidden: el.closest(".music-page").querySelector("[data-music-web-slot]").hidden,
    }));
    assert.notEqual(emptyTheme.display, "none");
    assert.notEqual(emptyTheme.textColor, "rgba(0, 0, 0, 0)");
    assert.equal(emptyTheme.icon, true, "empty state should include a decorative music line icon");
    assert.equal(emptyTheme.slotHidden, true);

    const feedback = page.locator(".music-feedback");
    await feedback.evaluate(el => { el.textContent = "搜索页暂时无法打开，请稍后重试。"; });
    const noOverlap = await page.evaluate(() => {
      const state = document.querySelector("[data-music-empty-state]").getBoundingClientRect();
      const feedbackRect = document.querySelector(".music-feedback").getBoundingClientRect();
      return state.top >= feedbackRect.bottom;
    });
    assert.equal(noOverlap, true, "empty-state guidance must remain below and not cover search failure feedback");

    await page.locator("html").evaluate(el => { el.dataset.theme = "dark"; });
    const darkTextColor = await empty.evaluate(el => getComputedStyle(el).color);
    assert.notEqual(darkTextColor, "rgba(0, 0, 0, 0)", "empty-state copy should remain themed in dark mode");

    await page.locator("[data-music-web-slot]").evaluate(el => { el.hidden = false; });
    assert.equal(await empty.isVisible(), false, "empty state must disappear when the native Bilibili view is active");
    const resultLayout = await page.locator("[data-music-web-slot]").evaluate(el => ({
      display: getComputedStyle(el).display,
      height: el.getBoundingClientRect().height,
      emptyDisplay: getComputedStyle(el.closest(".music-page").querySelector("[data-music-empty-state]")).display,
    }));
    assert.equal(resultLayout.display, "block");
    assert.ok(resultLayout.height > 300, `native-view slot should retain its layout height: ${resultLayout.height}`);
    assert.equal(resultLayout.emptyDisplay, "none", "hidden empty state must not reserve space in native-view bounds");
  } finally { await browser.close(); await host.close(); }
});
