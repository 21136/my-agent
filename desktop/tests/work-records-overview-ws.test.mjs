import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
const ts = createRequire(import.meta.url)("typescript");
const SESSION = "20261030-abcdef12";
function harness() {
  let n = 0;
  const crypto = { randomUUID: () => `22222222-2222-4222-8222-${String(++n).padStart(12, "0")}` };
  const window = { setTimeout: () => 1, clearTimeout() {}, myAgentDesktop: {} };
  class Socket {
    static OPEN = 1; static instances = []; readyState = 0; sent = []; handlers = new Map();
    constructor() { Socket.instances.push(this); queueMicrotask(() => { this.readyState = 1; this.emit("open", {}); }); }
    addEventListener(type, fn) { this.handlers.set(type, [...(this.handlers.get(type) ?? []), fn]); }
    emit(type, event) { for (const fn of this.handlers.get(type) ?? []) fn(event); }
    send(value) { this.sent.push(JSON.parse(value)); }
    message(value) { this.emit("message", { data: JSON.stringify(value) }); }
    close() { this.readyState = 3; this.emit("close", {}); }
  }
  const cache = new Map();
  function load(url) {
    if (cache.has(url.href)) return cache.get(url.href);
    const exports = {}; cache.set(url.href, exports);
    const js = ts.transpileModule(readFileSync(url, "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
    new Function("exports", "require", "window", "WebSocket", "crypto", js)(exports,
      id => load(new URL(id.endsWith(".ts") ? id : `${id}.ts`, url)), window, Socket, crypto);
    return exports;
  }
  const Client = load(new URL("../src/api/ws.ts", import.meta.url)).AgentWsClient;
  return { client: new Client("127.0.0.1", 1234), Socket };
}
const response = (session_id, request_id, overrides = {}) => ({
  type: "work-records.overview.result", session_id, request_id, state: "no_records", groups: [],
  unread_important_results: [], unread_status: "known", visibility_limitations: [],
  visibility_counts: {
    visible_groups: 0, visible_items: 0, collapsed_groups: 0, collapsed_items: 0,
    attention_visible_items: 0, attention_visible_groups: 0,
  },
  snapshot_id: null,
  page: { page_size: 6, offset: 0, total_groups: 0, total_visible_groups: 0, total_visible_items: 0,
    total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null },
  ...overrides,
});
const selectedResponse = (session_id, request_id, overrides = {}) => response(session_id, request_id, {
  state: "visible", aggregation_scope: "selected_project_sessions", selected_project_ids: ["project-alpha"],
  groups: [{ kind: "project", id: "project-alpha", visibility: "visible", status: "queued",
    status_counts: { queued: 1 }, item_count: 1, requirement_count: 1, omitted_item_count: 0,
    source_session_id: "source-alpha", source_revision: 1,
    items: [{ item_id: "item-1", title: "Synthetic item", status: "queued", priority: 2,
      status_counts: { queued: 1 }, omitted_requirement_count: 0,
      requirements: [{ requirement_id: "req-1", text: "Synthetic requirement", status: "queued", depends_on: [] }],
      current_results: [] }] }],
  visibility_counts: { visible_groups: 1, visible_items: 1, collapsed_groups: 0, collapsed_items: 0 },
  page: { page_size: 6, offset: 0, total_groups: 1, total_visible_groups: 1, total_visible_items: 1,
    total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null },
  ...overrides,
});
const scheduleGroups = () => [
  { kind: "project", id: "project-alpha", visibility: "visible", status: "queued",
    status_counts: { queued: 1 }, item_count: 1, requirement_count: 1, omitted_item_count: 0,
    source_session_id: "source-alpha", source_revision: 1,
    items: [{ item_id: "item-1", title: "Alpha item", status: "queued", priority: 2,
      status_counts: { queued: 1 }, omitted_requirement_count: 0,
      requirements: [{ requirement_id: "req-1", text: "Alpha task.", status: "queued", depends_on: [] }],
      current_results: [] }] },
  { kind: "project", id: "project-beta", visibility: "visible", status: "queued",
    status_counts: { queued: 1 }, item_count: 1, requirement_count: 1, omitted_item_count: 0,
    source_session_id: "source-beta", source_revision: 2,
    items: [{ item_id: "item-2", title: "Beta item", status: "queued", priority: 4,
      status_counts: { queued: 1 }, omitted_requirement_count: 0,
      requirements: [{ requirement_id: "req-2", text: "Beta task.", status: "queued", depends_on: [] }],
      current_results: [] }] },
];
const schedulePreview = () => ({ state: "visible", candidates: [
  { project_id: "project-alpha", item_id: "item-1", requirement_id: "req-1", priority: 2,
    task: "Alpha task.", suggested_read_targets: ["PROJECT.md"], suggested_write_targets: ["notes.md"] },
  { project_id: "project-beta", item_id: "item-2", requirement_id: "req-2", priority: 4,
    task: "Beta task.", suggested_read_targets: ["README.md"], suggested_write_targets: ["NOTES.md"] },
], blocked: [], limitations: ["只读预览；不会启动任务或修改事项状态"], omissions: [] });
const scheduledResponse = (session_id, request_id, overrides = {}) => response(session_id, request_id, {
  state: "visible", aggregation_scope: "selected_project_sessions",
  selected_project_ids: ["project-alpha", "project-beta"], groups: scheduleGroups(),
  schedule_preview: schedulePreview(),
  visibility_counts: { visible_groups: 2, visible_items: 2, collapsed_groups: 0, collapsed_items: 0 },
  page: { page_size: 6, offset: 0, total_groups: 2, total_visible_groups: 2, total_visible_items: 2,
    total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null },
  ...overrides,
});
// server.py demotes candidates to blocked rows (keeping their prefill fields) and
// reports the exact omission that caused it.
const omittedScheduleResponse = (session_id, request_id) => {
  const groups = scheduleGroups();
  groups[0] = { ...groups[0], requirement_count: 2, status_counts: { queued: 2 },
    items: [{ ...groups[0].items[0], status_counts: { queued: 2 }, omitted_requirement_count: 1 }] };
  const reason = "概况分页有省略，无法确认完整优先级与依赖";
  return scheduledResponse(session_id, request_id, { groups, schedule_preview: { state: "visible",
    candidates: [], blocked: schedulePreview().candidates.map(row => ({ ...row, reasons: [reason] })),
    limitations: ["只读预览；不会启动任务或修改事项状态", "部分项目事项或要求被概况分页省略，不能据此确认完整调度顺序"],
    omissions: ["project-alpha:item-1:omitted_requirements"] } });
};
async function ready() {
  const h = harness(); await h.client.connect(); const socket = h.Socket.instances[0];
  socket.message({ type: "session.banner", session_id: SESSION });
  return { ...h, socket };
}
// A correlated but invalid reply must settle the pending request with a local,
// fully canonical terminal event instead of leaving the UI waiting forever.
function assertLocalFailure(event, { requestId, sessionId = SESSION, projectIds } = {}) {
  assert.equal(event.type, "work-records.overview.result");
  assert.equal(event.state, "error");
  assert.equal(event.reason, "invalid_result");
  assert.equal(event.session_id, sessionId);
  assert.equal(event.request_id, requestId);
  assert.deepEqual(event.groups, []);
  assert.deepEqual(event.unread_important_results, []);
  assert.equal(event.unread_status, "unknown");
  assert.equal(event.snapshot_id, null);
  assert.deepEqual(event.visibility_limitations, ["client_rejected_invalid_result"]);
  assert.deepEqual(event.visibility_counts, { visible_groups: 0, visible_items: 0,
    collapsed_groups: 0, collapsed_items: 0, attention_visible_items: 0, attention_visible_groups: 0 });
  assert.equal(event.page.has_more, false);
  assert.equal(event.page.next_cursor, null);
  assert.equal(event.page.offset, 0);
  assert.equal(event.page.total_groups, 0);
  assert.equal("schedule_preview" in event, false);
  if (projectIds) {
    assert.equal(event.aggregation_scope, "selected_project_sessions");
    assert.deepEqual(event.selected_project_ids, projectIds);
  } else {
    assert.equal("aggregation_scope" in event, false);
    assert.equal("selected_project_ids" in event, false);
  }
}

test("work-record controls are session-bound and reject stale or mismatched replies", async () => {
  const { client, socket } = await ready(); const received = []; client.onEvent(event => received.push(event));
  const requestId = client.controlWorkRecord({ itemId: "item-1", requirementId: "req-1", action: "stop", expectedStatus: "queued", expectedRevision: 1 });
  const sent = socket.sent.at(-1);
  assert.equal(sent.type, "work-record.control");
  assert.equal(sent.session_id, SESSION);
  assert.equal(sent.request_id, requestId);
  assert.equal(sent.item_id, "item-1");
  assert.equal(sent.action, "stop");
  socket.message({ type: "work-record.control.done", request_id: "33333333-3333-4333-8333-333333333333",
    session_id: SESSION, item_id: "item-1", requirement_id: "req-1", action: "stop", status: "applied", message: "wrong id" });
  socket.message({ type: "work-record.control.done", request_id: requestId,
    session_id: "20261030-fedcba98", item_id: "item-1", requirement_id: "req-1", action: "stop", status: "applied", message: "wrong session" });
  assert.equal(received.filter(event => event.type === "work-record.control.done").length, 0);
  socket.message({ type: "work-record.control.done", request_id: requestId,
    session_id: SESSION, item_id: "item-1", requirement_id: "req-1", action: "stop", status: "applied", message: "stopped" });
  socket.message({ type: "work-record.control.done", request_id: requestId,
    session_id: SESSION, item_id: "item-1", requirement_id: "req-1", action: "stop", status: "applied", message: "duplicate" });
  assert.equal(received.filter(event => event.type === "work-record.control.done").length, 1);
  await client.openSession("20261030-fedcba98");
  socket.message({ type: "session.banner", session_id: "20261030-fedcba98" });
  const remoteRequestId = client.controlWorkRecord({ itemId: "remote-item", requirementId: "remote-req",
    projectId: "project-beta", expectedSourceRevision: 8, action: "stop", expectedStatus: "queued" });
  assert.equal(socket.sent.at(-1).project_id, "project-beta");
  socket.message({ type: "work-record.control.done", request_id: remoteRequestId, session_id: "20261030-fedcba98",
    item_id: "remote-item", project_id: "project-beta", requirement_id: "remote-req",
    action: "stop", status: "applied", message: "remote stopped" });
  assert.equal(received.at(-1).project_id, "project-beta");
  const revisionRequestId = client.controlWorkRecord({ itemId: "remote-item", requirementId: "remote-req",
    projectId: "project-beta", expectedSourceRevision: 8, action: "revise_requirement", expectedStatus: "stopped",
    newText: "revised exact requirement" });
  assert.equal(socket.sent.at(-1).action, "revise_requirement");
  assert.equal(socket.sent.at(-1).new_text, "revised exact requirement");
  socket.message({ type: "work-record.control.done", request_id: revisionRequestId, session_id: "20261030-fedcba98",
    item_id: "remote-item", project_id: "project-beta", requirement_id: "remote-req",
    action: "revise_requirement", status: "applied", message: "revised" });
  assert.equal(received.at(-1).action, "revise_requirement");
  const stale = client.controlWorkRecord({ itemId: "item-2", requirementId: "req-2", action: "continue", expectedStatus: "stopped", expectedRevision: 2 });
  const beforeControlCount = received.filter(event => event.type === "work-record.control.done").length;
  await client.openSession("20261030-12345678");
  socket.message({ type: "session.banner", session_id: "20261030-12345678" });
  socket.message({ type: "work-record.control.done", request_id: stale, session_id: "20261030-fedcba98",
    item_id: "item-2", requirement_id: "req-2", action: "continue", status: "applied", message: "late" });
  assert.equal(received.filter(event => event.type === "work-record.control.done").length, beforeControlCount);
  client.destroy();
});

test("explicit schedule launch is sent as a normal agent user message in the active session", async () => {
  const { client, socket } = await ready();
  const message = "synthetic explicit schedule launch request";
  const dispatch = client.sendMessage(message, undefined, { turnMode: "agent" });
  assert.deepEqual(socket.sent.at(-1), {
    type: "user.message", request_id: dispatch.requestId, session_id: SESSION,
    text: message, turn_mode: "agent",
  });
  assert.equal(dispatch.sessionId, SESSION);
  client.destroy();
});

test("schedule dispatch completion follows the server applied/rejected wire contract", async () => {
  const { client, socket } = await ready(); const received = []; client.onEvent(event => received.push(event));
  const requestId = client.dispatchScheduleWorkers({ projectIds: ["project-alpha"], workers: [
    { project_id: "project-alpha", item_id: "item-1", requirement_id: "req-1", priority: 1,
      task: "synthetic", read_targets: [], write_targets: [] },
  ] });
  const common = { type: "work-records.schedule.dispatch.done", session_id: SESSION, request_id: requestId,
    message: "synthetic completion" };
  socket.message({ ...common, status: "applied" });
  socket.message({ ...common, status: "applied", tool_ok: true, workers: null, unexpected: true });
  assert.equal(received.length, 0, "applied replies require successful dispatch evidence and reject unknown fields");
  socket.message({ ...common, status: "applied", tool_ok: true, workers: [{ status: "queued" }] });
  assert.equal(received.length, 1);

  const rejectedRequestId = client.dispatchScheduleWorkers({ projectIds: ["project-alpha"], workers: [
    { project_id: "project-alpha", item_id: "item-1", requirement_id: "req-1", priority: 1,
      task: "synthetic", read_targets: [], write_targets: [] },
  ] });
  socket.message({ ...common, request_id: rejectedRequestId, status: "rejected" });
  assert.equal(received.length, 2, "server validation/authorization failures carry the common rejection fields only");

  const hostFailureRequestId = client.dispatchScheduleWorkers({ projectIds: ["project-alpha"], workers: [
    { project_id: "project-alpha", item_id: "item-1", requirement_id: "req-1", priority: 1,
      task: "synthetic", read_targets: [], write_targets: [] },
  ] });
  socket.message({ ...common, request_id: hostFailureRequestId, status: "rejected", tool_ok: false });
  assert.equal(received.length, 2, "host-failure replies must include the workers field, even when it is null");
  socket.message({ ...common, request_id: hostFailureRequestId, status: "rejected", tool_ok: false,
    workers: [{ status: "rejected" }] });
  assert.equal(received.length, 3, "host failures with a worker result list settle the pending request");

  const emptyHostFailureRequestId = client.dispatchScheduleWorkers({ projectIds: ["project-alpha"], workers: [
    { project_id: "project-alpha", item_id: "item-1", requirement_id: "req-1", priority: 1,
      task: "synthetic", read_targets: [], write_targets: [] },
  ] });
  socket.message({ ...common, request_id: emptyHostFailureRequestId, status: "rejected", tool_ok: false, workers: null });
  assert.equal(received.length, 4, "host failures may return workers: null");
  client.destroy();
});

test("structured overview query uses current session, a fresh UUID, and server cursor fields", async () => {
  const { client, socket } = await ready();
  const request_id = client.queryWorkRecordsOverview({ pageSize: 6, cursor: "cursor-token" });
  assert.deepEqual(socket.sent.at(-1), { type: "work-records.overview.query", session_id: SESSION,
    request_id, page_size: 6, cursor: "cursor-token", detail_paging: true });
  assert.match(request_id, /^[0-9a-f-]{36}$/);
  client.destroy();
});

test("ordinary overview fails closed on a correlated result missing attention counts", async () => {
  const { client, socket } = await ready();
  const received = [];
  client.onEvent(event => received.push(event));
  const request_id = client.queryWorkRecordsOverview();
  const legacy = response(SESSION, request_id);
  delete legacy.visibility_counts.attention_visible_items;
  delete legacy.visibility_counts.attention_visible_groups;
  socket.message(legacy);
  assert.equal(received.length, 1, "the matched pending request is settled instead of staying pending forever");
  assertLocalFailure(received[0], { requestId: request_id });
  socket.message(response(SESSION, request_id));
  assert.equal(received.length, 1, "the settled request cannot later accept unvalidated success data");
  client.destroy();
});

test("selected-project backend shape accepts unknown attention and explicit bounded omissions", async () => {
  const { client, socket } = await ready();
  const received = [];
  client.onEvent(event => received.push(event));
  const request_id = client.queryWorkRecordsOverview({ projectIds: ["project-alpha"] });
  const item = { item_id: "item-1", title: "Synthetic item", status: "pending", priority: 3,
    status_counts: { pending: 2 }, omitted_requirement_count: 1,
    requirements: [{ requirement_id: "req-1", text: "Visible requirement", status: "pending", depends_on: [], history: [] }],
    current_results: [] };
  const group = { kind: "project", id: "project-alpha", visibility: "visible", status: "pending",
    status_counts: { pending: 2 }, item_count: 1, requirement_count: 2, omitted_item_count: 0,
    items: [item], source_session_id: "source-alpha", source_revision: 4 };
  const backend = response(SESSION, request_id, { state: "visible", aggregation_scope: "selected_project_sessions",
    selected_project_ids: ["project-alpha"], groups: [group], visibility_counts: {
      visible_groups: 1, visible_items: 1, collapsed_groups: 0, collapsed_items: 0,
    }, page: { page_size: 1, offset: 0, total_groups: 1, total_visible_groups: 1, total_visible_items: 1,
      total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null } });
  socket.message(backend);
  assert.equal(received.length, 1);
  assert.equal(received[0].visibility_counts.attention_visible_items, null);
  assert.equal(received[0].visibility_counts.attention_visible_groups, null);

  const badRequest = client.queryWorkRecordsOverview({ projectIds: ["project-alpha"] });
  socket.message({ ...backend, request_id: badRequest, groups: [{ ...group, requirement_count: 3 }] });
  assert.equal(received.length, 2, "inconsistent aggregate requirement totals fail closed");
  assertLocalFailure(received[1], { requestId: badRequest, projectIds: ["project-alpha"] });
  socket.message({ ...backend, request_id: badRequest });
  assert.equal(received.length, 2, "the invalid correlated reply consumed the request");
  client.destroy();
});

test("selected-project overview query carries only validated project IDs and no caller session IDs", async () => {
  const { client, socket } = await ready();
  const requestId = client.queryWorkRecordsOverview({ pageSize: 6, projectIds: ["project-alpha", "project-beta"] });
  const sent = socket.sent.at(-1);
  assert.equal(sent.type, "work-records.overview.query");
  assert.deepEqual(sent.project_ids, ["project-alpha", "project-beta"]);
  assert.equal("source_session_ids" in sent, false);
  assert.equal("cursor" in sent, false);
  assert.ok(requestId);
  assert.throws(() => client.queryWorkRecordsOverview({ projectIds: ["same", "same"] }));
  assert.throws(() => client.queryWorkRecordsOverview({ projectIds: Array.from({ length: 7 }, (_, index) => `p${index}`) }));
  client.destroy();
});

test("selected-project history pages reject rows outside the authorized source sessions", async () => {
  const { client, socket } = await ready(); const received = []; client.onEvent(event => received.push(event));
  const options = { projectIds: ["project-alpha", "project-beta"], mergedHistory: {} };
  const page = { page_size: 10, offset: 0, has_more: false, next_cursor: null, scope: "selected_projects_history", total: null };
  const sources = [
    { project_id: "project-alpha", session_id: "source-alpha", revision: 2 },
    { project_id: "project-beta", session_id: "source-beta", revision: 3 },
  ];
  const row = { project_id: "project-alpha", session_id: "source-alpha", item_id: "item", item_title: "Synthetic item", requirement_id: "req",
    requirement_text: "Synthetic requirement", run_id: "run", result_id: "result", status: "completed", summary: "synthetic", verification_status: "verified", recorded_at: 10 };
  const validFor = requestId => response(SESSION, requestId, { state: "visible", aggregation_scope: "selected_project_sessions",
    selected_project_ids: ["project-alpha", "project-beta"], history_scope: "selected_projects_history",
    history_sources: sources, history: [row], history_page: page });
  const invalidReplies = [
    { history: [{ ...row, project_id: "project-beta" }] },
    { history: [{ ...row, session_id: "unselected-session" }] },
    { history_page: { ...page, page_size: 0 } },
    { history: [{ ...row, item_title: undefined }] },
  ];
  for (const [index, invalid] of invalidReplies.entries()) {
    const badRequest = client.queryWorkRecordsOverview(options);
    socket.message({ ...validFor(badRequest), ...invalid });
    assert.equal(received.length, index + 1, "each invalid correlated page settles its own request");
    assertLocalFailure(received.at(-1), { requestId: badRequest, projectIds: options.projectIds });
  }
  assert.equal(received.length, invalidReplies.length);
  const request_id = client.queryWorkRecordsOverview(options);
  socket.message(validFor(request_id));
  assert.equal(received.length, invalidReplies.length + 1);
  assert.equal(received.at(-1).state, "visible", "a valid page is still accepted through a fresh request");
  client.destroy();
});

test("authorized single-requirement history request is scoped and validates revision-bearing pages", async () => {
  const { client, socket } = await ready(); const received = []; client.onEvent(event => received.push(event));
  const options = { projectIds: ["project-alpha"], history: {
    projectId: "project-alpha", itemId: "item-one", requirementId: "req-one", cursor: "synthetic-cursor",
  } };
  const request_id = client.queryWorkRecordsOverview(options);
  const sent = socket.sent.at(-1);
  assert.equal(sent.history_project_id, "project-alpha");
  assert.equal(sent.history_item_id, "item-one");
  assert.equal(sent.history_requirement_id, "req-one");
  assert.equal(sent.history_cursor, "synthetic-cursor");
  assert.equal("source_session_ids" in sent, false);
  const event = response(SESSION, request_id, { state: "visible", aggregation_scope: "selected_project_sessions",
    selected_project_ids: ["project-alpha"], history_project_id: "project-alpha", history_item_id: "item-one",
    history_requirement_id: "req-one", source: { project_id: "project-alpha", session_id: "authorized-source", revision: 4 },
    history: [{ run_id: "run-synthetic", result_id: "result-synthetic", status: "completed", summary: "synthetic", verification_status: "unknown", recorded_at: 10 }],
    history_page: { page_size: 10, offset: 0, has_more: false, next_cursor: null, scope: "this_requirement_only" } });
  socket.message({ ...event, history_page: { ...event.history_page, scope: "all_history" } });
  assert.equal(received.length, 1, "scope mismatch fails closed for the correlated request");
  assertLocalFailure(received[0], { requestId: request_id, projectIds: ["project-alpha"] });
  const acceptedRequest = client.queryWorkRecordsOverview(options);
  socket.message({ ...event, request_id: acceptedRequest });
  assert.equal(received.length, 2);
  assert.equal(received[1].state, "visible");
  client.destroy();
});

test("legacy compatibility can explicitly disable optional detail paging without changing query shape", async () => {
  const { client, socket } = await ready();
  const request_id = client.queryWorkRecordsOverview({ detailPaging: false });
  assert.deepEqual(socket.sent.at(-1), { type: "work-records.overview.query", session_id: SESSION,
    request_id, page_size: 6 });
  client.destroy();
});

test("overview replies require matching request and current session", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const request_id = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, "33333333-3333-4333-8333-333333333333"));
  socket.message(response("20261030-fedcba98", request_id));
  assert.equal(received.filter(event => event.type === "work-records.overview.result").length, 0);
  socket.message(response(SESSION, request_id));
  socket.message(response(SESSION, request_id));
  assert.equal(received.filter(event => event.type === "work-records.overview.result").length, 1);
  client.destroy();
});

