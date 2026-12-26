import { test } from 'node:test';
import assert from 'node:assert/strict';
import { projectSignal } from '../src/shells/unified/work-beacon.ts';
import { renderWorkTimeline } from '../src/shells/unified/work-timeline.ts';
const tool = {callId:'abc', tool:'read_file', path:'docs/a.md', startedAt:100, status:'running' as const, summary:'<img src=x>'};
const signal = {working:true, approval:false, stopping:false, startedAt:100, tools:[tool]};
test('live work prioritizes cancellation and approval over tool activity', () => {
  assert.equal(projectSignal(signal).detail,'a.md');
  assert.equal(projectSignal({...signal,approval:true}).action,'approval');
  assert.equal(projectSignal({...signal,approval:true,stopping:true}).action,'stopping');
  assert.equal(projectSignal({...signal,working:false}).action,'idle');
  assert.equal(projectSignal({...signal,tools:[{...tool,status:'ok'}],replying:true}).action,'reply');
  assert.equal(projectSignal({...signal,tools:[tool,tool]}).detail,'2 个工具并行中');
});
test('timeline escapes payloads, deduplicates paths and keeps logs out of chat', () => {
  const html = renderWorkTimeline([tool,{...tool,callId:'def',status:'ok',logsTail:'secret-log',diff:'--- a\n+++ b\n-old\n+new'}]);
  assert.match(html,/data-doc-path="docs\/a.md"/);
  assert.match(html,/&lt;img/);
  assert.doesNotMatch(html,/<img|secret-log/);
  assert.match(html,/1<\/strong> 个关联路径/);
  assert.match(html,/\+1<\/strong>/);
  assert.equal(renderWorkTimeline([]),'');
});
