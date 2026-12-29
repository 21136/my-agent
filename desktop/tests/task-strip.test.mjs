import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium } from 'playwright';
import { mountTaskStrip, taskView } from '../src/shells/unified/task-strip.ts';

const ctx = { sessionId:'s', busy:false, agentMode:true, confirming:false, cancelling:false, allowed:true, runId:'' };
const goal = { type:'goal.state', session_id:'s', goal_id:'test-1', status:'stopped', goal_text:'剧本 <img src=x>', next_step:'核对记录', pause_reason:'user',
  checkpoint_steps:[{ step:1, tool:'write_text', status:'done', file:'workspace/demo/a.txt' }] };
test('task controls are session-bound and do not override safety pauses or approvals', () => {
  const replyOnly = {...goal,status:'active',checkpoint_steps:[],next_step:'开始执行',budgets:{tool_turns_used:0}};
  assert.equal(taskView(replyOnly,ctx),null);
  assert.equal(taskView({...goal,status:'active',run_id:'r',awaiting_first_action:true,budgets:{tool_turns_used:3}}, {...ctx,busy:true,runId:'r'}),null);
  const restart = {...replyOnly,status:'paused',pause_reason:'process_restart'};
  const answered = {...ctx,hasAnsweredGoal:title=>title===goal.goal_text};
  assert.equal(taskView(restart,answered),null);
  assert.ok(taskView(restart,ctx));
  for (const change of [{pause_reason:'user_pause'},{acceptance_command:'check'},{checkpoint_steps:goal.checkpoint_steps},{multi_project_unverified:true},{budgets:{tool_turns_used:1}}]) assert.ok(taskView({...restart,...change},answered));
  assert.ok(taskView({...replyOnly,multi_project_unverified:true},ctx));
  assert.ok(taskView({...replyOnly,acceptance_command:'check'},ctx));
  assert.deepEqual(taskView(goal,ctx).actions,['status','resume','abandon']);
  assert.equal(taskView(goal,ctx).canDismissReminder,true);
  assert.equal(taskView({...goal,status:'active'},ctx),null,'completed tool receipts alone do not pin a task');
  assert.equal(taskView({...goal,status:'active',acceptance_command:'check'},ctx).canDismissReminder,true,'idle acceptance/continue tasks can quiet their reminder');
  assert.equal(taskView({...goal,status:'active',run_id:'r'}, {...ctx,busy:true,runId:'r'}).canDismissReminder,false,'a running task cannot dismiss its live status');
  assert.equal(taskView({...goal,run_id:'r'},{...ctx,confirming:true,runId:'r'}).canDismissReminder,false,'approval state remains visible and cannot be dismissed as a reminder');
  for (const changes of [{session_id:'other'},{session_id:''},{goal_id:'wrong\nid'},{status:'done'},{pause_reason:'abandoned'}]) assert.equal(taskView({...goal,...changes},ctx),null);
  for (const changes of [{busy:true},{confirming:true},{cancelling:true},{agentMode:false}]) assert.deepEqual(taskView({...goal,run_id:'r'},{...ctx,...changes,runId:'r'}).actions,[]);
  for (const changes of [{multi_project_unverified:true},{status:'paused',pause_reason:'authorization_required'},{checkpoint_steps:[{step:1,tool:'t',status:'uncertain'}]}]) assert.ok(!taskView({...goal,...changes},ctx).actions.includes('resume'));
  for (const state of [{busy:true},{confirming:true},{cancelling:true}]) {
    assert.equal(taskView({...goal,status:'active'}, {...ctx,...state}),null, 'live goal without run_id is hidden during unrelated activity');
    assert.equal(taskView({...goal,status:'active',run_id:'other'}, {...ctx,...state,runId:'r'}),null, 'different-run goal is hidden during unrelated activity');
  }
  assert.equal(taskView({...goal,status:'active',run_id:'r'}, {...ctx,busy:true,runId:'r'}).canStop,true);
  assert.equal(taskView({...goal,status:'active',run_id:'r'}, {...ctx,busy:true,cancelling:true,runId:'r'}).canStop,false);
});

