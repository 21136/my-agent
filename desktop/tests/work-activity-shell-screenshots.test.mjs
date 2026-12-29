import assert from "node:assert/strict";
import { readFileSync, existsSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const require = createRequire(import.meta.url);
const esbuild = require("esbuild");
const playwrightPath = process.env.CODEX_PLAYWRIGHT_PATH || require.resolve("playwright");
const edgePath = process.env.ISOLATED_TEST_BROWSER || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const desktopRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const syntheticHistory = [
  { role: "user", text: "帮我把今天的工作安排整理成清单。" },
  { role: "assistant", text: [
    "可以，先处理有截止时间的材料，再推进需要沟通确认的事项。报销资料核对完后，把缺项集中列出，避免在不同文件之间来回查找。",
    "",
    "建议按这个顺序安排：",
    "",
    "- 上午：核对报销单、发票与审批记录，集中标记并补齐缺失凭证。",
    "- 午后：和设计同事确认首页反馈，分别记录已确认项和待决问题。",
    "- 收尾：更新验收记录，为需要他人确认的事项注明负责人和时间。",
  ].join("\n") },
  { role: "user", text: "好，我先处理报销材料。" },
];

test("real unified shell mount keeps work activity in left whitespace without changing chat geometry", {
  skip: !existsSync(playwrightPath) || !existsSync(edgePath), timeout: 60000,
}, async () => {
  const bundle = await esbuild.build({
    entryPoints: [path.join(desktopRoot, "src/shells/unified/index.ts")], bundle: true, write: false,
    platform: "browser", format: "iife", globalName: "UnifiedUnderTest",
    define: { "import.meta.url": '"https://isolated.invalid/entry.js"' },
    loader: { ".png": "dataurl", ".jpg": "dataurl", ".svg": "dataurl", ".woff2": "dataurl" },
    plugins: [{ name: "no-css", setup(build) { build.onLoad({ filter: /\.css$/ }, () => ({ contents: "", loader: "js" })); } }],
    logLevel: "silent",
  });
  const themeCss = readFileSync(path.join(desktopRoot, "src/styles/theme.css"), "utf8");
  const dir = path.join(desktopRoot, 'src/shells/unified');
  const imports = readFileSync(path.join(dir,'index.ts'),'utf8').matchAll(/^import ["'](\.\/[^"']+\.css)["']/gm);
  const shellCss = Array.from(imports, ([,file]) => readFileSync(path.join(dir,file),'utf8')).join('\n');
  const extra = ["star-scene.css","star-chat.css","lake-video.css","snippet-ui.css"].map(file=>readFileSync(path.join(dir,file),"utf8")).join("\n");
  const chromeCss = readFileSync(path.join(desktopRoot,'src/app-chrome.css'),'utf8');
  const css = `${themeCss}\n${chromeCss}\n${extra}\n${shellCss}`;
  const browser = await require(playwrightPath).chromium.launch({ headless: true, executablePath: edgePath, args: ["--disable-background-networking", "--no-first-run"] });
  const outputDir = path.join(os.tmpdir(), "my-agent-main-chat-visual-adjustment");
  mkdirSync(outputDir, { recursive: true });
  const output = path.join(outputDir, "daily-chat.png");
  const screens = [["wide", 1920, 1080], ["ordinary", 960, 720], ["narrow", 720, 480], ["tight", 640, 480]];
  try {
    for (const [label, width, height] of screens) {
      const context = await browser.newContext({ serviceWorkers: "block", viewport: { width, height } });
      const errors = [];
      const requests = [];
      await context.route("**/*", route => {
        const asset = /^https:\/\/isolated\.invalid\/assets\/([\w-]+\.(?:png|svg|jpg|woff2))$/.exec(route.request().url());
        if (asset && existsSync(path.join(dir,'assets',asset[1]))) return route.fulfill({path:path.join(dir,'assets',asset[1])});
        requests.push(route.request().url());
        return route.request().url() === "https://isolated.invalid/"
          ? route.fulfill({ status: 200, contentType: "text/html", body: "<!doctype html><html data-theme='light'><div id='app'><div id='shell-root'><div id='root' class='shell-host'></div></div></div></html>" })
          : route.abort();
      });
      const page = await context.newPage();
      page.on("pageerror", error => errors.push(error.message));
      await page.goto("https://isolated.invalid/");
      await page.addStyleTag({ content: `html,body{height:100%;margin:0}${css}body::after{content:"合成内容 · 隔离 shell 渲染";position:fixed;right:12px;bottom:10px;z-index:99999;padding:4px 8px;border-radius:4px;background:#18212be8;color:#fff;font:12px/1.4 sans-serif;pointer-events:none}` });
      await page.addScriptTag({ content: bundle.outputFiles[0].text });
      await page.evaluate(() => {
        document.documentElement.dataset.theme = "light";
        window.myAgentDesktop = { setBilibiliViewState: async () => {}, setShellDevViewState: async () => {} };
        const handlers = new Set();
        const client = new Proxy({ onEvent(handler) { handlers.add(handler); return () => handlers.delete(handler); }, connect: async () => {}, listSessionsMerged: async () => [] }, {
          get: (target, key) => key in target ? target[key] : (..._args) => String(key).startsWith("on") ? () => {} : undefined,
        });
        window.emitSynthetic = event => { for (const handler of handlers) handler(event); };
        window.disposeUnified = UnifiedUnderTest.mountUnifiedShell(document.querySelector("#root"), client);
      });
      assert.equal(await page.locator("#unified-sidebar").isVisible(), false);
      assert.equal(await page.locator("#sidebar-new-chat").isVisible(), false);
      page.setDefaultTimeout(3500);
      await page.evaluate(({ label, history }) => {
        window.emitSynthetic({ type: "session.banner", session_id: `isolated-${label}`, project_id: "fixture", project_plan_status: "draft", topics: [], turn_mode: "agent", turn_mode_label: "", phase: "S4" });
        window.emitSynthetic({ type: "session.history", session_id: `isolated-${label}`, items: history });
        const run = `fixture-run-${label}`;
        window.emitSynthetic({ type: "turn.start", run_id: run, intent: "execute", intent_label: "执行" });
        for (let i = 0; i < 7; i++) {
          window.emitSynthetic({ type: "tool.start", run_id: run, call_id: `fixture-call-${i}`, tool: "file_read", summary: `读取历史动作 ${i}` });
          if (i === 0 && document.querySelector('.unified-shell').dataset.workPhase !== 'read') throw new Error('accepted file_read did not activate work beacon');
          window.emitSynthetic({ type: "tool.end", run_id: run, call_id: `fixture-call-${i}`, tool: "file_read", ok: true, summary: `读取历史动作 ${i}`, path: i === 6 ? "desktop/src/shells/unified/index.ts" : undefined });
        }
        window.emitSynthetic({ type: "tool.start", run_id: run, call_id: "fixture-fail", tool: "file_write", summary: "保存文件" });
        window.emitSynthetic({ type: "tool.end", run_id: run, call_id: "fixture-fail", tool: "file_write", ok: false, summary: "权限拒绝：合成失败详情", logs_tail: "fixture permission denied" });


      }, { label, history: syntheticHistory });


      const assistant = page.locator("#unified-chat .unified-turn-assistant").first();
      const assistantStyles = await assistant.evaluate(el => { const s = getComputedStyle(el); return { borderWidth: s.borderWidth, borderStyle: s.borderStyle, boxShadow: s.boxShadow, backgroundColor: s.backgroundColor, paddingBlockStart: s.paddingBlockStart, paddingBlockEnd: s.paddingBlockEnd }; });
      assert.equal(assistantStyles.borderStyle, "none", "assistant wrapper is not a second decorative bubble");
      assert.equal(assistantStyles.boxShadow, "none", "assistant reply has no exaggerated outer shadow");
      assert.notEqual(await assistant.locator(".msg-text").first().evaluate(el => getComputedStyle(el).backgroundColor), "rgba(0, 0, 0, 0)", "single assistant surface preserves contrast over the existing wallpaper");
      assert.ok(parseFloat(assistantStyles.paddingBlockStart) <= 8 && parseFloat(assistantStyles.paddingBlockEnd) <= 8, "assistant vertical padding stays compact");
      assert.equal(await page.locator('.work-trace[open]').count(), 0, 'live work does not expand a duplicate timeline');
      const rail = page.locator(".work-beacon");
      const shouldShow = label === "wide";
      assert.equal(await rail.evaluate(el=>el.classList.contains("is-expanded")), shouldShow, "rail appears only when the measured left gutter can contain it");
      const baseline = await page.evaluate(() => {
        const rail = document.querySelector(".work-beacon");
        const wasHidden = rail.hidden;
        rail.hidden = true;
        const geometry = {
          chat: document.querySelector("#unified-chat").getBoundingClientRect().toJSON(),
          composer: document.querySelector("#unified-composer-dock").getBoundingClientRect().toJSON(),
        };
        rail.hidden = wasHidden;
        return geometry;
      });
      const occupied = await page.evaluate(() => ({
        chat: document.querySelector("#unified-chat").getBoundingClientRect().toJSON(),
        composer: document.querySelector("#unified-composer-dock").getBoundingClientRect().toJSON(),
      }));
      assert.deepEqual(occupied, baseline, "activity never changes chat viewport/composer geometry");
      assert.equal(await page.locator('[data-tool-call^="fixture-call-"]').count(), 0, "routine actions are not duplicated as process cards in chat");
      assert.equal(await page.locator('[data-tool-call="fixture-fail"]').count(), 0, "failures are not duplicated as process cards in chat");
      assert.doesNotMatch(await page.locator("#unified-chat").innerText(), /权限拒绝：合成失败详情/);
      assert.equal(await page.locator("#unified-chat [data-process-toggle]").count(), 0, "process cards are removed from the chat lane");
      const historyEntry = rail;
      assert.ok(await historyEntry.isVisible(), "activity history has a non-layout entry at every viewport size");
      const chatBeforeHistory = await page.evaluate(() => ({
        chat: document.querySelector("#unified-chat").getBoundingClientRect().toJSON(),
        composer: document.querySelector("#unified-composer-dock").getBoundingClientRect().toJSON(),
      }));
      if (!shouldShow) await historyEntry.click();
      await historyEntry.click();
      const history = page.locator("#work-activity-history");
      assert.ok(await history.isVisible(), "click opens the temporary complete-history view");
      assert.equal(await history.locator('[data-tool-call^="fixture-call-"]').count(), 7, "complete routine history remains available");
      assert.equal(await history.locator('[data-tool-call="fixture-fail"]').count(), 1, "failed action detail remains available");
      await history.locator(".unified-tool-logs-inline summary").click();
      assert.match(await history.innerText(), /fixture permission denied/);
      assert.match(await history.innerText(), /权限拒绝：合成失败详情/);
      const chatWithHistory = await page.evaluate(() => ({
        chat: document.querySelector("#unified-chat").getBoundingClientRect().toJSON(),
        composer: document.querySelector("#unified-composer-dock").getBoundingClientRect().toJSON(),
      }));
      assert.deepEqual(chatWithHistory, chatBeforeHistory, "temporary history does not compress chat or composer");
      await page.keyboard.press("Escape");
      assert.equal(await history.isVisible(), false, "Escape closes the temporary history");
      if (!shouldShow) await historyEntry.click();
      await historyEntry.click();
      await page.locator("#work-activity-history-close").click();
      assert.equal(await history.isVisible(), false, "close button dismisses the temporary history");
      if (shouldShow) {
        const card = await rail.boundingBox();
        const text = await page.locator("#unified-chat .unified-turn-assistant").first().boundingBox();
        assert.ok(card && text && card.x + card.width <= text.x, "rail stays entirely in measured left whitespace and clear of message text");
        await page.screenshot({ path: output });
        await page.setViewportSize({ width: 960, height: 720 });
        await page.waitForTimeout(50);
        assert.ok(await rail.evaluate(el=>el.classList.contains('is-compact')));
      }
      await page.evaluate(label=>window.emitSynthetic({ type:'turn.end',run_id:`fixture-run-${label}`,ok:true,finish_reason:'stop' }), label);
      assert.ok(await rail.evaluate(el=>el.classList.contains('is-summary')));
      if (shouldShow) {
        await rail.waitFor({state:'hidden', timeout:6000});
        assert.ok(await page.locator('#work-activity-compact-toggle').isVisible());
      }
      assert.equal(await page.locator('.work-trace[open]').count(), 0, 'historical timelines start folded');
      const renderedTurns = await page.locator("#unified-chat .unified-turn-user, #unified-chat .unified-turn-assistant").evaluateAll(nodes => nodes.map(node => ({ role: node.classList.contains("unified-turn-user") ? "user" : "assistant", text: node.querySelector(".unified-turn-body")?.innerText.trim() ?? "" })));
      assert.deepEqual(renderedTurns.map(({ role }) => role), ["user", "assistant", "user"], "screenshot contains exactly three alternating chat messages");
      assert.equal(renderedTurns[0].text, syntheticHistory[0].text);
      assert.match(renderedTurns[1].text, /可以，先处理有截止时间的材料/);
      assert.match(renderedTurns[1].text, /建议按这个顺序安排/);
      assert.match(renderedTurns[1].text, /上午：.*午后：.*收尾：/s, "assistant reply keeps all three distinct list items");
      assert.equal(renderedTurns[2].text, syntheticHistory[2].text);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, "no horizontal overflow");
      assert.deepEqual(errors, [], "no renderer exceptions");
      assert.ok(requests.every(url => url.startsWith("https://isolated.invalid/")), "isolated mount made no backend/model/network requests");
      await page.evaluate(() => window.disposeUnified());
      await context.close();
    }
    console.log(`Isolated real-shell screenshot (synthetic daily conversation; no backend/model): ${output}`);
  } finally {
    await browser.close();
  }
});

