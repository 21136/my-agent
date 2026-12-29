/** Electron workbench dialogs. Every open request settles exactly once. */
export function mountWorkbenchDialog(host: HTMLElement) {
  type Request = { kind: 'prompt'; resolve: (value: string | null) => void }
    | { kind: 'confirm'; resolve: (value: boolean) => void };
  let pending: Request | undefined;
  const events = new AbortController();

  function finish(accepted: boolean) {
    if (!pending) return;
    const value = host.querySelector<HTMLInputElement>('#workbench-dialog-input')?.value ?? '';
    if (pending.kind === 'confirm') pending.resolve(accepted);
    else pending.resolve(accepted ? value : null);
    pending = undefined;
    host.classList.add('hidden');
    host.replaceChildren();
  }

  function open(title: string, request: Request) {
    finish(false);
    pending = request;
    if (events.signal.aborted) return finish(false);
    host.innerHTML = `<div class="unified-confirm-glass-card" role="document">
      <div class="unified-confirm-glass-title" id="workbench-dialog-title"></div>
      ${request.kind === 'prompt' ? '<input type="text" class="workbench-dialog-input" id="workbench-dialog-input" aria-labelledby="workbench-dialog-title" autocomplete="off" spellcheck="false">' : ''}
      <div class="unified-confirm-glass-actions">
        <button type="button" class="unified-btn unified-btn-accent" id="workbench-dialog-ok">确定</button>
        <button type="button" class="unified-btn" id="workbench-dialog-cancel">取消</button>
      </div></div>`;
    host.querySelector('#workbench-dialog-title')!.textContent = title;
    host.classList.remove('hidden');
    host.querySelector<HTMLElement>(request.kind === 'prompt' ? 'input' : '#workbench-dialog-cancel')?.focus();
  }

  host.addEventListener('click', event => {
    const id = (event.target as HTMLElement).id;
    if (id === 'workbench-dialog-ok' || id === 'workbench-dialog-cancel') finish(id === 'workbench-dialog-ok');
  }, {signal: events.signal});
  host.addEventListener('keydown', event => {
    if (!pending || event.isComposing) return;
    if (event.key !== 'Escape' && !(event.key === 'Enter' && (event.target as HTMLElement).id === 'workbench-dialog-input')) return;
    event.preventDefault();
    finish(event.key === 'Enter');
  }, {signal: events.signal});

  return {
    showWorkbenchPrompt: (title: string) => new Promise<string | null>(resolve => open(title, {kind:'prompt', resolve})),
    showWorkbenchConfirm: (title: string) => new Promise<boolean>(resolve => open(title, {kind:'confirm', resolve})),
    dispose() { events.abort(); finish(false); },
  };
}
