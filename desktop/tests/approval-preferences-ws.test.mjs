import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const ts = require("typescript");
function loadClient(Socket, desktopApi = {}) {
  const url = new URL("../src/api/ws.ts", import.meta.url);
  const exports = {};
  const js = ts.transpileModule(readFileSync(url, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  new Function("exports", "require", "window", "WebSocket", js)(
    exports, (name) => {
      if (name === "./evolution-bridge") return { normalizeEvolutionHostRequest: (request) => request };
      if (name === "../shells/unified/schedule-launch") return { SCHEDULE_PARALLEL_BATCH_MAX: 6 };
      assert.fail(`Unexpected ws.ts test dependency: ${name}`);
    },
    { myAgentDesktop: desktopApi, setTimeout: () => 1, clearTimeout: () => {} }, Socket,
  );
  return exports.AgentWsClient;
}
class Socket {
  static OPEN = 1; static CONNECTING = 0;
  readyState = 0; listeners = new Map(); sent = [];
  constructor() { queueMicrotask(() => { this.readyState = Socket.OPEN; this.emit("open"); }); }
  addEventListener(type, handler) { this.listeners.set(type, [...(this.listeners.get(type) ?? []), handler]); }
  emit(type, event) { for (const handler of this.listeners.get(type) ?? []) handler(event); }
  send(payload) { this.sent.push(JSON.parse(payload)); }
  close() { this.readyState = 3; this.emit("close", {}); }
}
const AVAILABLE_MODES = ["manual", "auto", "full", "unrestricted"];

test("approval preferences are routed through trusted desktop IPC, never ordinary WebSocket", async () => {
  const calls = [];
  const payload = (type, mode) => ({ type, status: "ok", approval_mode: mode, saved_approval_mode: mode, available_modes: AVAILABLE_MODES });
  const Client = loadClient(Socket, {
    getApprovalPreferences: async () => { calls.push(["get"]); return payload("approval_preferences.state", "manual"); },
    setApprovalMode: async (mode) => { calls.push(["set", mode]); return payload("approval_preferences.done", mode); },
  });
  const client = new Client("127.0.0.1", 8765), received = [];
  await client.connect(); client.onEvent((event) => received.push(event));
  client.getApprovalPreferences(); client.setApprovalMode("auto");
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, [["get"], ["set", "auto"]]);
  assert.equal(client.ws.sent.some((event) => event.type.startsWith("approval_preferences.")), false);
  assert.deepEqual(received.map((event) => event.type), ["approval_preferences.state", "approval_preferences.done"]);
  client.setApprovalMode("unrestricted");
  assert.deepEqual(calls.at(-1), ["set", "unrestricted"]);
  client.destroy();
});

test("approval preference state and done events are forwarded only with valid conservative schema", async () => {
  const Client = loadClient(Socket), client = new Client("127.0.0.1", 8765);
  await client.connect(); const socket = client.ws, received = [];
  client.onEvent((event) => received.push(event));
  const base = { status: "ok", approval_mode: "full", saved_approval_mode: "auto", available_modes: AVAILABLE_MODES };
  socket.emit("message", { data: JSON.stringify({ type: "approval_preferences.state", ...base }) });
  socket.emit("message", { data: JSON.stringify({ type: "approval_preferences.done", ...base, message: "" }) });
  socket.emit("message", { data: JSON.stringify({ type: "approval_preferences.done", ...base, extra: true }) });
  socket.emit("message", { data: JSON.stringify({ type: "approval_preferences.state", ...base, approval_mode: "unrestricted" }) });
  socket.emit("message", { data: JSON.stringify({ type: "approval_preferences.done", status: "rejected", approval_mode: "manual", saved_approval_mode: "manual", available_modes: AVAILABLE_MODES, message: "保存失败" }) });
  assert.deepEqual(received.filter((event) => event.type.startsWith("approval_preferences.")), []);
  client.destroy();
});


test("user memory WS validation accepts impression and project kinds and rejects unknown kinds", async () => {
  const Client = loadClient(Socket), client = new Client("127.0.0.1", 8765), received = [];
  await client.connect(); client.onEvent(event => received.push(event));
  const base = { type: "user-memory.state", revision: 3, autoLearn: false, autoReview: false };
  const item = (kind, id) => ({ id, kind, text: "示例记忆内容", status: "pending", date: "2026-12-27", source: "来自 Codex · 印象推断" });
  client.ws.emit("message", { data: JSON.stringify({ ...base, items: [item("impression", "impression-1"), item("project", "project-1")] }) });
  client.ws.emit("message", { data: JSON.stringify({ ...base, items: [item("unexpected", "bad")] }) });
  assert.equal(received.filter(event => event.type === "user-memory.state").length, 1);
  assert.deepEqual(received.find(event => event.type === "user-memory.state").items.map(row => row.kind), ["impression", "project"]);
  client.destroy();
});

test("WebSocket lifecycle reports initial connection readiness and disconnect to mounted listeners", async () => {
  const Client = loadClient(Socket), client = new Client("127.0.0.1", 8765), received = [];
  client.onEvent(event => received.push(event.type));
  await client.connect();
  assert.deepEqual(received, ["client.connection.opened"]);
  client.ws.close();
  assert.deepEqual(received, ["client.connection.opened", "client.connection.closed"]);
  client.destroy();
});


test("web search preference get/set use the established websocket protocol and validate provider events", async () => {
  const Client = loadClient(Socket), client = new Client("127.0.0.1", 8765), received = [];
  await client.connect(); client.onEvent(event => received.push(event));
  client.getWebSearchPreferences(); client.setWebSearchProvider("0x567");
  assert.deepEqual(client.ws.sent.slice(-2), [
    {type:"web_search_preferences.get"},
    {type:"web_search_preferences.set", provider:"0x567"},
  ]);
  assert.throws(() => client.setWebSearchProvider("invalid"), /invalid web search provider/);
  const payload = {status:"ok",state_known:true,provider:"0x567",available_providers:["deepseek","0x567","brave"]};
  client.ws.emit("message", {data:JSON.stringify({type:"web_search_preferences.state",...payload})});
  client.ws.emit("message", {data:JSON.stringify({type:"web_search_preferences.done",...payload})});
  client.ws.emit("message", {data:JSON.stringify({type:"web_search_preferences.done",...payload,extra:true})});
  assert.deepEqual(received.filter(event => event.type.startsWith("web_search_preferences." )).map(event => event.type), ["web_search_preferences.state","web_search_preferences.done"]);
  client.destroy();
});

test('stop controls remain distinct from a run-bound stop and reject malformed activity', async () => {
  const Client = loadClient(Socket), client = new Client('127.0.0.1', 8765);
  await client.connect();
  const received=[];
  client.onEvent(e => received.push(e));
  for (const action of ['pause','experiment','resume','all','status']) {
    client.sendStopControl(action);
    assert.deepEqual(client.ws.sent.at(-1), { type: 'control.stop', action });
  }
  assert.throws(() => client.sendStopControl('emergency'));
  client.sendExecutionStop('run-1');
  assert.deepEqual(client.ws.sent.at(-1), {type:'execution.stop', run_id:'run-1'});
  const state={type:'control.stop.state',foreground:1,background:1,experiments:1,parallel:0,paused:false,stopping:true};
  for (const patch of [{background:0},{paused:'true'},{parallel:-1},{}]) {
    client.ws.emit('message',{data:JSON.stringify({...state,...patch})});
  }
  assert.deepEqual(received,[state]);
  client.destroy();
});
