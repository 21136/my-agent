import test from 'node:test';
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { chromium } from 'playwright';
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
const edge = process.env.ISOLATED_TEST_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const dir = fileURLToPath(new URL('../src/',import.meta.url));
test('model services: create, discover, import, edit and delete in isolated renderer', { skip: !existsSync(edge), timeout:30000 }, async()=>{
  const bundle = await build({entryPoints:[dir+'model-settings.ts'],bundle:true,write:false,outdir:'out',globalName:'Settings',format:'iife'});
  const browser = await chromium.launch({headless:true,executablePath:edge});
  try {
    const page = await browser.newPage({viewport:{width:1180,height:780}});
    page.setDefaultTimeout(4000);
    const errors=[];
    page.on('pageerror', e=>errors.push(e.message));
    await page.route('**/*',route=>route.fulfill({contentType:'text/html',body:'<!doctype html><html data-theme="light"><body></body></html>'}));
    await page.goto('https://isolated.invalid');
    await page.addStyleTag({path:dir+'styles/theme.css'});
    for(const f of bundle.outputFiles) {
      if(f.path.endsWith('.css')) await page.addStyleTag({content:f.text});
      else await page.addScriptTag({content:f.text});
    }
    await page.evaluate(()=>{
      const listeners=[];
      let providers=[];
      window.requests=[];
      window.settings=Settings.mountModelSettings({onEvent(fn){listeners.push(fn);return ()=>{};},send(payload){
        window.requests.push(structuredClone(payload));
        if(payload.action==='save') providers=[{...structuredClone(payload.provider),id:'one',configured:true}];
        if(payload.action==='delete') providers=[];
        const event={type:'providers.state',request_id:payload.request_id,providers,saved_id:'one',discovered:payload.action==='discover'?['m1','m2']:undefined};
        queueMicrotask(()=>listeners.forEach(fn=>fn(event)));
      }});
      window.settings.openSettings();
    });
    const panel=page.locator('.provider-settings-panel');
    const action=name=>panel.locator(`[data-action="${name}"]`).first().click();
    await action('new');
    await panel.locator('[data-field=name]').fill('Demo');
    await panel.locator('[data-field=base_url]').fill('https://example.invalid');
    await panel.locator('[data-key]').fill('fixture-key');
    await action('model-add');
    await panel.locator('[data-model-field=model_id]').fill('m1');
    await action('save');
    assert.match(await panel.locator('.provider-summary').first().innerText(),/m1/);
    if(process.env.SURFACE_DIR) await page.screenshot({path:process.env.SURFACE_DIR+'/provider.png'});
    await action('test');
    await action('discover');
    await action('import-all');
    await action('import');
    await action('save');
    const saves=await page.evaluate(()=>requests.filter(r=>r.action==='save'));
    assert.equal(saves[0].api_key,'fixture-key');
    assert.equal(saves[0].provider.base_url,'https://example.invalid/v1');
    assert.equal(saves[1].api_key,undefined);
    assert.deepEqual(saves[1].provider.models.map(m=>m.model_id),['m1','m2']);
    await page.setViewportSize({width:640,height:580});
    await page.evaluate(()=>document.documentElement.dataset.theme='dark');
    await action('edit');
    await panel.locator('[data-field=base_url]').fill('https://changed.invalid');
    await action('save');
    assert.match(await panel.locator('#provider-status').innerText(),/Key/);
    await action('cancel');
    page.once('dialog',dialog=>dialog.accept());
    await action('delete');
    assert.equal(await panel.locator('[data-provider]').count(),0);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
});

test('new provider can discover before save, import models, then save in isolated renderer', { skip: !existsSync(edge), timeout:30000 }, async()=>{
  const bundle = await build({entryPoints:[dir+'model-settings.ts'],bundle:true,write:false,outdir:'out',globalName:'Settings',format:'iife'});
  const browser = await chromium.launch({headless:true,executablePath:edge});
  try {
    const page = await browser.newPage({viewport:{width:1180,height:780}});
    page.setDefaultTimeout(4000);
    const errors=[];
    page.on('pageerror', e=>errors.push(e.message));
    await page.route('**/*',route=>route.fulfill({contentType:'text/html',body:'<!doctype html><html data-theme="light"><body></body></html>'}));
    await page.goto('https://isolated.invalid');
    await page.addStyleTag({path:dir+'styles/theme.css'});
    for(const f of bundle.outputFiles) {
      if(f.path.endsWith('.css')) await page.addStyleTag({content:f.text});
      else await page.addScriptTag({content:f.text});
    }
    await page.evaluate(()=>{
      const listeners=[];
      let providers=[];
      window.requests=[];
      window.settings=Settings.mountModelSettings({onEvent(fn){listeners.push(fn);return ()=>{};},send(payload){
        window.requests.push(structuredClone(payload));
        if(payload.action==='save') providers=[{...structuredClone(payload.provider),id:'new-provider',configured:true}];
        const event={type:'providers.state',request_id:payload.request_id,providers,saved_id:'new-provider',discovered:payload.action==='discover'?['fresh-a','fresh-b']:undefined};
        queueMicrotask(()=>listeners.forEach(fn=>fn(event)));
      }});
      window.settings.openSettings();
    });
    const panel=page.locator('.provider-settings-panel');
    const action=name=>panel.locator(`[data-action="${name}"]`).first().click();
    await action('new');
    await panel.locator('[data-field=name]').fill('Unsaved Demo');
    await panel.locator('[data-field=base_url]').fill('https://unsaved.example.test');
    await panel.locator('[data-key]').fill('unsaved-fixture-key');
    await action('discover');
    await page.waitForFunction(()=>requests.some(r=>r.action==='discover'));
    const beforeImport=await page.evaluate(()=>structuredClone(requests));
    assert.equal(beforeImport.filter(r=>r.action==='save').length,0,'discover must not save the draft');
    const discover=beforeImport.find(r=>r.action==='discover');
    assert.ok(discover,'new unsaved provider should send discover');
    assert.equal(discover.base_url,'https://unsaved.example.test/v1');
    assert.equal(discover.api_key,'unsaved-fixture-key');
    assert.equal(discover.id,undefined,'unsaved discovery must not depend on a saved provider id');

    await action('import-all');
    await action('import');
    await action('save');
    await page.waitForFunction(()=>requests.some(r=>r.action==='save'));
    const requests=await page.evaluate(()=>structuredClone(requests));
    const save=requests.find(r=>r.action==='save');
    assert.ok(save,'imported models should be saved only after explicit save');
    assert.equal(save.api_key,'unsaved-fixture-key');
    assert.equal(save.provider.base_url,'https://unsaved.example.test/v1');
    assert.deepEqual(save.provider.models.map(m=>m.model_id),['fresh-a','fresh-b']);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
});
