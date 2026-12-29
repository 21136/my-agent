import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { renderShellDevPanel } from "../src/shells/unified/shell-dev-panel.ts";

class FakeButton {
  hidden = false;
  disabled = false;
  textContent = "";
  listeners = new Map<string, () => void>();
  addEventListener(type: string, listener: () => void) { this.listeners.set(type, listener); }
  click() { this.listeners.get("click")?.(); }
}


test("进化空间把自动改造作为首要入口并标明实验、预览、合入边界", () => {
  const html = renderShellDevPanel("", "");
  assert.match(html, /data-self-evolution-auto-launch/);
  assert.match(html, /启动自动改造/);
  assert.match(html, /shell-dev-auto-entry[\s\S]*data-self-evolution-auto-launch/);
  assert.doesNotMatch(html.match(/<button[^>]*data-self-evolution-auto-launch[^>]*>/)?.[0] || "", /\shidden(?:\s|>)/);
  assert.match(html, /data-self-evolution-auto-launch[\s\S]*data-shell-dev-sandbox-session/);
  assert.match(html, /实验会话[\s\S]*只查看运行效果，不代表合入[\s\S]*按检查与确认流程集成源码/);
  assert.match(html, /预览（仅运行效果，不等于源码合入）/);
});

test("没有桥接时保留可见的禁用入口并解释原因", async () => {
  const { bindSelfEvolutionAutoLaunch } = await import("../src/shells/unified/shell-dev-panel.ts");
  const button = new FakeButton();
  const feedback: Array<[string, string]> = [];
  await bindSelfEvolutionAutoLaunch(button as never, undefined, (message, tone) => feedback.push([message, tone]));
  assert.equal(button.hidden, false);
  assert.equal(button.disabled, true);
  assert.match(button.textContent, /不可用/);
  assert.equal(feedback.length, 0);
});