test("invalid overview results with mismatched request or session identity never settle the pending request", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const request_id = client.queryWorkRecordsOverview();
  const invalid = response(SESSION, request_id);
  delete invalid.visibility_counts.attention_visible_items;
  delete invalid.visibility_counts.attention_visible_groups;
  socket.message({ ...invalid, session_id: "20261030-fedcba98" });
  socket.message({ ...invalid, request_id: "33333333-3333-4333-8333-333333333333" });
  assert.equal(received.length, 0, "unrelated invalid frames are ignored, not used to fail the live request");
  socket.message(response(SESSION, request_id));
  assert.equal(received.length, 1, "the genuine correlated reply is still accepted");
  assert.equal(received[0].state, "no_records");
  client.destroy();
});

test("correlated invalid overview results settle locally and unblock subsequent requests", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const first = client.queryWorkRecordsOverview({ projectIds: ["project-alpha"] });
  const valid = selectedResponse(SESSION, first);
  socket.message({ ...valid, groups: [{ ...valid.groups[0], requirement_count: 2 }] });
  assert.equal(received.length, 1, "the pending request settles immediately instead of waiting forever");
  assertLocalFailure(received[0], { requestId: first, projectIds: ["project-alpha"] });
  assert.deepEqual(received[0].groups, [], "forged projection rows are never forwarded");

  // The settled request must no longer hold the same-session overview slot.
  const retry = client.queryWorkRecordsOverview({ projectIds: ["project-alpha"] });
  assert.notEqual(retry, first);
  assert.equal(socket.sent.at(-1).request_id, retry);
  socket.message(selectedResponse(SESSION, retry));
  assert.equal(received.length, 2);
  assert.equal(received[1].state, "visible");
  assert.equal(received[1].groups[0].id, "project-alpha");

  socket.message(selectedResponse(SESSION, first));
  assert.equal(received.length, 2, "a late valid reply cannot resurrect the settled request");
  client.destroy();
});

