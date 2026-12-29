import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { projectSignal, verifiedTestOutcome } from '../src/shells/unified/work-beacon.ts';
import { renderDelivery, renderWorkTimeline } from '../src/shells/unified/work-timeline.ts';

const tool = {callId:'abc', tool:'read_file', path:'docs/a.md', startedAt:100, status:'running' as const, summary:'<img src=x>'};
const signal = {working:true, approval:false, stopping:false, startedAt:100, tools:[tool]};

test('live work prioritizes cancellation and approval over tool activity', () => {
  assert.equal(projectSignal(signal).detail,'a.md');
  assert.equal(projectSignal({...signal,approval:true}).action,'approval');
  assert.equal(projectSignal({...signal,approval:true,stopping:true}).action,'stopping');
  assert.equal(projectSignal({...signal,working:false}).action,'idle');
  assert.equal(projectSignal({...signal,tools:[{...tool,status:'ok'}],replying:true}).action,'reply');
  assert.equal(projectSignal({...signal,tools:[tool,tool]}).action,'parallel');
  assert.equal(projectSignal({...signal,tools:[tool,tool]}).detail,'2 个工具并行中');
});

test('work signal projects real tool nodes and outcome counts', () => {
  const view = projectSignal({...signal, tools:[tool,
    {...tool,callId:'ok',tool:'write_file',status:'ok'},
    {...tool,callId:'fail',tool:'run_tests',status:'fail',endSummary:'test failed'},
    {...tool,callId:'note',tool:'read_file',status:'note'},
  ]});
  assert.equal(view.action,'read');
  assert.deepEqual(view.counts,{running:1,ok:1,failed:1,note:1,total:4});
  assert.deepEqual(view.tools.map(item => [item.callId,item.name,item.status]),[['abc','read_file','running'],['ok','write_file','ok'],['fail','run_tests','fail'],['note','read_file','note']]);
  const failed = projectSignal({...signal,tools:[{...tool,status:'fail',endSummary:'denied'}]});
  assert.equal(failed.action,'failed');
  assert.equal(failed.detail,'1 项操作失败，请展开详情查看');
  assert.equal(projectSignal({...signal,replying:true,tools:[{...tool,status:'fail'}]}).action,'reply');
  assert.equal(projectSignal({...signal,tools:[{...tool,status:'fail'},{...tool,callId:'retry',status:'ok'}]}).action,'thinking');
  const wrappedFileOp = projectSignal({...signal,tools:[{...tool,tool:'run_evolved',summary:'write_text: secret_script.py --payload=secret',path:'src/ordinary.ts'}]});
  assert.equal(wrappedFileOp.action,'code');
  assert.equal(wrappedFileOp.tools[0].name,'write_text');
  assert.equal(wrappedFileOp.tools[0].detail,'ordinary.ts');
  assert.doesNotMatch(JSON.stringify(wrappedFileOp),/secret_script|payload=secret/);
});

test('timeline escapes payloads, deduplicates paths and keeps logs out of chat', () => {
  const html = renderWorkTimeline([tool,{...tool,callId:'def',status:'ok',logsTail:'secret-log',diff:'--- a\n+++ b\n-old\n+new'}]);
  assert.match(html,/data-doc-path="docs\/a.md"/);
  assert.doesNotMatch(html,/<img|secret-log|<img src=x>/);
  assert.doesNotMatch(html,/<img|secret-log/);
  assert.match(html,/1<\/strong> 个关联路径/);
  assert.match(html,/\+1<\/strong>/);
  assert.equal(renderWorkTimeline([]),'');
  const outcomes = renderWorkTimeline([
    {...tool,tool:'run_evolved',summary:'write_file: build-secret.ps1 -Flag x',status:'fail',endSummary:'secret command text',path:'src/view.ts'},
    {...tool,callId:'verify',tool:'run_project_tests',status:'note',summary:'test script contents must stay hidden'},
  ]);
  assert.match(outcomes,/写入文件/);
  assert.match(outcomes,/运行项目测试/);
  assert.match(outcomes,/1 项失败/);
  assert.match(outcomes,/1 项待后续验证/);
  assert.doesNotMatch(outcomes,/run_evolved|build-secret|secret command|test script contents|secret-log/);
});

test('beacon show levels and pause mode are presentation-only attributes', () => {
  const css = readFileSync(new URL('../src/shells/unified/work-beacon.css', import.meta.url),'utf8');
  assert.match(css,/data-show-level=quiet/);
  assert.match(css,/data-show-level=lively/);
  assert.match(css,/data-show-level=immersive/);
  assert.match(css,/data-show-paused=true/);
  assert.match(css,/animation-play-state:paused/);
  assert.match(css,/data-work-phase=parallel/);
  assert.match(css,/data-work-phase=failed/);
  assert.match(css,/--rail-space/);
  const timelineCss = readFileSync(new URL('../src/shells/unified/work-timeline.css', import.meta.url),'utf8');
  assert.match(timelineCss,/scrollbar-width:\s*thin/);
  assert.match(timelineCss,/is-fail/);
  assert.match(timelineCss,/is-note/);
});


test('green test phase requires a real successful test receipt and clears on newer uncertain work', () => {
  const testTool = { ...tool, tool:'run_project_tests', status:'ok' as const, endSummary:'exit_code=0, expected_exit_code=0' };
  assert.equal(verifiedTestOutcome([testTool]),'passed');
  assert.equal(verifiedTestOutcome([{...testTool,endSummary:'started'}]),'unknown');
  assert.equal(verifiedTestOutcome([{...testTool,status:'fail',endSummary:'exit_code=1'}]),'failed');
  assert.equal(verifiedTestOutcome([{...testTool,status:'running',endSummary:'exit_code=0, expected_exit_code=0'}]),'unknown');
  assert.equal(verifiedTestOutcome([{...testTool},{...testTool,callId:'new',status:'running',endSummary:'exit_code=0, expected_exit_code=0'}]),'unknown');
  assert.equal(verifiedTestOutcome([{...tool,tool:'run_command',status:'ok',endSummary:'tests passed'}]),'');
});

test('delivery requires a successful write, escapes diff and invalidates stale checks',()=>{
  const write={...tool,tool:'create_file',status:'ok' as const,diff:'+<img src=x>'};
  const pass={...tool,tool:'run_project_tests',status:'ok' as const,endSummary:'测试通过'};
  assert.equal(renderDelivery([tool,{...write,status:'fail'},pass]),'');
  const card=renderDelivery([write,write,pass]);
  assert.match(card,/已写入 1 个文件/);
  assert.match(card,/项目测试通过/);
  assert.doesNotMatch(card,/<img/);
  assert.match(renderDelivery([pass,write]),/暂无明确/);
});