test('GoalStateEvent run_title is preferred and ordinary empty active goals stay hidden', () => {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  globalThis.window = { localStorage: { getItem: () => null, setItem: () => {} } };
  globalThis.document = { activeElement: null };
  const el = {
    hidden: true, innerHTML: '', dataset: {},
    classList: { toggle() {} }, addEventListener() {}, contains: () => false,
    replaceChildren() { this.innerHTML = ''; },
  };
  const context = { ...ctx, busy: true, runId: 'run-1' };
  const api = mountTaskStrip(el, () => context, () => {}, () => {}, value => String(value));
  try {
    const running = { ...goal, status: 'active', run_id: 'run-1', run_title: '本轮验收任务' };
    api.accept(running);
    assert.match(el.innerHTML, /本轮验收任务/);
    assert.doesNotMatch(el.innerHTML, /剧本/, 'run_title replaces the legacy goal_text in the task bar');

    api.accept({ ...running, run_title: undefined });
    assert.match(el.innerHTML, /本轮任务/);
    assert.doesNotMatch(el.innerHTML, /剧本/, 'a running task without run_title does not show stale goal_text');
  } finally {
    if (oldWindow === undefined) delete globalThis.window; else globalThis.window = oldWindow;
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
  }

  const emptyActive = { ...goal, status: 'active', checkpoint_steps: [], acceptance_command: undefined,
    multi_project_unverified: false, next_step: '等待后续' };
  assert.equal(taskView(emptyActive, ctx), null, 'ordinary active state with no acceptance or unverified work is hidden');
  assert.ok(taskView({ ...emptyActive, acceptance_command: 'npm test' }, ctx), 'acceptance work stays visible');
  assert.ok(taskView({ ...emptyActive, checkpoint_steps: [{ step: 1, tool: 'write_text', status: 'uncertain' }] }, ctx), 'steps needing verification stay visible');
  assert.ok(taskView({ ...emptyActive, multi_project_unverified: true }, ctx), 'unverified multi-project work stays visible');
});
test('task strip exposes persistent reminder restore/query and execution overrides dismissal', () => {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  const values = new Map();
  globalThis.window = { localStorage: { getItem: key => values.get(key) ?? null, setItem: (key,value) => values.set(key,value) } };
  globalThis.document = { activeElement: null };
  const listeners = new Map();
  const el = {
    hidden: true, innerHTML: '', dataset: {},
    classList: { toggle() {} },
    addEventListener: (type, handler) => listeners.set(type, handler),
    contains: () => false,
    replaceChildren() { this.innerHTML = ''; },
  };
  const context = { ...ctx };
  const api = mountTaskStrip(el, () => context, () => {}, () => {}, value => String(value));
  try {
    api.accept(goal);
    assert.equal(el.hidden, false);
    listeners.get('click')({target:{closest:()=>({dataset:{task:'dismiss-reminder'}})}});
    assert.equal(el.hidden, true,'dismiss closes the whole strip');
    assert.equal(api.hasDismissedReminder(), true);
    api.restoreReminder();
    assert.equal(el.hidden, false,'menu restore reveals the task strip');
    assert.equal(api.hasDismissedReminder(), false);
    listeners.get('click')({target:{closest:()=>({dataset:{task:'dismiss-reminder'}})}});
    assert.equal(el.hidden, true);
    context.busy = true;
    api.paint();
    assert.equal(el.hidden, true,'unrelated busy execution cannot wake a dismissed reminder');
    context.busy = false;
    context.confirming = true;
    api.paint();
    assert.equal(el.hidden, true,'unrelated approval cannot wake a dismissed reminder');
    context.confirming = false;
    api.paint();
    assert.equal(el.hidden, true,'dismissal remains in force after unrelated execution/approval');
    api.restoreReminder();
    assert.equal(api.hasDismissedReminder(), false);
    assert.equal(el.hidden, false);
  } finally {
    if (oldWindow === undefined) delete globalThis.window; else globalThis.window = oldWindow;
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
  }
});