test("backend-shaped overview failures are normalized, correlated, and consumed without success data", async () => {
  const { client, socket } = await ready(); const received = []; client.onEvent(event => received.push(event));
  const options = { projectIds: ["project-alpha"], mergedHistory: {} };
  const request_id = client.queryWorkRecordsOverview(options);
  // Matches server.py response() defaults for a failed selected-project history read.
  const failure = {
    type: "work-records.overview.result", session_id: SESSION, request_id,
    state: "error", reason: "multi_project_source_unavailable",
    aggregation_scope: "selected_project_sessions", selected_project_ids: ["project-alpha"],
    groups: [], unread_important_results: [], unread_status: "unknown", visibility_limitations: [],
    visibility_counts: { visible_groups: 0, visible_items: 0, collapsed_groups: 0, collapsed_items: 0 },
    snapshot_id: null, visibility_recheck_after_ms: 600000,
    page: { page_size: 6, offset: 0, total_groups: 0, total_visible_groups: 0, total_visible_items: 0,
      total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null },
  };
  socket.message({ ...failure, session_id: "20261030-fedcba98" });
  socket.message({ ...failure, request_id: "33333333-3333-4333-8333-333333333333" });
  assert.equal(received.length, 0, "wrong identity is ignored and does not settle the pending request");
  socket.message({ ...failure, groups: [{ kind: "project", id: "spoof", status: "completed" }] });
  assert.equal(received.length, 1, "a correlated but illegal terminal payload fails closed");
  assertLocalFailure(received[0], { requestId: request_id, projectIds: ["project-alpha"] });
  socket.message(failure);
  assert.equal(received.length, 1, "the settled request cannot be revived by a later terminal frame");

  const forgedRequest = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, forgedRequest, { state: "error", reason: "forged_failure", unexpected: "field" }));
  assert.equal(received.length, 2, "failure-shaped terminal payloads with unknown fields fail closed");
  assertLocalFailure(received[1], { requestId: forgedRequest });

  const acceptedRequest = client.queryWorkRecordsOverview(options);
  const acceptedFailure = { ...failure, request_id: acceptedRequest };
  socket.message(acceptedFailure);
  assert.equal(received.length, 3, "the sparse failure envelope emitted by server.py is accepted");
  assert.equal(received[2].state, "error");
  assert.equal(received[2].reason, "multi_project_source_unavailable");
  assert.equal(received[2].visibility_counts.attention_visible_items, 0);
  assert.equal(received[2].history_scope, undefined, "failure is not forged into a successful history page");
  socket.message(acceptedFailure);
  assert.equal(received.length, 3, "accepted requests are consumed once");
  client.destroy();
});

