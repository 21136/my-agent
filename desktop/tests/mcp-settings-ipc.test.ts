import assert from "node:assert/strict";
import { test } from "node:test";
import { buildMcpDiscoveryConfirmation, createMcpSettingsIpcService, runMcpSettingsProbe } from "../electron/mcp-settings-ipc.ts";

const revision = "a".repeat(64);
const configured = { status: "configured", services: [{ name: "local_tools", transport: "stdio" }], revision };
function harness(overrides = {}) {
  const runtime = { root: "C:/agent", python: "C:/agent/.venv/Scripts/python.exe", env: { MY_AGENT_MCP_CONFIG_FILE: "private" }, child: {}, window: {} };
  const calls = [];
  let current = true;
  let trusted = true;
  let consent = true;
  let release;
  const deps = {
    isTrusted: () => trusted,
    captureRuntime: () => runtime,
    isCurrent: () => current,
    runProbe: async (_runtime, args) => { calls.push(args); return args[0] === "status" ? configured : { status: "connected", tool_count: 2 }; },
    requestDiscoveryConsent: async (_event, service) => { calls.push(["consent", service]); return consent; },
    ...overrides,
  };
  const service = createMcpSettingsIpcService(deps);
  return { service, calls, runtime, setCurrent: (value) => current = value, setTrusted: (value) => trusted = value, setConsent: (value) => consent = value };
}

test("status returns only the public alias and transport and never the private revision", async () => {
  const h = harness();
  assert.deepEqual(await h.service.getStatus({}), { status: "configured", services: [{ name: "local_tools", transport: "stdio" }] });
  assert.deepEqual(h.calls, [["status"]]);
});

test("untrusted sender is denied before any subprocess", async () => {
  const h = harness(); h.setTrusted(false);
  assert.deepEqual(await h.service.getStatus({}), { status: "unsupported", services: [] });
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "unsupported" });
  assert.deepEqual(h.calls, []);
});

test("discovery requires native consent and uses exact alias plus captured revision", async () => {
  const h = harness();
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "connected", tool_count: 2 });
  assert.deepEqual(h.calls, [["status"], ["consent", { name: "local_tools", transport: "stdio" }], ["test", "--name=local_tools", "--revision", revision]]);
});

test("cancelled consent never starts discovery", async () => {
  const h = harness(); h.setConsent(false);
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "cancelled" });
  assert.equal(h.calls.length, 2);
});

test("runtime change after status read prevents consent and discovery", async () => {
  const h = harness({ isCurrent: () => false });
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "changed" });
  assert.deepEqual(h.calls, [["status"]]);
});

test("runtime change after consent prevents discovery", async () => {
  let count = 0;
  const h = harness({ isCurrent: () => ++count === 1 });
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "changed" });
  assert.equal(h.calls.length, 2);
});

test("test requests serialize and a concurrent attempt reports busy", async () => {
  let complete;
  let statusCount = 0;
  const h = harness({ runProbe: async (_runtime, args) => {
    if (args[0] === "status" && ++statusCount === 1) return new Promise((resolve) => complete = () => resolve(configured));
    return args[0] === "status" ? configured : { status: "connected", tool_count: 1 };
  } });
  const first = h.service.testService({}, "local_tools");
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "busy" });
  h.setTrusted(false);
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "unsupported" });
  complete();
  assert.deepEqual(await first, { status: "connected", tool_count: 1 });
});

test("unknown aliases and invalid private status fail closed", async () => {
  const h = harness({ runProbe: async () => ({ status: "configured", services: [{ name: "x", transport: "stdio" }], revision, secret: "must-not-escape" }) });
  assert.deepEqual(await h.service.getStatus({}), { status: "invalid", services: [] });
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "failed" });
});




test("unavailable normal sidecar denies status without spawning", async () => {
  const h = harness({ captureRuntime: () => null });
  assert.deepEqual(await h.service.getStatus({}), { status: "unsupported", services: [] });
  assert.deepEqual(await h.service.testService({}, "local_tools"), { status: "unsupported" });
  assert.deepEqual(h.calls, []);
});

test("probe runner pins executable, script, root, and captured environment without a shell", async () => {
  const { EventEmitter } = await import("node:events");
  const { PassThrough } = await import("node:stream");
  const stdout = new PassThrough();
  const stderr = new PassThrough();
  const child = Object.assign(new EventEmitter(), { stdout, stderr, kill() { return true; } });
  let observed;
  const status = { status: "disabled", services: [] };
  const result = runMcpSettingsProbe({ python: "C:/agent/.venv/Scripts/python.exe", root: "C:/agent", env: { SECRET: "private" }, args: ["status"] }, ((command, args, options) => {
    observed = { command, args, options };
    queueMicrotask(() => { stdout.end(JSON.stringify(status) + "\n"); child.emit("close", 0); });
    return child;
  }));
  assert.deepEqual(await result, status);
  assert.equal(observed.command, "C:/agent/.venv/Scripts/python.exe");
  assert.deepEqual(observed.args, ["-B", "C:\\agent\\agent-core\\mcp_settings_probe.py", "--root", "C:/agent", "status"]);
  assert.equal(observed.options.cwd, "C:/agent");
  assert.equal(observed.options.env.SECRET, "private");
  assert.equal(observed.options.shell, false);
  assert.equal(observed.options.windowsHide, true);
});



test("native discovery confirmation is Chinese and cancellation is the default", () => {
  assert.deepEqual(buildMcpDiscoveryConfirmation({ name: "local_tools", transport: "stdio" }), {
    title: "确认测试 MCP 连接",
    message: "是否允许测试 MCP 服务“local_tools”（本地服务）？",
    detail: "此操作仅会启动已配置的 MCP 服务并发现工具列表，不会调用任何业务工具。请仅在信任此服务时继续。",
    buttons: ["允许测试", "取消"], defaultId: 1, cancelId: 1, noLink: true,
  });
  assert.match(buildMcpDiscoveryConfirmation({ name: "remote", transport: "streamable-http" }).message, /远程服务/);
});

test("disabled MCP status needs no private revision", async () => {
  const h = harness({ runProbe: async () => ({ status: "disabled", services: [] }) });
  assert.deepEqual(await h.service.getStatus({}), { status: "disabled", services: [] });
});

test("service aliases beginning with a dash remain one fixed argparse option", async () => {
  const dashStatus = { status: "configured", services: [{ name: "-local", transport: "stdio" }], revision };
  const calls = [];
  const h = harness({
    runProbe: async (_runtime, args) => { calls.push(args); return args[0] === "status" ? dashStatus : { status: "failed" }; },
    requestDiscoveryConsent: async (_event, service) => { calls.push(["consent", service]); return true; },
  });
  assert.deepEqual(await h.service.testService({}, "-local"), { status: "failed" });
  assert.deepEqual(calls, [["status"], ["consent", { name: "-local", transport: "stdio" }], ["test", "--name=-local", "--revision", revision]]);
});