const edge=process.env.ISOLATED_TEST_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
test('unified shell displays receipts, preserves draft and binds recovery to the visible goal', {skip:!existsSync(edge),timeout:30000},async()=>{
  const bundle=await build({entryPoints:[fileURLToPath(new URL('../src/shells/unified/index.ts',import.meta.url))],bundle:true,write:false,outdir:'unused',platform:'browser',format:'iife',globalName:'Shell',define:{'import.meta.url':'"https://isolated.invalid/entry.js"'},loader:{'.png':'dataurl','.jpg':'dataurl','.svg':'dataurl','.woff2':'dataurl'},logLevel:'silent'});
  const browser=await chromium.launch({headless:true,executablePath:edge,args:['--disable-background-networking','--no-first-run']});
  try {
    const page=await browser.newPage({viewport:{width:1050,height:760}});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(3500);
    await page.route('**/*',r=>r.request().url()==='https://isolated.invalid/'?r.fulfill({contentType:'text/html',body:'<!doctype html><html data-theme="light"><body><div id="root"></div></body></html>'}):r.abort());
    await page.goto('https://isolated.invalid/');
    for(const f of bundle.outputFiles) if(f.path.endsWith('.css')) await page.addStyleTag({content:f.text}); else if(f.path.endsWith('.js')) await page.addScriptTag({content:f.text});
    await page.evaluate(g=>{
      window.myAgentDesktop={setBilibiliViewState:async()=>{},setShellDevViewState:async()=>{}};
      window.calls=[];
      const client=new Proxy({onEvent:f=>{window.emitFake=f;return ()=>{}},sendExecutionStop:id=>calls.push(id),connect:async()=>{},listSessionsMerged:async()=>[],sendMessage:(text,_,opts)=>{calls.push([text,opts.sessionId]);return {requestId:crypto.randomUUID(),sessionId:opts.sessionId}}},{get:(o,k)=>k in o?o[k]:(...args)=>String(k).startsWith('on')?()=>{}:undefined});
      window.testClient=client;window.disposeShell=Shell.mountUnifiedShell(document.querySelector('#root'),client);
      emitFake({type:'session.banner',session_id:'s',topics:[],turn_mode:'agent',turn_mode_label:'',phase:'S4'});emitFake(g);emitFake({...g,session_id:'other',status:'done'});
    },goal);
    const strip=page.locator('#task-strip');
    assert.deepEqual(errors,[]);
    assert.match(await strip.innerText(),/workspace\/demo\/a.txt/);
    assert.equal(await strip.locator('img').count(),0);
    await page.locator('#unified-input').fill('保留这份草稿');
    await strip.locator('[data-task=toggle]').click();
    assert.equal(await strip.locator('ul').isVisible(),false);
    await page.setViewportSize({width:390,height:750});
    assert.ok(await strip.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await strip.locator('[data-task=abandon]').click();
    assert.deepEqual(await page.evaluate(()=>calls),[]);
    await strip.locator('[data-task=resume]').click();
    assert.deepEqual(await page.evaluate(()=>calls),[['/goal resume:test-1','s']]);
    assert.equal(await page.locator('#unified-input').inputValue(),'保留这份草稿');
    await page.evaluate(g=>emitFake({...g,status:'done'}),goal);
    assert.equal(await strip.isVisible(),false);
    assert.deepEqual(errors,[]);
    await page.evaluate(g=>{
      emitFake({type:'execution.state',state:'running',run_id:'r',sequence:1});
      emitFake({...g,run_id:'r',status:'active'});
      const event={type:'activity.update',session_id:'s',run_id:'r',activity_source:'project_workers',batch_seq:1,total:2,phase:'started',started:1,returned:0,project_id:'alpha',text:'ignored'};
      emitFake(event);emitFake({...event,started:2,project_id:'beta'});
      emitFake({...event,started:2,phase:'returned',returned:1});
    },goal);
    const batch=page.locator('#workspace-batch');
    assert.match(await batch.innerText(),/alpha.*已返回.*beta.*执行中/s);
    await strip.locator('[data-task=stop]').click();
    assert.deepEqual(await page.evaluate(()=>calls),[['/goal resume:test-1','s'],'r']);
    assert.match(await strip.innerText(),/正在停止/);
    await page.evaluate(g=>{
      emitFake({type:'execution.state',state:'settled',run_id:'r',sequence:2,finish_reason:'cancelled'});
      emitFake({...g,run_id:'r'});
      emitFake({...g,run_id:'stale',status:'done'});
    },goal);
    assert.equal(await batch.isVisible(),false);
    assert.match(await strip.innerText(),/已停止/);
    await strip.locator('[data-task=dismiss-reminder]').click();
    assert.equal(await strip.isHidden(),true,'closing the reminder hides the entire task strip');
    await page.evaluate(g=>emitFake({...g,goal_id:'test-2',goal_text:'另一任务'}),goal);
    assert.equal(await strip.isVisible(),true,'a different task has independent reminder state');
    await page.evaluate(g=>emitFake(g),goal);
    assert.equal(await strip.isHidden(),true,'the dismissed reminder stays hidden when returning to this task');
    await page.evaluate(g=>{
      disposeShell();
      disposeShell=Shell.mountUnifiedShell(document.querySelector('#root'),testClient);
      emitFake({type:'session.banner',session_id:'s',topics:[],turn_mode:'agent',turn_mode_label:'',phase:'S4'});
      emitFake(g);
    },goal);
    assert.equal(await page.locator('#task-strip').isHidden(),true,'dismissal persists across shell remount');
    // A stale dismissed goal is never revived by activity/approval from another run.
    await page.evaluate(g=>{
      emitFake({type:'execution.state',state:'running',sequence:1});
      emitFake({...g,status:'active'});
    },goal);
    assert.equal(await page.locator('#task-strip').isHidden(),true,'busy without run_id cannot wake an old reminder');
    await page.evaluate(g=>{
      emitFake({type:'execution.state',state:'running',run_id:'unrelated',sequence:2});
      emitFake({type:'confirm.request',request_id:'confirm-unrelated',session_id:'s',run_id:'unrelated',preview:'confirm'});
      emitFake({...g,run_id:'another-run',status:'active'});
    },goal);
    assert.equal(await page.locator('#task-strip').isHidden(),true,'unrelated confirmation and run cannot wake an old reminder');
    await page.evaluate(g=>{
      emitFake({type:'execution.state',state:'stopping',run_id:'unrelated',sequence:3});
      emitFake({...g,run_id:'another-run',status:'active'});
    },goal);
    assert.equal(await page.locator('#task-strip').isHidden(),true,'unrelated cancellation cannot wake an old reminder');
    // A matching run with no actual work is still just a stale start hint.
    await page.evaluate(g=>{
      emitFake({type:'confirm.done',request_id:'confirm-unrelated',run_id:'unrelated',decision:'n'});
      emitFake({type:'execution.state',state:'settled',run_id:'unrelated',sequence:4,finish_reason:'cancelled'});
      emitFake({type:'execution.state',state:'running',run_id:'r2',sequence:5});
      emitFake({...g,run_id:'r2',status:'active',checkpoint_steps:[],next_step:'开始执行',budgets:{tool_turns_used:0}});
    },goal);
    assert.equal(await page.locator('#task-strip').isHidden(),true,'zero-tool matching run with no steps stays hidden');
    // Once this run has real step receipts, render the live strip with pause/stop controls.
    await page.evaluate(g=>emitFake({...g,run_id:'r2',status:'active',checkpoint_steps:[{step:1,tool:'write_text',status:'done',file:'workspace/demo/a.txt'}]}),goal);
    const liveStrip=page.locator('#task-strip');
    assert.equal(await liveStrip.isHidden(),true,'routine work does not push up the composer');
    assert.equal(await page.locator('#unified-stop').isVisible(), true);
    await page.locator('.unified-topbar-more').first().evaluate(el=>el.open=true);
    await page.waitForSelector('[data-pause-current]',{state:'attached'});
    await page.locator('.unified-topbar-more').first().evaluate(el=>el.open=false);
    assert.equal(await liveStrip.locator('[data-task=pause]').count(),1,'matching active run exposes pause');
    assert.equal(await liveStrip.locator('[data-task=stop]').count(),1,'matching active run exposes stop');
    await page.evaluate(()=>emitFake({type:'execution.state',state:'settled',run_id:'r2',sequence:6,finish_reason:'completed'}));
    assert.equal(await liveStrip.isHidden(),true,'settled execution returns to the dismissed reminder state');
    await page.evaluate(()=>emitFake({type:'session.banner',session_id:'other',topics:[],turn_mode:'agent',turn_mode_label:'',phase:'S4'}));
    assert.equal(await strip.isVisible(),false);
    assert.deepEqual(errors,[]);
    await page.evaluate(()=>disposeShell());
  } finally {await browser.close()}
});