test("early server rejections accept response(result=None) short page defaults", async () => {
  const { client, socket } = await ready(); const received = []; client.onEvent(event => received.push(event));
  const request_id = client.queryWorkRecordsOverview();
  socket.message({ type: "work-records.overview.result", session_id: SESSION, request_id,
    state: "error", reason: "query_busy", groups: [], unread_important_results: [], unread_status: "unknown",
    visibility_limitations: [], visibility_counts: { visible_groups: 0, visible_items: 0,
      collapsed_groups: 0, collapsed_items: 0 }, snapshot_id: null,
    page: { page_size: 6, offset: 0, total_groups: 0, has_more: false, next_cursor: null } });
  assert.equal(received.length, 1, "server.py's early rejection envelope has a five-field page and four counts");
  assert.equal(received[0].reason, "query_busy");
  assert.equal(received[0].page.total_visible_groups, 0, "terminal results expose a complete canonical empty page to UI consumers");
  client.destroy();
});

test("overview cancellation and expiry accept only legal terminal envelopes", async () => {
  for (const state of ["cancelled", "expired"]) {
    const { client, socket } = await ready(); const received = []; client.onEvent(event => received.push(event));
    const terminalFor = requestId => ({ type: "work-records.overview.result", session_id: SESSION, request_id: requestId, state,
      reason: state === "expired" ? "source_snapshot_changed" : "cancelled",
      groups: [], unread_important_results: [], unread_status: "unknown", visibility_limitations: [],
      visibility_counts: { visible_groups: 0, visible_items: 0, collapsed_groups: 0, collapsed_items: 0,
        ...(state === "expired" ? { attention_visible_items: 0, attention_visible_groups: 0 } : {}) },
      snapshot_id: null,
      page: { page_size: 6, offset: 0, total_groups: 0, total_visible_groups: 0, total_visible_items: 0,
        total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null } });
    const invalidRequest = client.queryWorkRecordsOverview();
    socket.message({ ...terminalFor(invalidRequest), reason: "" });
    assert.equal(received.length, 1, "terminal reason must be a bounded nonempty server code; the request fails closed");
    assertLocalFailure(received[0], { requestId: invalidRequest });
    const request_id = client.queryWorkRecordsOverview();
    socket.message(terminalFor(request_id));
    assert.equal(received.length, 2);
    assert.equal(received[1].state, state);
    socket.message(terminalFor(request_id));
    assert.equal(received.length, 2, "accepted terminal results are consumed once");
    client.destroy();
  }
});

