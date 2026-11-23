import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const ts = createRequire(import.meta.url)('typescript');
const cache = new Map();
function load(url) {
  if (cache.has(url.href)) return cache.get(url.href);
  const exports = {};
  cache.set(url.href, exports);
  const source = readFileSync(url, 'utf8');
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  new Function('exports', 'require', js)(exports, (id) => load(new URL(id.endsWith('.ts') ? id : `${id}.ts`, url)));
  return exports;
}
const { createChatSession } = load(new URL('../src/shells/chat-state.ts', import.meta.url));
const { getProcessTools } = load(new URL('../src/shells/activity-state.ts', import.meta.url));
const { renderActivityTimeline } = load(new URL('../src/shells/activity-timeline.ts', import.meta.url));

function setup() {
  const chat = createChatSession({ showProcess: true, confirmInBlocks: false });
  chat.handleEvent({ type: 'session.banner', session_id: 'explore-session', topics: [], turn_mode: 'agent', turn_mode_label: '', phase: 'S4' });
  chat.handleEvent({ type: 'execution.state', run_id: 'explore-run', state: 'running', sequence: 1 });
  chat.handleEvent({ type: 'turn.start', intent: 'explore', intent_label: '探索', run_id: 'explore-run' });
  chat.handleEvent({ type: 'tool.start', tool: 'explore', call_id: 'outer-explore', summary: '探索代码库', run_id: 'explore-run' });
  return chat;
}

function processBlock(chat) {
  return chat.model.blocks.find((block) => block.kind === 'process' && block.tools?.some((tool) => tool.callId === 'outer-explore'));
}

test('explore model and read phases update the same outer activity row while nested calls keep real rows', () => {
  const chat = setup();
  chat.handleEvent({ type: 'tool.progress', tool: 'explore', call_id: 'outer-explore', phase: 'model', round: 1, text: 'Explore model round 1', run_id: 'explore-run' });
  const process = processBlock(chat);
  assert.ok(process);
  const outer = getProcessTools(process).find((tool) => tool.callId === 'outer-explore');
  assert.equal(outer.progressText, '正在调用探索模型 · 第 1 轮');
  const firstHtml = renderActivityTimeline(process, { liveTurn: true, toolsFoldOpen: true });
  assert.match(firstHtml, /正在调用探索模型 · 第 1 轮/);

  chat.handleEvent({ type: 'tool.progress', tool: 'explore', call_id: 'outer-explore', phase: 'read_tool', round: 1, text: 'Explore read tool round 1', run_id: 'explore-run' });
  const secondOuter = getProcessTools(process).find((tool) => tool.callId === 'outer-explore');
  assert.equal(secondOuter.progressText, '正在探索读取资料 · 第 1 轮');
  assert.equal(getProcessTools(process).filter((tool) => tool.tool === 'explore').length, 1, 'phase updates must not create another explore row');

  chat.handleEvent({ type: 'tool.start', tool: 'file_read', call_id: 'nested-read-1', summary: '读取模块文件', phase: 'read_tool', round: 1, run_id: 'explore-run' });
  chat.handleEvent({ type: 'tool.progress', tool: 'file_read', call_id: 'nested-read-1', phase: 'read_tool', round: 1, text: '读取中…', run_id: 'explore-run' });
  const tools = getProcessTools(process);
  assert.equal(tools.filter((tool) => tool.callId === 'outer-explore').length, 1);
  assert.equal(tools.find((tool) => tool.callId === 'nested-read-1')?.progressText, '读取中…');
  chat.handleEvent({ type: 'tool.end', tool: 'file_read', call_id: 'nested-read-1', ok: true, summary: '读取完成', phase: 'read_tool', round: 1, run_id: 'explore-run' });
  assert.equal(getProcessTools(process).find((tool) => tool.callId === 'nested-read-1')?.status, 'ok');
  assert.equal(getProcessTools(process).filter((tool) => tool.callId === 'nested-read-1').length, 1, 'the end event settles the same real tool row');
  assert.match(renderActivityTimeline(process, { liveTurn: true, toolsFoldOpen: true }), /正在探索读取资料 · 第 1 轮/);
});


test('older tool.progress events still use their supplied text without phase metadata', () => {
  const chat = setup();
  chat.handleEvent({ type: 'tool.progress', call_id: 'outer-explore', text: '仍在执行旧版进度描述', run_id: 'explore-run' });
  const process = processBlock(chat);
  assert.equal(getProcessTools(process).find((tool) => tool.callId === 'outer-explore')?.progressText, '仍在执行旧版进度描述');
});
