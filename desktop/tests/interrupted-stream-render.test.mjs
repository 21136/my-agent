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
const { createChatSession, turnEndStatusText, STREAM_INCOMPLETE_ASSISTANT_NOTE } = load(new URL('../src/shells/chat-state.ts', import.meta.url));

function expectIncompleteAssistantText(partial) {
  return `${partial}${STREAM_INCOMPLETE_ASSISTANT_NOTE}`;
}

function session() {
  const chat = createChatSession({ showProcess: false, confirmInBlocks: false });
  chat.handleEvent({ type: 'session.banner', session_id: 'session-stream', topics: [], turn_mode: 'agent', turn_mode_label: '', phase: 'S4' });
  chat.handleEvent({ type: 'turn.start', intent: 'answer', intent_label: '回复', run_id: 'run-stream' });
  return chat;
}

test('stream_incomplete turn end settles the partial stream as a visible assistant reply', () => {
  const chat = session();
  chat.handleEvent({ type: 'assistant.delta', run_id: 'run-stream', text: '已收到的部分内容' });
  chat.handleEvent({ type: 'turn.end', run_id: 'run-stream', ok: false, finish_reason: 'stream_incomplete' });
  assert.equal(chat.model.blocks.some((block) => block.kind === 'assistant-streaming'), false);
  assert.equal(
    chat.model.blocks.filter((block) => block.kind === 'assistant').at(-1)?.text,
    expectIncompleteAssistantText('已收到的部分内容'),
  );
  assert.equal(chat.model.blocks.some((block) => block.kind === 'notice'), false, 'terminal reason should not add a duplicate banner');
  assert.equal(chat.model.executionFinishReason, 'stream_incomplete');
  assert.equal(turnEndStatusText('stream_incomplete'), '回复未完整收到');
});

test('assistant.done accepts an optional interrupted finish reason and preserves its partial text', () => {
  const chat = session();
  chat.handleEvent({ type: 'assistant.delta', run_id: 'run-stream', text: 'delta 部分文本' });
  chat.handleEvent({ type: 'assistant.done', run_id: 'run-stream', text: '', finish_reason: 'stream_incomplete' });
  assert.equal(
    chat.model.blocks.filter((block) => block.kind === 'assistant').at(-1)?.text,
    expectIncompleteAssistantText('delta 部分文本'),
  );
  chat.handleEvent({ type: 'execution.state', run_id: 'run-stream', state: 'settled', sequence: 1, finish_reason: 'completed' });
  chat.handleEvent({ type: 'turn.end', run_id: 'run-stream', ok: false, finish_reason: 'completed' });
  assert.equal(chat.model.executionFinishReason, 'stream_incomplete', 'later generic settlement must not hide the terminal stream reason');
  assert.equal(turnEndStatusText(chat.model.executionFinishReason), '回复未完整收到');
});

test('stream_incomplete does not change cancellation or timeout behavior', () => {
  for (const [finish_reason, expectedNotice] of [['cancelled', '回合已停止'], ['timeout', '回合超时已停止']]) {
    const chat = session();
    chat.handleEvent({ type: 'assistant.delta', run_id: 'run-stream', text: 'partial' });
    chat.handleEvent({ type: 'turn.end', run_id: 'run-stream', ok: false, finish_reason });
    assert.equal(chat.model.blocks.some((block) => block.kind === 'assistant-streaming'), false);
    assert.equal(chat.model.blocks.some((block) => block.kind === 'assistant' && block.text === 'partial'), false);
    assert.ok(chat.model.blocks.some((block) => block.kind === 'notice' && block.text === expectedNotice));
  }
});


test('assistant.done without finish_reason keeps streamed partial for incomplete live cutoff', () => {
  const chat = session();
  chat.handleEvent({ type: 'assistant.delta', run_id: 'run-stream', text: '断流后仍应保留的片段' });
  chat.handleEvent({ type: 'assistant.done', run_id: 'run-stream', text: '' });
  assert.equal(chat.model.blocks.some((block) => block.kind === 'assistant-streaming'), false);
  assert.equal(
    chat.model.blocks.filter((block) => block.kind === 'assistant').at(-1)?.text,
    expectIncompleteAssistantText('断流后仍应保留的片段'),
  );
  assert.equal(chat.model.executionFinishReason, 'stream_incomplete');
});

test('complete empty assistant.done without a streaming partial still creates no bubble', () => {
  const chat = session();
  chat.handleEvent({ type: 'assistant.done', run_id: 'run-stream', text: '' });
  assert.equal(chat.model.blocks.some((block) => block.kind === 'assistant'), false);
  assert.equal(chat.model.blocks.some((block) => block.kind === 'assistant-streaming'), false);
});

test('complete assistant.done with final text is unchanged', () => {
  const chat = session();
  chat.handleEvent({ type: 'assistant.delta', run_id: 'run-stream', text: 'partial while streaming' });
  chat.handleEvent({ type: 'assistant.done', run_id: 'run-stream', text: 'final complete text' });
  const assistant = chat.model.blocks.filter((block) => block.kind === 'assistant').at(-1);
  assert.equal(assistant?.text, 'final complete text');
  assert.doesNotMatch(String(assistant?.text || ''), /流式回复中断/);
});

test('a new turn does not inherit the previous turn stream interruption status', () => {
  const chat = session();
  chat.handleEvent({ type: 'assistant.done', run_id: 'run-stream', text: 'partial', finish_reason: 'stream_incomplete' });
  chat.handleEvent({ type: 'execution.state', run_id: 'run-next', state: 'running', sequence: 1 });
  chat.handleEvent({ type: 'turn.start', intent: 'answer', intent_label: '回复', run_id: 'run-next' });
  chat.handleEvent({ type: 'turn.end', run_id: 'run-next', ok: true, finish_reason: 'completed' });
  assert.equal(chat.model.executionFinishReason, 'completed');
  assert.equal(turnEndStatusText(chat.model.executionFinishReason), null);
});
