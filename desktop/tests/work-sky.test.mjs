import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { build } from 'esbuild';
import { chromium } from 'playwright';
import { fileURLToPath } from 'node:url';

const edge = process.env.ISOLATED_TEST_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const executablePath = existsSync(edge) ? edge : chromium.executablePath();
test('work sky follows live signals, day/night previews and reduced-motion preferences', { skip: !existsSync(executablePath) }, async t => {
  const bundle = await build({ stdin: { resolveDir: fileURLToPath(new URL('../src/shells/unified/', import.meta.url)), contents: `
    import { bindStarScene } from './star-scene';
    import { mountWorkBeacon } from './work-beacon';
    import './work-beacon.css';
    const shell = document.querySelector('.unified-shell');
    window.stars = bindStarScene(shell);
    window.beacon = mountWorkBeacon(shell, () => {});
    window.signal = (tools) => {
      const working = tools !== null;
      beacon.update({working, tools:(tools||[]).map((tool,i)=>({tool,callId:String(i),status:'running',summary:''})), startedAt:Date.now()});
      stars.sync(working,false);
    };
  ` }, bundle:true, loader:{".png":"dataurl"}, write:false, outdir:'out' });
  const browser = await chromium.launch({ executablePath, headless:true });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport:{width:1920,height:990}, reducedMotion:'no-preference' });
  await page.setContent('<html data-theme="dark" data-star-fx="medium"><body style="margin:0"><div class="unified-shell" data-main-focus="chat"><main class="unified-main" style="height:100vh;position:relative"><div class="unified-turn-assistant"></div></main></div></body></html>');
  for (const file of bundle.outputFiles) {
    if (file.path.endsWith('.css')) await page.addStyleTag({content:file.text});
    else await page.addScriptTag({content:file.text});
  }
  const visible = selector => page.locator(selector).first().isVisible();
  if (process.env.WORK_SKY_PREVIEW) {
    const day = process.env.WORK_SKY_THEME === 'light';
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, day ? 'light':'dark');
    const wallpaper = readFileSync(new URL(`../src/shells/unified/assets/chat-background-breeze-${day?'day':'night'}.png`,import.meta.url));
    await page.addStyleTag({content:'.unified-main{background:url(data:image/png;base64,'+wallpaper.toString('base64')+') right center/cover;font-family:Microsoft Yahei}'});
  }
  await page.evaluate(() => {
    beacon.update({working:true,startedAt:Date.now()-24000,tools:[
      {callId:'1',tool:'read_file',status:'ok',summary:'读取'},
      {callId:'2',tool:'search',status:'ok',summary:'搜索'},
      {callId:'3',tool:'write_file',status:'running',path:'src/index.ts',summary:'编辑'}]});
    stars.sync(true,false);
  });
  assert.equal(await page.locator('.lake-portrait, .lake-portrait-pose').count(), 0, 'work effects must not add a person overlay');
  assert.doesNotMatch(await page.locator('.work-beacon').innerText(), /undefined|NaN/);
  assert.equal(await page.locator('.work-tool-node').count(),3);
  assert.equal(await page.locator('.unified-shell').getAttribute('data-star-state'),'coding');
  if (process.env.WORK_SKY_PREVIEW) {
    await page.waitForTimeout(750);
    await page.screenshot({path:process.env.WORK_SKY_PREVIEW,clip:{x:1230,y:0,width:690,height:990}});
  }
  for (const [tools,selector] of [[[],'.astral-wheel'],[['read_file'],'.astral-sheet'],[['write_file'],'.astral-code'],[['web_search','read_file'],'.astral-cross']]) {
    await page.evaluate(list => signal(list), tools);
    assert.ok(await visible(selector), selector);
    assert.ok(await visible('.work-beacon'));
    assert.equal(await page.locator('.lake-portrait, .lake-portrait-pose').count(), 0, 'work effects must not add a person overlay');
  }
  await page.evaluate(() => {
    beacon.update({working:true,startedAt:Date.now(),tools:[{callId:'t1',tool:'run_project_tests',status:'ok',endSummary:'exit_code=0, expected_exit_code=0',summary:'tests'}]});
    stars.sync(true,false);
  });
  assert.equal(await page.locator('.unified-shell').getAttribute('data-test-result'),'passed');
  assert.equal(await page.locator('.unified-shell').getAttribute('data-star-state'),'test-passed');
  assert.ok(await visible('.test-wave'));
  await page.evaluate(() => {
    beacon.update({working:true,startedAt:Date.now(),tools:[{callId:'t2',tool:'run_project_tests',status:'ok',endSummary:'tests launched, result pending',summary:'tests'}]});
    stars.sync(true,false);
  });
  assert.equal(await page.locator('.unified-shell').getAttribute('data-test-result'),'unknown');
  await page.evaluate(() => { stars.finish('cancelled'); signal(null); });
  assert.equal(await visible('.astral-comet'),false);
  await page.evaluate(() => { signal([]); stars.finish('completed'); signal(null); });
  assert.ok(await visible('.astral-comet'));
  assert.ok(await visible('.completion-dust'));
  await page.evaluate(() => { stars.finish('error'); signal(null); });
  assert.equal(await page.locator('.unified-shell').getAttribute('data-star-state'),'error');
  await page.evaluate(() => signal([]));
  assert.equal(await visible('.astral-comet'),false);
  await page.evaluate(() => document.documentElement.dataset.starFx='off');
  assert.equal(await page.locator('.star-scene > i').count(),0);
  assert.ok((await page.locator('.star-scene').evaluate(node => node.childElementCount)) <= 40);
  assert.equal(await page.locator('.lake-portrait, .lake-portrait-pose').count(),0);
  await page.evaluate(() => document.documentElement.dataset.starFx='medium');
  await page.emulateMedia({ reducedMotion:'reduce' });
  await page.waitForSelector('[data-show-paused=true]',{timeout:2000});
  assert.equal(await visible('.work-sky'),false);
  assert.equal(await page.locator('.star-scene > i').count(),0);
  assert.ok((await page.locator('.star-scene').evaluate(node => node.childElementCount)) <= 40);
  assert.equal(await page.locator('.lake-portrait, .lake-portrait-pose').count(),0);
  await page.evaluate(() => { stars.dispose(); beacon.dispose(); });
  assert.equal(await page.locator('.work-sky,.work-beacon,.star-scene,.lake-portrait,.lake-portrait-pose').count(),0);
});