test("session switch retires pending overview replies", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const oldRequest = client.queryWorkRecordsOverview();
  await client.openSession("20261030-fedcba98");
  socket.message({ type: "session.banner", session_id: "20261030-fedcba98" });
  socket.message(response(SESSION, oldRequest));
  assert.equal(received.filter(event => event.type === "work-records.overview.result").length, 0);
  client.destroy();
});

test("overview detail-page response validates and remains scoped to its cursor request", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const cursor = "synthetic-items-cursor";
  const request_id = client.queryWorkRecordsOverview({ cursor });
  const group = { kind: "project", id: "p1", visibility: "visible", status: "pending", status_counts: { pending: 2 },
    item_count: 2, requirement_count: 2, items_page: { kind: "items", group_kind: "project", group_id: "p1", item_id: null,
      offset: 1, total: 2, has_more: false, next_cursor: null },
    items: [{ item_id: "i2", title: "second", status: "pending", status_counts: { pending: 1 },
      requirements: [{ requirement_id: "r2", text: "second requirement", status: "pending" }],
      current_results: [], requirements_page: { kind: "requirements", group_kind: "project", group_id: "p1", item_id: "i2",
        offset: 0, total: 1, has_more: false, next_cursor: null } }] };
  const page = { kind: "items", group_kind: "project", group_id: "p1", item_id: null,
    offset: 1, total: 2, has_more: false, next_cursor: null };
  const detailEvent = response(SESSION, request_id, { state: "visible", snapshot_id: "snapshot-1", groups: [group], detail_page: page,
    visibility_counts: {
      visible_groups: 1, visible_items: 2, collapsed_groups: 0, collapsed_items: 0,
      attention_visible_items: 2, attention_visible_groups: 1,
    },
    page: { page_size: 6, offset: 0, total_groups: 1, total_visible_groups: 1, total_visible_items: 2,
      total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null } });
  socket.message(detailEvent);
  socket.message(detailEvent);
  assert.equal(received.filter(event => event.type === "work-records.overview.result").length, 1,
    "one cursor reply is consumed once; a duplicate frame is ignored");
  const valid = received.find(event => event.type === "work-records.overview.result");
  assert.equal(valid.detail_page.kind, "items");
  client.destroy();
});

