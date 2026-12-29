import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {chromium} from 'playwright';
import {build} from 'esbuild';
import {existsSync} from 'node:fs';

test('review dialog correlates replies, escapes text, confirms and reports conflicts',async t=>{
  const edge=process.env.ISOLATED_TEST_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
  const browser=await chromium.launch({executablePath:existsSync(edge)?edge:undefined}); t.after(()=>browser.close());
  const page=await browser.newPage();page.setDefaultTimeout(4000);
  const script=await build({entryPoints:['src/shells/unified/turn-change-review.ts'],bundle:true,format:'iife',globalName:'review',write:false});
  await page.route('http://127.0.0.1/',r=>r.fulfill({contentType:'text/html',body:'<button data-action="turn-change-review" data-turn-id="turn">查看</button>'}));
  await page.goto('http://127.0.0.1/');await page.addScriptTag({content:script.outputFiles[0].text});
  await page.evaluate(()=>{
    window.requests=[];window.ctrl=review.mountTurnChangeReview({client:{send:x=>requests.push(x)},confirm:()=>window.allow,getSessionId:()=> 'session'});
    document.querySelector('button').click();
    const result={...requests[0],type:'project.turn.diff.result',files:[{path:'demo.ts',status:'modified',diff:'-a\n+<button>fake</button>'}],tests:[{name:'unit suite',status:'failed',duration_ms:823,exit_code:1,detail:'assert <unsafe> output'}],conflicts:[{path:'later.ts',reason:'changed_since_turn'}]};
    if(ctrl.handleEvent({...result,session_id:'other'})) throw Error('stale');
    ctrl.handleEvent(result);
  });
  assert.equal(await page.locator('pre button').count(),0);
  assert.match(await page.locator('.turn-change-tests').innerText(),/unit suite[\s\S]*失败[\s\S]*823 ms[\s\S]*assert <unsafe> output/);
  assert.match(await page.locator('.turn-change-conflicts').innerText(),/later.ts[\s\S]*文件后来被修改过/);
  await page.locator('[data-turn-undo-all]').click();assert.equal(await page.evaluate(()=>requests.length),1);
  await page.evaluate(()=>window.allow=true);await page.locator('[data-turn-undo-file]').click();
  assert.equal(await page.evaluate(()=>requests[1].path),'demo.ts');
  await page.evaluate(()=>ctrl.handleEvent({...requests[1],type:'project.turn.undo.result',ok:false,restored:[],conflicts:[{path:'demo.ts',reason:'changed_since_turn'}]}));
  assert.match(await page.locator('.turn-change-conflicts').innerText(),/文件后来被修改过/);
  await page.locator('[data-turn-undo-all]').click();assert.equal(await page.evaluate(()=>requests[2].confirm&&!('path' in requests[2])),true);
  await page.locator('.turn-change-close').click();
  await page.locator('[data-action=\"turn-change-review\"]').click();
  await page.evaluate(()=>ctrl.handleEvent({...requests[3],type:'project.turn.diff.result',files:[],tests:[{name:'no-files verification',status:'passed',duration_ms:12,exit_code:0,detail:''},{name:'unreported suite',status:'unknown',duration_ms:0,exit_code:null,detail:'not run'}]}));
  assert.equal(await page.locator('.turn-change-file').count(),0);
  assert.match(await page.locator('.turn-change-tests').innerText(),/no-files verification[\s\S]*通过[\s\S]*unreported suite[\s\S]*未知[\s\S]*not run/);
  await page.evaluate(()=>ctrl.dispose());
});
