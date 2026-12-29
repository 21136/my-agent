import { test } from 'node:test';import assert from 'node:assert/strict';import { existsSync } from 'node:fs';import { fileURLToPath } from 'node:url';import { build } from 'esbuild';import { chromium } from 'playwright';const executablePath = process.env.ISOLATED_TEST_BROWSER;test('lake wallpaper opt-in plays with empty chat, independent work intensity, and pauses safely', { skip: !executablePath || !existsSync(executablePath) }, async t => {  const browser = await chromium.launch({ executablePath, headless: true });  t.after(() => browser.close());  const page = await browser.newPage({ reducedMotion: 'no-preference' });  page.setDefaultTimeout(6000);  await page.route('https://lake.test/**', route => {    const path = new URL(route.request().url()).pathname;    if (path === '/') return route.fulfill({ contentType: 'text/html', body: '<html data-theme="light" data-star-fx="medium" data-lake-video="off"><body><div class="unified-shell" data-main-focus="chat"><main class="unified-main"><div id="unified-chat"></div></main></div></body></html>' });    if (!/^\/pet-assets\/lake\/(day|night)\.webm$/.test(path)) return route.abort();    return route.fulfill({ path: fileURLToPath(new URL('../public' + path, import.meta.url)), contentType: 'video/webm' });  });  await page.goto('https://lake.test/');  const bundle = await build({ stdin: { resolveDir: fileURLToPath(new URL('../src/shells/unified/', import.meta.url)), contents: `import {mountLakeVideo} from './lake-video'; window.lake=mountLakeVideo(document.querySelector('.unified-shell'),document.querySelector('.unified-main'));` }, bundle: true, write: false, outdir: 'out' });  for (const f of bundle.outputFiles) await (f.path.endsWith('.css') ? page.addStyleTag({ content: f.text }) : page.addScriptTag({ content: f.text }));  const v = page.locator('.lake-video video');  assert.equal(await v.getAttribute('src'), null, 'the user switch defaults off');  await page.evaluate(() => { document.documentElement.dataset.lakeVideo = 'on'; document.documentElement.dataset.starFx = 'low'; });  await page.waitForFunction(() => { const v = document.querySelector('video'); return new URL(v.currentSrc).pathname.endsWith('day.webm') && v.currentTime > .12 && !v.paused && v.videoWidth === 1920 && v.videoHeight === 1080 && v.muted && v.loop; });  assert.equal(await v.isVisible(), true);  for (const [theme, clip] of [['dark', 'night'], ['light', 'day']]) {    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; document.documentElement.dataset.starFx = 'off'; }, theme);    await page.waitForFunction(clip => { const v = document.querySelector('video'); return new URL(v.currentSrc).pathname.endsWith(clip + '.webm') && !v.paused && v.videoWidth > 0 && v.videoHeight > 0; }, clip);  }  await page.evaluate(() => document.querySelector('.unified-shell').dataset.mainFocus = 'settings');  await page.waitForFunction(() => document.querySelector('video').paused && !document.querySelector('.lake-video[data-active]'));  await page.evaluate(() => { document.querySelector('.unified-shell').dataset.mainFocus = 'chat'; document.documentElement.dataset.starFx = 'high'; });  await page.waitForFunction(() => !document.querySelector('video').paused);  await page.emulateMedia({ reducedMotion: 'reduce' });  await page.waitForFunction(() => document.querySelector('video').paused);  await page.evaluate(() => window.lake.dispose());  assert.equal(await v.count(), 0);});
test('day wallpaper recovers from first media failure and remains visibly playable', { skip: !executablePath || !existsSync(executablePath), timeout: 30000 }, async t => {
  const browser = await chromium.launch({ executablePath, headless: true });
  t.after(() => browser.close());
  const page = await browser.newPage({ reducedMotion: 'no-preference' });
  page.setDefaultTimeout(10000);
  let dayRequests = 0;
  await page.route('https://lake.test/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: '<html data-theme="light" data-star-fx="low" data-lake-video="on"><body><div class="unified-shell" data-main-focus="chat"><main class="unified-main"><div id="unified-chat"></div></main></div></body></html>' });
    if (url.pathname === '/pet-assets/lake/day.webm') {
      dayRequests++;
      if (dayRequests === 1) return route.abort('failed');
      return route.fulfill({ path: fileURLToPath(new URL('../public/pet-assets/lake/day.webm', import.meta.url)), contentType: 'video/webm' });
    }
    return route.abort();
  });
  await page.goto('https://lake.test/');
  const bundle = await build({ stdin: { resolveDir: fileURLToPath(new URL('../src/shells/unified/', import.meta.url)), contents: `import {mountLakeVideo} from './lake-video'; window.lake=mountLakeVideo(document.querySelector('.unified-shell'),document.querySelector('.unified-main'));` }, bundle: true, write: false, outdir: 'out' });
  for (const f of bundle.outputFiles) await (f.path.endsWith('.css') ? page.addStyleTag({ content: f.text }) : page.addScriptTag({ content: f.text }));
  await page.waitForFunction(() => document.querySelector('video')?.error !== null);
  await page.waitForFunction(() => {
    const video = document.querySelector('.lake-video video');
    return video?.currentSrc && new URL(video.currentSrc).pathname.endsWith('/pet-assets/lake/day.webm') && video.currentTime > 0.15 && !video.paused && video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0 && document.querySelector('.lake-video')?.hasAttribute('data-active');
  }, null, { timeout: 20000 });
  const video = page.locator('.lake-video video');
  assert.equal(await video.isVisible(), true, 'recovered source video is visible');
  const initial = await video.evaluate(el => el.currentTime);
  await page.waitForFunction(previous => document.querySelector('.lake-video video').currentTime > previous + 0.2, initial);
  assert.ok(dayRequests >= 2, 'failed day.webm was requested again from the same source path');
  assert.equal(new URL(await video.getAttribute('src'), 'https://lake.test/').pathname, '/pet-assets/lake/day.webm');
  assert.equal(await video.evaluate(el => el.loop && el.muted), true);
  await page.evaluate(() => window.lake.dispose());
});


