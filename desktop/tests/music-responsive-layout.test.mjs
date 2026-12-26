import assert from "node:assert/strict";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { createRequire } from "node:module";
import { buildIsolatedShellStyles } from "./isolated-shell-styles.mjs";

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

test("music results use wide desktop space and stay inside narrow viewports", { skip: chromium ? false : "playwright not installed" }, async () => {
  const { injectCss } = buildIsolatedShellStyles(desktop);
  const host = await startServer(injectCss);
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CODEX_EDGE_PATH || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 947, height: 714 } });
    await page.goto(host.url);
    await page.evaluate(() => {
      document.body.classList.add("is-tool-fullpage");
      document.querySelector("#fixture").innerHTML = `
        <div class="unified-main"><section class="unified-tool-region" style="width:100%;height:calc(100vh - 40px);display:flex;flex-direction:column">
          <main class="unified-music"><div class="music-page">
            <header class="music-page-heading"><h1>听歌</h1></header>
            <form class="music-search-form"><label class="music-search-box"><input value="夜曲"></label><button class="music-search-submit">搜索 B 站</button></form>
            <p class="music-search-help">搜索结果就在这里播放</p><p class="music-feedback"></p>
            <div class="music-web-slot" aria-label="B 站搜索结果与播放器"></div>
          </div></main>
        </section></div>`;
    });
    const desktopMetrics = await page.locator(".music-page").evaluate(card => {
      const slot = card.querySelector(".music-web-slot");
      const search = card.querySelector(".music-search-form");
      return { cardWidth: card.getBoundingClientRect().width, slotWidth: slot.getBoundingClientRect().width, slotHeight: slot.getBoundingClientRect().height, searchWidth: search.getBoundingClientRect().width, slotBackground: getComputedStyle(slot).backgroundColor };
    });
    assert.ok(desktopMetrics.cardWidth > 900, `card should use the available 947px host width: ${desktopMetrics.cardWidth}`);
    assert.ok(desktopMetrics.slotWidth > 900, `947px host should provide a near-full-width Bilibili area: ${desktopMetrics.slotWidth}`);
    assert.ok(desktopMetrics.slotHeight > 300, `Bilibili area should be at least 300px tall in the 714px host: ${desktopMetrics.slotHeight}`);
    assert.ok(desktopMetrics.searchWidth <= 900, `wide desktop search should stay visually focused instead of spanning the full result width: ${desktopMetrics.searchWidth}`);
    assert.notEqual(desktopMetrics.slotBackground, "rgba(0, 0, 0, 0)", "player container should read as a distinct, subtle surface");

    await page.setViewportSize({ width: 360, height: 740 });
    const mobileMetrics = await page.evaluate(() => ({
      viewportWidth: document.documentElement.clientWidth,
      documentWidth: document.documentElement.scrollWidth,
      cardWidth: document.querySelector(".music-page").getBoundingClientRect().width,
      cardRight: document.querySelector(".music-page").getBoundingClientRect().right,
      searchRight: document.querySelector(".music-search-form").getBoundingClientRect().right,
    }));
    assert.ok(mobileMetrics.documentWidth <= mobileMetrics.viewportWidth, `narrow music page must not cause horizontal overflow: ${JSON.stringify(mobileMetrics)}`);
    assert.ok(mobileMetrics.cardRight <= mobileMetrics.viewportWidth, `music card must remain inside the viewport: ${JSON.stringify(mobileMetrics)}`);
    assert.ok(mobileMetrics.searchRight <= mobileMetrics.viewportWidth, `search form must remain inside the viewport: ${JSON.stringify(mobileMetrics)}`);
  } finally { await browser.close(); await host.close(); }
});






