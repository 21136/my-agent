import test from 'node:test';
import assert from 'node:assert/strict';
import {existsSync} from 'node:fs';
import {chromium} from 'playwright';
import {createServer} from 'vite';
import {snippetAssets} from '../scripts/snippet-assets.mjs';

test('chat snippet: offline runtimes, stop, repair draft, static preview and cancellation',async t=>{
  const server=await createServer({configFile:false,plugins:[snippetAssets(process.cwd())],server:{host:'127.0.0.1',port:0,hmr:false,open:false},appType:'custom'});
  t.after(()=>server.close());
  server.middlewares.use('/fixture',(_req,res)=>{res.setHeader('Content-Type','text/html');res.end('<main id="unified-chat"></main>')});
  await server.listen();
  const edge=process.env.ISOLATED_TEST_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
  const browser=await chromium.launch({headless:true,executablePath:existsSync(edge)?edge:undefined});t.after(()=>browser.close());
  const page=await browser.newPage(); page.setDefaultTimeout(15000);
  page.on('pageerror',e=>console.log(e.message));
  await page.goto(server.resolvedUrls.local[0]+'fixture');
  await page.evaluate(async()=>{
    const {bindSnippetUI}=await import('/src/shells/unified/snippet-ui.ts');
    const {userMessageParts}=await import('/src/shells/unified/message-parts.ts');
    const root=document.querySelector('main');
    window.disposeUI=bindSnippetUI(root,text=>{window.draft=text;return true});
    window.show=(lang,src)=>{root.innerHTML=userMessageParts('```'+lang+'\n'+src+'\n```');};
  });
  let allow=false; page.on('dialog',d=>allow?d.accept():d.dismiss());
  const start=async(lang,src)=>{await page.evaluate(([l,s])=>show(l,s),[lang,src]); await page.locator('.snippet-run').click()};
  const output=async()=>{await page.locator('.snippet-result:is([data-status=ok],[data-status=error])').waitFor();return (await page.locator('.snippet-output').textContent()).trim()};
  await page.evaluate(()=>{
    window.myAgentDesktop={openArtifact:async (...args)=>{window.artifact=args}};
    show('tsx','export default () => <b>OK</b>');
  });
  await page.locator('.artifact-open').click();assert.equal(await page.evaluate(()=>window.artifact),undefined);
  allow=true;await page.locator('.artifact-open').click();
  assert.deepEqual(await page.evaluate(()=>window.artifact.map(s=>s.trim())),['jsx','export default () => <b>OK</b>']);allow=false;
  await start('py','print(1)');assert.equal(await page.locator('.snippet-result').count(),0);allow=true;
  await start('py','print(sum(range(101)))');assert.equal(await output(),'5050');
  const toggle=page.locator('.snippet-result summary');
  await toggle.click();assert.equal(await page.locator('.snippet-output').isVisible(),false);
  await toggle.click();assert.equal(await output(),'5050');
  await start('js','console.log(6*7,typeof window,typeof process)');assert.equal(await output(),'42 undefined undefined');
  await start('js','throw Error("sample")');assert.match(await output(),/sample/);
  await page.locator('[data-snippet-action=repair]').click();assert.match(await page.evaluate(()=>draft),/sample/);
  await start('js','while(true){}');await page.locator('[data-snippet-action=stop]').click();assert.equal(await page.locator('.snippet-status').textContent(),'已停止');
  await start('js','await new Promise(()=>{})');assert.match(await output(),/10 秒/);
  await start('js','console.log("x".repeat(20000))');assert.match(await output(),/输出已截断/);
  await start('html','<h1>Demo</h1><script>document.body.remove()</script>');
  const frame=page.frameLocator('.snippet-host iframe');assert.equal(await frame.locator('h1').textContent(),'Demo');assert.equal(await frame.locator('script').count(),0);
  await start('css','h1 { color: red; }');assert.equal(await frame.locator('h1').evaluate(el=>getComputedStyle(el).color),'rgb(255, 0, 0)');
  if(existsSync('node_modules/pyodide/'+JSON.parse((await import('node:fs')).readFileSync('node_modules/pyodide/pyodide-lock.json')).packages.matplotlib.file_name)){
    await start('py','import matplotlib.pyplot as plt\nplt.plot([1,3,2])');
    const text=await output();assert.equal(await page.locator('.snippet-host img').count(),1,text);
    await page.locator('.snippet-host img').evaluate(img=>img.decode());
  }
  await page.evaluate(()=>disposeUI());
});