test("自动改造入口处理可用性、重复点击和复用反馈", async () => {
  const { bindSelfEvolutionAutoLaunch } = await import("../src/shells/unified/shell-dev-panel.ts");
  const button = new FakeButton();
  const feedback: Array<[string, string]> = [];
  let finish!: (result: { ok: true; reused: boolean }) => void;
  let calls = 0;
  const api = {
    launchSelfEvolutionAutoAvailable: async () => true,
    launchSelfEvolutionAuto: () => { calls++; return new Promise<{ ok: true; reused: boolean }>(resolve => { finish = resolve; }); },
  };
  await bindSelfEvolutionAutoLaunch(button as never, api, (message, tone) => feedback.push([message, tone]));
  assert.equal(button.hidden, false);
  assert.equal(button.disabled, false);
  button.click();
  button.click();
  assert.equal(calls, 1);
  assert.equal(button.disabled, true);
  finish({ ok: true, reused: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(button.disabled, false);
  assert.deepEqual(feedback.at(-1), ["已打开正在运行的自动改造窗口，请在该窗口继续。", "ok"]);
});

test("自动改造失败展示中文错误，preload 使用约定 IPC channel", async () => {
  const { bindSelfEvolutionAutoLaunch } = await import("../src/shells/unified/shell-dev-panel.ts");
  const button = new FakeButton();
  const feedback: Array<[string, string]> = [];
  const api = {
    launchSelfEvolutionAuto: async () => ({ ok: false as const, message: "稳定区已有未处理变更" }),
  };
  await bindSelfEvolutionAutoLaunch(button as never, api, (message, tone) => feedback.push([message, tone]));
  button.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(feedback.at(-1), ["稳定区已有未处理变更", "error"]);

  const preload = readFileSync(new URL("../electron/preload.ts", import.meta.url), "utf8");
  assert.match(preload, /self-evolution-auto:launch/);
  assert.match(preload, /self-evolution-auto:available/);
});


test("真实环境检查拒绝时保留入口并说明安全条件", async () => {
  const { bindSelfEvolutionAutoLaunch } = await import("../src/shells/unified/shell-dev-panel.ts");
  const button = new FakeButton();
  const api = { launchSelfEvolutionAutoAvailable: async () => false, launchSelfEvolutionAuto: async () => ({ ok: true as const, reused: false }) };
  const status = new FakeStatus();
  await bindSelfEvolutionAutoLaunch(button as never, api, () => assert.fail("不可用时不应触发反馈"), status as never);
  assert.equal(button.hidden, false);
  assert.equal(button.disabled, true);
  assert.match(status.textContent, /可信的 Windows 未打包稳定开发主窗口/);
  assert.match(button.textContent, /不可用/);
});

class FakeStatus {
  textContent = "";
  dataset: Record<string, string> = {};
  classes = new Set<string>();
  classList = { toggle: (name: string, force?: boolean) => {
    if (force ?? !this.classes.has(name)) this.classes.add(name);
    else this.classes.delete(name);
  } };
}

test("启动自动改造的行内 aria 状态显示 pending 和最终成功，且不被共享状态覆盖", async () => {
  const { bindSelfEvolutionAutoLaunch } = await import("../src/shells/unified/shell-dev-panel.ts");
  const html = renderShellDevPanel("", "");
  assert.match(html, /data-self-evolution-auto-launch[^>]*>[\s\S]*?<\/button>\s*<p[^>]*role="status"[^>]*aria-live="polite"[^>]*data-self-evolution-auto-feedback/);

  const button = new FakeButton();
  button.textContent = "启动自动改造";
  const status = new FakeStatus();
  let finish!: (result: { ok: true; reused: boolean }) => void;
  let sharedStatus = "";
  const api = { launchSelfEvolutionAuto: () => new Promise<{ ok: true; reused: boolean }>(resolve => { finish = resolve; }) };
  await bindSelfEvolutionAutoLaunch(button as never, api, (message) => { sharedStatus = message; }, status as never);

  button.click();
  assert.equal(button.disabled, true);
  assert.equal(status.textContent, "正在启动自动改造…");
  assert.equal(status.dataset.tone, "busy");

  sharedStatus = "普通实验会话仍在运行";
  assert.equal(sharedStatus, "普通实验会话仍在运行");
  assert.equal(status.textContent, "正在启动自动改造…");
  finish({ ok: true, reused: false });
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(status.textContent, "自动改造窗口已就绪，请在该窗口输入任务。");
  assert.equal(status.dataset.tone, "ok");
  assert.equal(button.disabled, false);
  sharedStatus = "普通实验会话仍在运行";
  assert.equal(sharedStatus, "普通实验会话仍在运行");
  assert.equal(status.textContent, "自动改造窗口已就绪，请在该窗口输入任务。");
});

test("启动自动改造失败写入专属行内 aria 状态", async () => {
  const { bindSelfEvolutionAutoLaunch } = await import("../src/shells/unified/shell-dev-panel.ts");
  const button = new FakeButton();
  button.textContent = "启动自动改造";
  const status = new FakeStatus();
  const api = { launchSelfEvolutionAuto: async () => ({ ok: false as const, message: "启动条件未满足" }) };
  await bindSelfEvolutionAutoLaunch(button as never, api, () => {}, status as never);

  button.click();
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(status.textContent, "启动条件未满足");
  assert.equal(status.dataset.tone, "error");
  assert.equal(button.disabled, false);
});


test("evolution user entrance CSS styles only its scoped CTA and lane legend", () => {
  const css = readFileSync(new URL("../src/shells/unified/dream-evolution.css", import.meta.url), "utf8");
  assert.match(css, /\.shell-dev-evolution-space \.shell-dev-auto-entry/);
  assert.match(css, /\.shell-dev-auto-launch:disabled/);
  assert.match(css, /data-tone=\"unavailable\"/);
  assert.match(css, /@media \(max-width:760px\)/);
  assert.match(css, /prefers-reduced-motion:reduce/);
  assert.match(css, /html\[data-theme=\"dark\"\] \.shell-dev-evolution-space \.shell-dev-auto-entry/);
});

test("启动授权状态读取失败时入口禁用并给出安全说明", async () => {
  const { bindSelfEvolutionAutoLaunch } = await import("../src/shells/unified/shell-dev-panel.ts");
  const button = new FakeButton();
  const status = new FakeStatus();
  const api = { launchSelfEvolutionAutoAvailable: async () => { throw new Error("ipc unavailable"); }, launchSelfEvolutionAuto: async () => ({ ok: true as const, reused: false }) };
  await bindSelfEvolutionAutoLaunch(button as never, api, () => {}, status as never);
  assert.equal(button.hidden, false);
  assert.equal(button.disabled, true);
  assert.match(status.textContent, /无法读取桌面启动授权状态/);
  assert.match(button.textContent, /无法核实启动条件/);
});
