import test from 'node:test';
import assert from 'node:assert/strict';
import { mountWorkbenchDialog } from '../src/shells/unified/workbench-dialog.ts';

test('workbench dialog settles superseded, cancelled, accepted and disposed requests', async () => {
  const listeners = new Map();
  const field = { value: '新标题', focus() {}, textContent:'' };
  const dialog = mountWorkbenchDialog({
    classList: { add() {}, remove() {} }, querySelector: () => field, replaceChildren() {},
    addEventListener(type, fn, options) {
      listeners.set(type,fn);
      options.signal.addEventListener('abort', () => listeners.delete(type));
    },
  } as unknown as HTMLElement);
  const old = dialog.showWorkbenchConfirm('first');
  const prompt = dialog.showWorkbenchPrompt('<b>title</b>');
  assert.equal(await old,false);
  assert.equal(field.textContent,'<b>title</b>');
  const enter = {key:'Enter',target:{id:'workbench-dialog-input'},preventDefault(){}};
  listeners.get('keydown')({...enter,isComposing:true});
  field.value = '改名';
  listeners.get('keydown')(enter);
  assert.equal(await prompt,'改名');
  const cancelled = dialog.showWorkbenchPrompt('cancel');
  listeners.get('keydown')({...enter,key:'Escape'});
  assert.equal(await cancelled,null);
  const accepted = dialog.showWorkbenchConfirm('ok');
  listeners.get('click')({target:{id:'workbench-dialog-ok'}});
  assert.equal(await accepted,true);
  const pending = dialog.showWorkbenchConfirm('pending');
  dialog.dispose();
  assert.equal(await pending,false);
  assert.equal(listeners.size,0);
});