test("session switch retires a pending detail cursor reply", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const oldRequest = client.queryWorkRecordsOverview({ cursor: "synthetic-detail-cursor" });
  await client.openSession("20261030-fedcba98");
  socket.message({ type: "session.banner", session_id: "20261030-fedcba98" });
  const page = { kind: "items", group_kind: "project", group_id: "p1", item_id: null,
    offset: 5, total: 6, has_more: false, next_cursor: null };
  const group = { kind: "project", id: "p1", visibility: "visible", status: "pending", status_counts: { pending: 6 },
    item_count: 6, requirement_count: 6, items_page: page,
    items: [{ item_id: "late-item", title: "late", status: "pending", status_counts: { pending: 1 },
      requirements: [{ requirement_id: "late-req", text: "late", status: "pending" }], current_results: [],
      requirements_page: { kind: "requirements", group_kind: "project", group_id: "p1", item_id: "late-item",
        offset: 0, total: 1, has_more: false, next_cursor: null } }] };
  socket.message(response(SESSION, oldRequest, { state: "visible", snapshot_id: "old-snapshot", groups: [group], detail_page: page,
    visibility_counts: {
      visible_groups: 1, visible_items: 6, collapsed_groups: 0, collapsed_items: 0,
      attention_visible_items: 6, attention_visible_groups: 1,
    },
    page: { page_size: 6, offset: 0, total_groups: 1, total_visible_groups: 1, total_visible_items: 6,
      total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null } }));
  assert.equal(received.filter(event => event.type === "work-records.overview.result").length, 0);
  client.destroy();
});


test("unread total/truncated metadata is strict while legacy omission stays compatible", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const samples = Array.from({ length: 100 }, (_, index) => ({ group: ["project", "p1"],
    item_id: `i-${index}`, requirement_id: `r-${index}`, result_id: `result-${index}` }));
  const request_id = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, request_id, { unread_important_results: samples,
    unread_important_results_total: 101, unread_important_results_truncated: true }));
  assert.equal(received.length, 1);

  const badRequest = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, badRequest, { unread_important_results: samples,
    unread_important_results_total: 101, unread_important_results_truncated: false }));
  assert.equal(received.length, 2, "a non-truncated sample must equal the stated total; the request fails closed");
  assertLocalFailure(received[1], { requestId: badRequest });

  const partialRequest = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, partialRequest, { unread_important_results_total: 100 }));
  assert.equal(received.length, 3, "partial metadata is rejected rather than guessed");
  assertLocalFailure(received[2], { requestId: partialRequest });

  const lowerBoundRequest = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, lowerBoundRequest, { unread_important_results: samples,
    unread_important_results_truncated: true }));
  assert.equal(received.length, 4, "a validated truncated sample without total is allowed as a lower bound");

  const legacyRequest = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, legacyRequest));
  assert.equal(received.length, 5, "old responses without either metadata field remain accepted");
  client.destroy();
});


