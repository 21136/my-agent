import test from 'node:test';
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {rememberAgentChild, stopOwnedAgentProcessTree} from '../electron/owned-agent-process-tree.ts';

test('unregistered pid cannot be terminated', async () => {
  assert.equal((await stopOwnedAgentProcessTree({pid:process.pid,exitCode:null,signalCode:null})).status,'unknown');
});

test('Windows emergency stop verifies a disposable owned parent and its child', {skip:process.platform!=='win32',timeout:20000},async () => {
  const start=Date.now();
  const owned=spawn(process.execPath,['-e',`const sub=require('node:child_process').spawn(process.execPath,['-e','setTimeout(()=>{},15000)'],{windowsHide:true,stdio:'ignore'}); console.log(sub.pid); setTimeout(()=>{},15000)`],{windowsHide:true,stdio:['ignore','pipe','pipe']});
  rememberAgentChild(owned,start);
  try {
    const [line]=await once(owned.stdout,'data');
    const pid=Number(line.toString().trim());
    assert.ok(pid>0);
    const result=await stopOwnedAgentProcessTree(owned);
    assert.equal(result.status,'exited',JSON.stringify(result));
    assert.throws(()=>process.kill(pid,0),{code:'ESRCH'});
  } finally { if (owned.exitCode===null && owned.signalCode===null) owned.kill(); }
});