test('playing lake wallpaper recovers automatically after pause within six seconds', { skip: !executablePath || !existsSync(executablePath), timeout: 30000 }, async t => {
  const browser = await chromium.launch({ executablePath, headless: true });
  t.after(() => browser.close());
  const page = await browser.newPage({ reducedMotion: 'no-preference' });
  page.setDefaultTimeout(10000);
  await page.route('https://lake.test/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: '<html data-theme="light" data-lake-video="on"><body><div class="unified-shell" data-main-focus="chat"><main class="unified-main"></main></div></body></html>' });
    if (url.pathname === '/pet-assets/lake/day.webm') return route.fulfill({ path: fileURLToPath(new URL('../public/pet-assets/lake/day.webm', import.meta.url)), contentType: 'video/webm' });
    return route.abort();
  });
  await page.goto('https://lake.test/?wallpaper=lake');
  const bundle = await build({ stdin: { resolveDir: fileURLToPath(new URL('../src/shells/unified/', import.meta.url)), contents: "import {mountLakeVideo} from './lake-video'; window.lake=mountLakeVideo(document.querySelector('.unified-shell'),document.querySelector('.unified-main'));" }, bundle: true, write: false, outdir: 'out' });
  for (const f of bundle.outputFiles) await (f.path.endsWith('.css') ? page.addStyleTag({ content: f.text }) : page.addScriptTag({ content: f.text }));
  const video = page.locator('.lake-video video');
  await page.waitForFunction(() => {
    const v = document.querySelector('.lake-video video');
    return v && new URL(v.currentSrc).pathname.endsWith('/pet-assets/lake/day.webm') && v.currentTime > 0.2 && !v.paused && document.querySelector('.lake-video')?.hasAttribute('data-active');
  });
  assert.equal(await video.isVisible(), true, 'wallpaper is visible before pause');
  const beforePause = await video.evaluate(v => v.currentTime);
  await video.evaluate(v => v.pause());
  await page.waitForFunction(() => document.querySelector('.lake-video video')?.paused === true);
  await page.waitForFunction(previous => {
    const v = document.querySelector('.lake-video video');
    return v && !v.paused && v.currentTime > previous + 0.2 && document.querySelector('.lake-video')?.hasAttribute('data-active');
  }, beforePause, { timeout: 6000 });
  assert.equal(await video.isVisible(), true, 'wallpaper is visible after automatic recovery');
  await page.evaluate(() => window.lake.dispose());
});