test("source snapshot overview validates provenance and rejects unsafe or corrupt claims", async () => {
  const {client,socket}=await ready(); const received=[]; client.onEvent(e=>received.push(e));
  const source={kind:"linked_source_snapshot",id:"linked-source-"+"a".repeat(64),visibility:"visible",status:"unknown",status_counts:{unknown:1},item_count:1,requirement_count:1,attention_status:"unknown",attention_reason:"worker_result_unverified",visibility_timer_status:"unknown",
    source_snapshot:{scope:"authorized_source_session_only",mapping_claim:"not_asserted",project_id:"p1",source_session_id:"source-1",source_revision:1,captured_at:"2026-10-30T01:00:00Z",copy_id:"a".repeat(64),intent_state:"reference_queued",card_id:null,viewed_at:null,superseded_snapshot_count:0,superseded_unviewed_count:0},
    items:[{item_id:"i1",title:"source",status:"unknown",status_at_capture:"completed",status_counts:{unknown:1},requirements:[{requirement_id:"r1",text:"req",status:"unknown",status_at_capture:"unknown",worker_facts:[]}],current_results:[]}]};
  source.items[0].requirements[0].worker_facts = [{binding_id:"binding",worker_id:"worker",worker_run_id:"run",host_start:{reservation_id:"reservation",parent_run_id:"parent",turn_epoch:2},host_lifecycle:{sequence:2,status:"model_turn_finished",finish_reason:"completed"},operation_result:"unknown",verification:"not_verified"}];
  const eventFor = requestId => response(SESSION,requestId,{state:"visible",snapshot_id:"snapshot",groups:[source],visibility_counts:{visible_groups:1,visible_items:1,collapsed_groups:0,collapsed_items:0,attention_visible_items:1,attention_visible_groups:1},page:{page_size:6,offset:0,total_groups:1,total_visible_groups:1,total_visible_items:1,total_collapsed_groups:0,total_collapsed_items:0,has_more:false,next_cursor:null}});
  const badGroups = [{...source,attention_reason:["worker_result_unverified"]}, {...source,attention_status:["unknown"]}, {...source,visibility_timer_status:"bad"}, {...source,source_snapshot:{...source.source_snapshot,intent_state:["reference_queued"]}}, {...source,items:[{...source.items[0],requirements:[{...source.items[0].requirements[0],worker_facts:[{...source.items[0].requirements[0].worker_facts[0],host_lifecycle:{sequence:2,status:["model_turn_finished"],finish_reason:"completed"}}]}]}]}, {...source,source_snapshot:{...source.source_snapshot,mapping_claim:"current"}}, {...source,source_snapshot:{...source.source_snapshot,source_session_id:""}},
    {...source,source_snapshot:{...source.source_snapshot,superseded_unviewed_count:3}}, {...source,items:[{...source.items[0],status:"completed"}]},
    {...source,items:[{...source.items[0],requirements:[{...source.items[0].requirements[0],worker_facts:[{...source.items[0].requirements[0].worker_facts[0],verification:"verified"}]}]}]},
    {...source,items:[{...source.items[0],current_results:[{requirement_id:"r1",result_id:"fake",status:"completed",read_status:"viewed"}]}]}];
  for (const [index, bad] of badGroups.entries()) {
    const badRequest = client.queryWorkRecordsOverview();
    socket.message({...eventFor(badRequest),groups:[bad]});
    assert.equal(received.length, index + 1, "each unsafe provenance claim fails closed for its correlated request");
    assertLocalFailure(received.at(-1), { requestId: badRequest });
  }
  const request_id = client.queryWorkRecordsOverview();
  socket.message(eventFor(request_id));
  assert.equal(received.length, badGroups.length + 1);
  assert.deepEqual(received.at(-1).groups[0].source_snapshot,source.source_snapshot); client.destroy();
});

test("source overview accepts backend visibility timer and attention states without accepting collapsed rows",async()=>{
  const base={kind:"linked_source_snapshot",id:"linked-source-"+"a".repeat(64),visibility:"visible",status:"unknown",status_counts:{unknown:1},item_count:1,requirement_count:1,attention_status:"unknown",attention_reason:"captured_requirement_unresolved",visibility_timer_status:"elapsed",source_snapshot:{scope:"authorized_source_session_only",mapping_claim:"not_asserted",project_id:"p1",source_session_id:"source-1",source_revision:1,captured_at:"2026-10-30T01:00:00Z",copy_id:"a".repeat(64),intent_state:"reference_queued",card_id:null,viewed_at:null,superseded_snapshot_count:0,superseded_unviewed_count:0},items:[{item_id:"i1",title:"source",status:"unknown",status_at_capture:"in_progress",status_counts:{unknown:1},requirements:[{requirement_id:"r1",text:"req",status:"unknown",status_at_capture:"in_progress",worker_facts:[]}],current_results:[]}]};
  for (const [reason,timer] of [["captured_requirement_unresolved","elapsed"],["superseded_snapshot_attention","waiting"],["view_evidence_unavailable","unavailable"],["view_not_confirmed","not_viewed"],["publication_pending","unknown"]]) {
    const {client,socket}=await ready(), received=[];client.onEvent(e=>received.push(e));
    const eventFor = requestId => response(SESSION,requestId,{state:"visible",snapshot_id:"snapshot",groups:[{...base,attention_reason:reason,visibility_timer_status:timer}],visibility_counts:{visible_groups:1,visible_items:1,collapsed_groups:0,collapsed_items:0,attention_visible_items:1,attention_visible_groups:1},page:{page_size:6,offset:0,total_groups:1,total_visible_groups:1,total_visible_items:1,total_collapsed_groups:0,total_collapsed_items:0,has_more:false,next_cursor:null}});
    const badGroups = [{...base,attention_reason:reason,visibility_timer_status:timer,attention_status:"none"},{...base,attention_reason:"elapsed_terminal_capture",visibility_timer_status:timer,attention_status:"unknown"},{...base,attention_reason:reason,visibility_timer_status:"bogus",attention_status:"unknown"},{...base,visibility:"collapsed",attention_status:"none",attention_reason:"elapsed_terminal_capture",visibility_timer_status:"elapsed"}];
    for (const [index, bad] of badGroups.entries()) {
      const badRequest = client.queryWorkRecordsOverview();
      socket.message({...eventFor(badRequest),groups:[bad]});
      assert.equal(received.length, index + 1);
      assertLocalFailure(received.at(-1), { requestId: badRequest });
    }
    const goodRequest = client.queryWorkRecordsOverview();
    socket.message(eventFor(goodRequest));
    assert.equal(received.length, badGroups.length + 1, `${reason}/${timer}`);
    assert.equal(received.at(-1).state, "visible");
    client.destroy();
  }
  const {client,socket}=await ready(), received=[];client.onEvent(e=>received.push(e));const request_id=client.queryWorkRecordsOverview();
  socket.message(response(SESSION,request_id,{state:"collapsed",snapshot_id:"snapshot",groups:[],visibility_counts:{visible_groups:0,visible_items:0,collapsed_groups:1,collapsed_items:1,attention_visible_items:0,attention_visible_groups:0},page:{page_size:6,offset:0,total_groups:0,total_visible_groups:0,total_visible_items:0,total_collapsed_groups:1,total_collapsed_items:1,has_more:false,next_cursor:null}}));
  assert.equal(received.length,1);assert.equal(received[0].state,"collapsed");client.destroy();
});

test("overview result rejects null attention totals on the wire", async () => {
  const { client, socket } = await ready();
  const received = [];
  client.onEvent(event => received.push(event));
  const request_id = client.queryWorkRecordsOverview();
  const invalid = response(SESSION, request_id);
  invalid.visibility_counts.attention_visible_items = null;
  invalid.visibility_counts.attention_visible_groups = null;
  socket.message(invalid);
  assert.equal(received.length, 1, "null wire counts are never accepted, and the request settles locally");
  assertLocalFailure(received[0], { requestId: request_id });
  client.destroy();
});


