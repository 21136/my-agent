import test from 'node:test';
import {build} from 'esbuild';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import electron from 'electron';

test('isolated Electron artifact window runs interactive HTML, React and Vue',async t=>{
  const dir=await mkdtemp(path.join(tmpdir(),'artifact-test-'));
  t.after(()=>rm(dir,{recursive:true,force:true,maxRetries:4}));
  const outfile=path.join(dir,'main.cjs');
  await build({stdin:{resolveDir:process.cwd(),contents:`
    const {app,BrowserWindow}=require('electron');
    const {openArtifact}=require('./electron/artifact-window.ts');
    const assert=require('node:assert/strict');
    app.setPath('userData',__dirname);
    BrowserWindow.prototype.show=function(){};
    app.whenReady().then(async()=>{
      const parent=new BrowserWindow({show:false});
      for(const [kind,src] of [
        ['html','<button onclick="this.textContent=42">run</button>'],
        ['jsx','import React, {useState} from "react";export default function App(){const [n,set]=useState(0);return <button onClick={()=>set(42)}>{n}</button>}'],
        ['vue','<script setup>import {ref} from "vue";const n=ref(0)</script><template><button @click="n=42">{{n}}</button></template>']
      ]){
        await openArtifact(parent,kind,src,${JSON.stringify(path.resolve('node_modules'))});
        const wc=parent.getChildWindows()[0].webContents;
        const evaluate=code=>wc.mainFrame.frames[0]?.executeJavaScript(code);
        for(let i=0;i<70;i++){
          await new Promise(r=>setTimeout(r,90));
          if(await evaluate('!!document.querySelector("button")'))break;
        }
        assert.equal(await evaluate('typeof require+typeof window.myAgentDesktop'), 'undefinedundefined');
        assert.equal(await evaluate('!!document.querySelector("button")'),true,kind+': '+await wc.executeJavaScript('document.querySelector("pre").textContent'));
        await evaluate('document.querySelector("button").click()');
        await new Promise(r=>setTimeout(r,120));
        assert.equal(await evaluate('document.querySelector("button").textContent'),'42');
        await wc.executeJavaScript('document.querySelectorAll("button")[2].click()');
        assert.equal(await wc.executeJavaScript('document.querySelector("iframe").offsetWidth'),390);
      }
      app.exit(0);
    }).catch(err=>{console.error(err);app.exit(1)});
  `},bundle:true,platform:'node',external:['electron'],outfile});
  const env={...process.env};delete env.ELECTRON_RUN_AS_NODE;
  await promisify(execFile)(electron,[outfile],{env,windowsHide:true,timeout:40000});
});
