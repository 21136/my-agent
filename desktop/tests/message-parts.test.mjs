import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync,readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium } from 'playwright';
const edge=process.env.ISOLATED_TEST_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
test('real chat renders unified readable surfaces, escaped user code, emoji and scrollable tables', {skip:!existsSync(edge),timeout:40000},async()=>{
  const bundle=await build({entryPoints:[fileURLToPath(new URL('../src/shells/unified/index.ts',import.meta.url))],bundle:true,write:false,outdir:'unused',platform:'browser',format:'iife',globalName:'Shell',define:{'import.meta.url':'"https://isolated.invalid/entry.js"'},loader:{'.png':'dataurl','.jpg':'dataurl','.svg':'dataurl','.woff2':'dataurl'},logLevel:'silent'});
  const browser=await chromium.launch({headless:true,executablePath:edge,args:['--disable-background-networking','--no-first-run']});
  try {
    const page=await browser.newPage({viewport:{width:1280,height:840}});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(3500);
    await page.route('**/*',r=>r.request().url()==='https://isolated.invalid/'?r.fulfill({contentType:'text/html',body:'<!doctype html><html data-theme="light"><body style="margin:0"><div id="root" style="height:100vh"></div></body></html>'}):/^https:\/\/isolated\.invalid\/pet-assets\/avatar\/pet-[a-z-]+\.webp$/.test(r.request().url()) ? r.fulfill({path:fileURLToPath(new URL('../public'+new URL(r.request().url()).pathname,import.meta.url))}) : r.abort());
    await page.goto('https://isolated.invalid/');
    await page.addStyleTag({content:readFileSync(new URL('../src/styles/theme.css',import.meta.url),'utf8')});
    for(const f of bundle.outputFiles) if(f.path.endsWith('.css')) await page.addStyleTag({content:f.text}); else if(f.path.endsWith('.js')) await page.addScriptTag({content:f.text});
    await page.evaluate(()=>{
      window.myAgentDesktop={setBilibiliViewState:async()=>{},setShellDevViewState:async()=>{}};
      Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copied=text}});
      const client=new Proxy({onEvent:f=>{window.emitFake=f;return ()=>{}},connect:async()=>{},listSessionsMerged:async()=>[]},{get:(o,k)=>k in o?o[k]:(...args)=>String(k).startsWith('on')?()=>{}:undefined});
      window.disposeShell=Shell.mountUnifiedShell(document.querySelector('#root'),client);
      emitFake({type:'session.banner',session_id:'s',topics:[],turn_mode:'agent',turn_mode_label:'',phase:'S4'});
      window.historyFixture=items=>emitFake({type:'session.history',session_id:'s',items});
      historyFixture([]);
    });
    const welcome=page.locator('.unified-presence-stage');
    await welcome.waitFor();
    assert.equal(await welcome.locator('.unified-presence-chip').count(),4);
    if(process.env.HOME_PREVIEW) await page.screenshot({path:process.env.HOME_PREVIEW});
    await welcome.getByText('整理文件',{exact:false}).first().click();
    assert.match(await page.locator('#unified-input').inputValue(),/先确认目录/);
    await page.locator('#unified-input').fill('');
    await page.evaluate(()=>{
      historyFixture([{role:'user',text:'👩🏽‍💻 ✨'},{role:'assistant',text:'写好了！🥰\n\n```python\nprint("Hello World")\n```\n\n运行 `python demo.py` 试试。\n\n| 文件 | 状态 |\n| --- | --- |\n| demo.py | 已保存 |'}]);
    });
    const chat=page.locator('#unified-chat');
    await chat.locator('.msg-code-copy').waitFor();
    assert.deepEqual(await chat.locator('.unified-turn-assistant .msg-parts > *').evaluateAll(nodes=>nodes.map(n=>n.classList[0])),['msg-text','msg-code','msg-text','msg-table']);
    assert.equal(await chat.locator('.msg-emoji').count(),1);
    assert.equal(await chat.locator('.unified-turn-assistant').evaluate(el=>getComputedStyle(el).backgroundColor),'rgba(0, 0, 0, 0)');
    assert.notEqual(await chat.locator('.unified-turn-assistant .msg-parts').first().evaluate(el=>getComputedStyle(el).backgroundColor),'rgba(0, 0, 0, 0)');
    await chat.locator('.msg-code-wrap').click();
    assert.equal(await chat.locator('.msg-code-wrap').getAttribute('aria-pressed'),'true');
    assert.equal(await chat.locator('.msg-code pre code').evaluate(el=>getComputedStyle(el).whiteSpace),'pre-wrap');
    await chat.locator('.msg-code-copy').click();
    assert.equal(await page.evaluate(()=>copied.trimEnd()),'print("Hello World")');
    assert.ok(await page.locator('.unified-main').evaluate(el => getComputedStyle(el).backgroundImage.includes('url(')));
    assert.equal(await page.locator('.unified-stage').evaluate(el => getComputedStyle(el).backgroundColor), 'rgba(0, 0, 0, 0)');
    const composerFill=()=>page.locator('#unified-composer').evaluate(el=>getComputedStyle(el).backgroundColor);
    assert.equal(await composerFill(),'rgba(244, 249, 255, 0.96)');
    if(process.env.CHAT_PREVIEW) await page.screenshot({path:process.env.CHAT_PREVIEW});
    await page.evaluate(()=>{
      document.documentElement.dataset.theme='dark';
      historyFixture([{role:'assistant',text:'```txt\n示例\n```\n\n这次只调整了阅读界面，原画和聊天位置都保留了。\n\n### 本次改动\n\n- **工程师**：能独立开发、调试、测试、交付。\n- **私人助理**：能管理文件、处理事务、操作电脑。\n- **长期搭档**：有稳定的人格、记忆和相处默契。\n\n> 鼠标移到表格上，可以突出当前行。\n\n| 主题 | 测试状态 |\n|---|---|\n| 日间 | 通过 |\n| 夜间 | 通过 |'}]);
    });
    await chat.locator('.msg-reading h3').waitFor();
    const reading = chat.locator('.msg-parts').filter({has:page.locator('.msg-reading h3')}).first();
    assert.notEqual(await reading.evaluate(el=>getComputedStyle(el).backgroundColor),'rgba(0, 0, 0, 0)');
    assert.ok(await reading.evaluate(el=>Math.abs(el.querySelector('.msg-table').offsetWidth - el.querySelector('.msg-reading').offsetWidth) <= 2));
    assert.ok(await reading.evaluate(el=>el.querySelector('.unified-reading-opener').getBoundingClientRect().bottom < el.querySelector('.unified-reading-prose').getBoundingClientRect().top));
    assert.equal(await reading.locator('.msg-reading').first().evaluate(el=>getComputedStyle(el).backgroundColor),'rgba(0, 0, 0, 0)');
    const list = reading.locator('ul').first();
    for (const size of [12, 16, 22]) {
      assert.ok(await list.evaluate((ul, px) => {
        ul.style.width = '12em';
        ul.style.setProperty('--ma-chat-font-size', px + 'px');
        return [...ul.children].every(li => {
          const style = getComputedStyle(li);
          return style.listStylePosition === 'outside' && style.listStyleType === 'disc' &&
            getComputedStyle(li, '::before').content === 'none' && li.scrollWidth <= li.clientWidth + 1 &&
            li.offsetHeight > parseFloat(style.lineHeight) * 1.5;
        });
      }, size));
    }
    await list.evaluate(ul=>ul.removeAttribute('style'));
    await page.locator('#unified-composer').evaluate(el=>Promise.all(el.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished)));
    assert.equal(await composerFill(),'rgba(17, 31, 55, 0.96)');
    if(process.env.CHAT_DARK_PREVIEW) await page.screenshot({path:process.env.CHAT_DARK_PREVIEW});
    await page.setViewportSize({width:420,height:740});
    await page.evaluate(()=>{
      document.documentElement.dataset.theme='dark';
      historyFixture([{role:'user',text:'[附件]\n- 示例.txt → workspace/demo.txt (text/plain)\n\n123\n```html\n<img onerror=bad>\n```\n结束'},{role:'assistant',text:'👨‍👩‍👧‍👦'}]);
    });
    await chat.locator('.history-attachment-chip').waitFor();
    assert.equal(await chat.locator('.unified-turn-user').filter({has:page.locator('.history-attachment-chip')}).locator('.msg-emoji, img').count(),0);
    assert.equal(await chat.locator('.unified-turn-user pre').innerText(),'<img onerror=bad>\n');
    assert.equal(await chat.locator('.unified-turn-assistant .msg-emoji').count(),1);
    assert.ok(await chat.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await page.evaluate(()=>{
      disposeShell();
      localStorage.setItem('star-library-v1',JSON.stringify(['项目说明','交付清单','设计笔记','开发计划'].map((name,i)=>({project:'project-0',path:name+'.md',pin:i===0,read:i?0:Date.now(),scroll:0,progress:i?undefined:48,changed:0,source:''}))));
      const client=new Proxy({onEvent:f=>{window.emitFake=f;return ()=>{}},connect:async()=>{},listSessionsMerged:async()=>[]},{get:(o,k)=>k in o?o[k]:(...args)=>String(k).startsWith('on')?()=>{}:undefined});
      window.disposeShell=Shell.mountUnifiedShell(document.querySelector('#root'),client);
      emitFake({type:'session.banner',session_id:'s',topics:[],turn_mode:'agent',turn_mode_label:'',phase:'S4'});
      const id='a'.repeat(32);
      historyFixture([{role:'user',text:'普通问答'},{role:'assistant',text:'已经回答'},{role:'user',text:'/goal status:'+id},{role:'assistant',text:'目标：普通问答\n当前状态：active\n\n开始执行'},{role:'user',text:'你是谁'},{role:'assistant',text:'我是你的搭档。'}]);
      window.oldGoal={type:'goal.state',session_id:'s',goal_id:id,goal_text:'普通问答',status:'paused',pause_reason:'process_restart',next_step:'开始执行',budgets:{tool_turns_used:0}};
      emitFake(oldGoal);
      emitFake({type:'error-diagnostic.update',session_id:'s',diagnostic:{session_id:'s',diagnostic_id:'4cc655fd-4208-4125-8793-ef2ef1248ef1',title:'工作记录',summary:'结果未知',report:'',timeline:[],status:'cancelled'}});
    });
    await chat.locator('.error-diagnostic-stopped > summary').waitFor();
    assert.equal(await page.locator('#task-strip').isVisible(),false);
    assert.doesNotMatch(await chat.innerText(), /\/goal status:|当前状态：active/);
    assert.match(await chat.innerText(), /查看(任务)?进度/);
    assert.equal(await chat.locator('[data-error-diagnostic-retry]').isVisible(),false);
    await chat.locator('.error-diagnostic-stopped > summary').click();
    assert.equal(await chat.locator('[data-error-diagnostic-retry]').isVisible(),true);
    await chat.locator('[data-dismiss-investigation]').click();
    assert.equal(await chat.locator('.error-diagnostic-stopped').count(),0);
    assert.ok(await page.evaluate(()=>Object.keys(localStorage).some(k=>k.startsWith('dismissed-investigation:s:'))));
    const diagnosticBase={session_id:'s',diagnostic_id:'4cc655fd-4208-4125-8793-ef2ef1248ef2',title:'待调查现场',summary:'请求失败，现场已保存',report:'不得在 captured 阶段展示的调查报告',diagnosis_failure:'不得展开',timeline:[{text:'不得展示的历史步骤'}],evidence:{secret:'不得展示的原始现场'},questions:['不得展示的追问'],status:'captured'};
    await page.evaluate(d=>emitFake({type:'error-diagnostic.update',session_id:'s',diagnostic:d}),diagnosticBase);
    const captured=chat.locator('[data-error-diagnostic="4cc655fd-4208-4125-8793-ef2ef1248ef2"]');
    await captured.waitFor();
    assert.equal(await chat.locator('[data-error-diagnostic]').count(),1);
    assert.equal(await captured.locator('summary').innerText(),'操作未完成 · 请求失败，现场已保存');
    await captured.locator('summary').click();
    assert.equal(await captured.locator('[data-error-diagnostic-retry]').innerText(),'调查原因');
    assert.equal(await captured.locator('form,details,.error-diagnostic-report,.error-diagnostic-failure').count(),0);
    assert.match((await captured.innerText()).trim(),/^操作未完成 · 请求失败，现场已保存\s+请求失败，现场已保存\s+调查原因$/);
    await page.evaluate(d=>emitFake({type:'error-diagnostic.update',session_id:'s',diagnostic:{...d,status:'running',report:'当前调查进展'}}),diagnosticBase);
    assert.equal(await chat.locator('[data-error-diagnostic-cancel]').count(),1);
    assert.equal(await chat.locator('[data-error-diagnostic-form]').count(),1);
    await page.evaluate(d=>emitFake({type:'error-diagnostic.list',session_id:'s',diagnostics:[d,{...d,diagnostic_id:'4cc655fd-4208-4125-8793-ef2ef1248ef3',status:'running'}]}),diagnosticBase);
    assert.equal(await chat.locator('[data-error-diagnostic]').count(),1);
    assert.equal(await chat.locator('[data-error-diagnostic="4cc655fd-4208-4125-8793-ef2ef1248ef3"]').count(),1);
    assert.equal(await chat.locator('[data-error-diagnostic-retry]').count(),0);
    await page.evaluate(()=>emitFake({...oldGoal,goal_text:'未回答的任务'}));
    await page.locator('#task-strip').waitFor();
    await page.setViewportSize({width:1280,height:840});
    await page.evaluate(()=>{
      document.documentElement.dataset.theme='light';
      emitFake({type:'project.list',projects:Array.from({length:86},(_,i)=>({id:'project-'+i,root:'workspace/demo'}))});
    });
    await page.locator('#unified-tool-docs').click();
    const search=page.locator('.library-project-search input');
    await search.pressSequentially('project-85');
    assert.equal(await page.locator('.library-project-card').count(),1);
    assert.equal(await search.evaluate(el=>el===document.activeElement),true);
    await search.fill('');
    const beforeExpand=await page.locator('.library-search').boundingBox();
    await page.locator('.library-project-more').click();
    assert.equal((await page.locator('.library-search').boundingBox()).y,beforeExpand.y);
    assert.equal(await page.locator('.library-book').count(),4);
    assert.equal(await page.locator('.library-project-card').count(),86);
    assert.ok(await page.locator('.library-project-grid').evaluate(el=>el.scrollHeight>el.clientHeight));
    await page.locator('.library-book').evaluateAll(books=>Promise.all(books.flatMap(el=>el.getAnimations().map(a=>a.finished))));
    if(process.env.SURFACE_DIR) await page.screenshot({path:process.env.SURFACE_DIR+'/shelf.png'});
    await page.setViewportSize({width:420,height:740});
    assert.ok(await page.locator('.library-home').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await page.setViewportSize({width:1280,height:840});
    for(const [route,target] of [['settings','#unified-settings'],['shell-dev','.shell-dev-evolution-space']]) {
      await page.evaluate(id=>document.querySelector('#unified-tool-'+id).click(),route);
      await page.locator(target).waitFor();
      if(process.env.SURFACE_DIR) await page.screenshot({path:process.env.SURFACE_DIR+'/'+route+'.png'});
    }
    assert.deepEqual(errors,[]);
    await page.evaluate(()=>disposeShell());
  } finally {await browser.close()}
});