test("schedule preview is accepted only when bound to the authorized projection", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const options = { projectIds: ["project-alpha", "project-beta"] };
  const request_id = client.queryWorkRecordsOverview(options);
  socket.message(scheduledResponse(SESSION, request_id));
  assert.equal(received.length, 1);
  assert.equal(received[0].state, "visible");
  assert.equal(received[0].schedule_preview.candidates.length, 2);

  const omittedRequest = client.queryWorkRecordsOverview(options);
  socket.message(omittedScheduleResponse(SESSION, omittedRequest));
  assert.equal(received.length, 2, "the complete omission report the server emits is accepted");
  assert.deepEqual(received[1].schedule_preview.omissions, ["project-alpha:item-1:omitted_requirements"]);
  assert.equal(received[1].schedule_preview.candidates.length, 0);
  assert.equal(received[1].schedule_preview.blocked.length, 2);

  const unavailableRequest = client.queryWorkRecordsOverview(options);
  socket.message(scheduledResponse(SESSION, unavailableRequest, { schedule_preview: {
    state: "unavailable", candidates: [], blocked: [], limitations: ["authorized_projection_unavailable"] } }));
  assert.equal(received.length, 3);
  assert.equal(received[2].schedule_preview.state, "unavailable");

  // A complete large-record snapshot preview may describe candidates that the
  // truncated groups do not contain; the source scope still binds them.
  const hiddenRequest = client.queryWorkRecordsOverview(options);
  const hiddenEvent = scheduledResponse(SESSION, hiddenRequest);
  hiddenEvent.schedule_preview.candidates.push({ project_id: "project-alpha",
    item_id: "hidden-item", requirement_id: "hidden-req", priority: 3, task: "Hidden full-snapshot task.",
    suggested_read_targets: ["PROJECT.md"], suggested_write_targets: ["NOTES.md"] });
  socket.message(hiddenEvent);
  assert.equal(received.length, 4, "an explicit full-snapshot candidate outside the truncated groups is accepted");
  assert.equal(received[3].schedule_preview.candidates.length, 3);
  assert.equal(received[3].schedule_preview.candidates.at(-1).requirement_id, "hidden-req");
  client.destroy();
});

test("forged or inconsistent schedule previews fail closed instead of reaching the UI", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const options = { projectIds: ["project-alpha", "project-beta"] };
  const cases = [
    ["too many candidate rows", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview.candidates = Array.from({length: 7}, (_, i) => ({ ...event.schedule_preview.candidates[0], item_id: `hidden-${i}`, requirement_id: `r-${i}` }));
      return event; }],
    ["too many blocked rows", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview.blocked = Array.from({length: 49}, (_, i) => ({ project_id: "project-alpha", item_id: `hidden-${i}`, requirement_id: `r-${i}`, priority: 3, reasons: ["blocked"] }));
      return event; }],
    ["unknown preview field", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.forged = true; return event; }],
    ["missing limitations", requestId => {
      const event = scheduledResponse(SESSION, requestId); delete event.schedule_preview.limitations; return event; }],
    ["candidate outside selected groups", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.candidates[0].project_id = "project-other"; return event; }],
    ["candidate priority mismatch", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.candidates[0].priority = 5; return event; }],
    ["forged task text", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.candidates[0].task = "Forged task."; return event; }],
    ["hidden candidate with empty task", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview.candidates.push({ project_id: "project-alpha", item_id: "hidden-item",
        requirement_id: "hidden-req", priority: 3, task: "  ",
        suggested_read_targets: ["PROJECT.md"], suggested_write_targets: ["NOTES.md"] });
      return event; }],
    ["absolute target", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.candidates[0].suggested_read_targets = ["/etc/passwd"]; return event; }],
    ["traversing target", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.candidates[0].suggested_write_targets = ["../outside.md"]; return event; }],
    ["candidate unknown field", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.candidates[0].owner_id = "leak"; return event; }],
    ["duplicate candidate identity", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview.candidates.push({ ...event.schedule_preview.candidates[0] }); return event; }],
    ["blocked row outside selected scope", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview.blocked = [{ project_id: "project-other", item_id: "item-1", requirement_id: "req-1", priority: 2, reasons: ["forged"] }];
      return event; }],
    ["blocked row without reasons", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview.blocked = [{ project_id: "project-alpha", item_id: "item-1", requirement_id: "req-1", priority: 2, reasons: [] }];
      return event; }],
    ["candidate duplicated as blocked", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview.blocked = [{ project_id: "project-alpha", item_id: "item-1", requirement_id: "req-1", priority: 2, reasons: ["duplicate"] }];
      return event; }],
    ["unavailable preview with candidates", requestId => {
      const event = scheduledResponse(SESSION, requestId); event.schedule_preview = { ...event.schedule_preview, state: "unavailable" }; return event; }],
    ["omission outside selected scope", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview = { ...event.schedule_preview, candidates: [], omissions: ["project-other:omitted_items"] };
      return event; }],
    ["malformed omission token", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.schedule_preview = { ...event.schedule_preview, candidates: [], omissions: ["hidden rows"] };
      return event; }],
    ["candidates with omissions", requestId => {
      const event = omittedScheduleResponse(SESSION, requestId);
      event.schedule_preview.candidates = schedulePreview().candidates; return event; }],
    ["preview without selected scope", requestId => {
      const event = scheduledResponse(SESSION, requestId);
      event.aggregation_scope = undefined; event.selected_project_ids = undefined; return event; }],
  ];
  for (const [index, [name, build]] of cases.entries()) {
    const request_id = client.queryWorkRecordsOverview(options);
    socket.message(build(request_id));
    assert.equal(received.length, index + 1, `${name}: the pending request fails closed immediately`);
    assertLocalFailure(received.at(-1), { requestId: request_id, projectIds: options.projectIds });
  }
  client.destroy();
});

test("ordinary overview cannot smuggle a schedule preview", async () => {
  const { client, socket } = await ready(); const received = [];
  client.onEvent(event => received.push(event));
  const request_id = client.queryWorkRecordsOverview();
  socket.message(response(SESSION, request_id, { state: "visible", groups: [],
    schedule_preview: schedulePreview() }));
  assert.equal(received.length, 1, "an ordinary overview never carries a trusted schedule preview");
  assertLocalFailure(received[0], { requestId: request_id });
  client.destroy();
});
