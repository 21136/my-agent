import { runSnippet } from './snippet-runtime';
import './snippet-ui.css';

type SnippetLanguage = 'python' | 'javascript' | 'html' | 'css';
type SnippetStatus = 'running' | 'ok' | 'error';
type ActiveRun = { stop: () => void; panel: HTMLElement };

function normalizeLanguage(value: string): SnippetLanguage | null {
  switch (value.trim().toLowerCase()) {
    case 'python': case 'py': return 'python';
    case 'javascript': case 'js': return 'javascript';
    case 'html': return 'html';
    case 'css': return 'css';
    default: return null;
  }
}

function button(doc: Document, label: string, action: string, className = ''): HTMLButtonElement {
  const element = doc.createElement('button');
  element.type = 'button';
  element.className = `snippet-action ${className}`.trim();
  element.dataset.snippetAction = action;
  element.textContent = label;
  return element;
}

/** Adds explicitly-confirmed, local snippet controls to rendered chat code blocks. */
export function bindSnippetUI(chat: HTMLElement, repair: (prompt: string) => boolean): () => void {
  const doc = chat.ownerDocument;
  const active = new Set<ActiveRun>();
  let disposed = false;

  const stopRun = (run: ActiveRun) => {
    if (!active.delete(run)) return;
    try { run.stop(); } catch { /* Runtime teardown is best-effort. */ }
    const stop = run.panel.querySelector<HTMLButtonElement>('[data-snippet-action="stop"]');
    if (stop) stop.disabled = true;
    run.panel.dataset.status = 'stopped';
    run.panel.querySelector('.snippet-status')!.textContent = '已停止';
  };

  const renderStatus = (panel: HTMLElement, status: SnippetStatus, output: string) => {
    if (!panel.isConnected || disposed) return;
    panel.dataset.status = status;
    panel.querySelector<HTMLElement>('.snippet-status')!.textContent = status === 'running' ? '运行中' : status === 'ok' ? '已完成' : '出错';
    panel.querySelector<HTMLElement>('.snippet-output')!.textContent = output;
    panel.querySelector<HTMLButtonElement>('[data-snippet-action="repair"]')!.hidden = status !== 'error';
  };

  const onClick = (event: MouseEvent) => {
    if (!(event.target instanceof Element)) return;
    const actionButton = event.target.closest<HTMLButtonElement>('[data-snippet-action]');
    if (!actionButton || !chat.contains(actionButton)) return;
    const action = actionButton.dataset.snippetAction;
    const panel = actionButton.closest<HTMLElement>('.snippet-result');
    if (action === 'artifact' || action === 'plot') {
      const kind = actionButton.dataset.snippetLanguage!;
      const source = action === 'plot' ? panel?.querySelector('img')?.src.split(',')[1] : actionButton.closest('.msg-code')?.querySelector(':scope > pre')?.textContent;
      const api = doc.defaultView?.myAgentDesktop?.openArtifact;
      if (!api || !source) { actionButton.textContent = '请重启桌面端后预览'; return; }
      if (kind !== 'png' && !doc.defaultView?.confirm('在独立窗口运行此片段？会执行页面脚本，不提供桌面接口或外部资源。')) return;
      actionButton.disabled = true;
      void api(kind, source).catch(error => { actionButton.textContent = '预览失败 · 重试'; actionButton.title = String(error); })
        .finally(() => { actionButton.disabled = false; });
      return;
    }
    if (action === 'run') {
      const block = actionButton.closest<HTMLElement>('.msg-code');
      const pre = block?.querySelector<HTMLElement>(':scope > pre');
      const language = normalizeLanguage(actionButton.dataset.snippetLanguage || '');
      if (!block || !pre || !language) return;
      const source = pre.textContent ?? '';
      const note = language === 'html' || language === 'css'
        ? '静态预览（HTML/CSS，不执行脚本）' : '离线临时运行，最长 10 秒';
      if (!doc.defaultView?.confirm(`确认运行此代码？\n\n${note}。代码不会自动运行。`)) return;
      for (const run of [...active]) stopRun(run);
      block.querySelector('.snippet-result')?.remove();
      const result = doc.createElement('section');
      result.className = 'snippet-result';
      result.setAttribute('aria-label', '代码运行结果');
      const toolbar = doc.createElement('div'); toolbar.className = 'snippet-toolbar';
      const status = doc.createElement('span'); status.className = 'snippet-status'; status.textContent = '准备中'; status.setAttribute('role', 'status');
      const stop = button(doc, '停止', 'stop');
      const rerun = button(doc, '重跑', 'rerun'); rerun.dataset.snippetLanguage = language;
      const copy = button(doc, '复制结果', 'copy');
      const fix = button(doc, '错误填入修复草稿', 'repair'); fix.hidden = true;
      const close = button(doc, '关闭', 'close');
      toolbar.append(status, stop, rerun, copy, fix, close);
      const host = doc.createElement('div'); host.className = 'snippet-host'; host.setAttribute('aria-label', '代码预览区域');
      const output = doc.createElement('pre'); output.className = 'snippet-output'; output.textContent = '';
      const details = doc.createElement('details'); details.open = true;
      const summary = doc.createElement('summary'); summary.textContent = '运行结果';
      details.append(summary, host, output);
      result.append(toolbar, details); block.append(result);
      let runtimeStop: (() => void) | null = null;
      const runRecord: ActiveRun = { stop: () => { runtimeStop?.(); }, panel: result };
      active.add(runRecord);
      try {
        runtimeStop = runSnippet(language, source, host, (nextStatus, text) => {
          renderStatus(result, nextStatus, text);
          if (nextStatus !== 'running') { active.delete(runRecord); stop.disabled = true; }
        });
        const plot = button(doc, '放大图表', 'plot'); plot.dataset.snippetLanguage = 'png';
        host.addEventListener('plot-ready', () => toolbar.insertBefore(plot, close));
      } catch (error) {
        renderStatus(result, 'error', error instanceof Error ? error.message : String(error));
        active.delete(runRecord); stop.disabled = true;
      }
      return;
    }
    if (!panel) return;
    if (action === 'stop') {
      const run = [...active].find(item => item.panel === panel);
      if (run) stopRun(run);
    } else if (action === 'rerun') {
      const runButton = panel.closest('.msg-code')?.querySelector<HTMLButtonElement>('.snippet-run');
      runButton?.click();
    } else if (action === 'copy') {
      const clipboard = doc.defaultView?.navigator.clipboard;
      if (!clipboard) { actionButton.textContent = '请手动复制'; return; }
      void clipboard.writeText(panel.querySelector('.snippet-output')?.textContent ?? '').then(
        () => { actionButton.textContent = '已复制'; },
        () => { actionButton.textContent = '请手动复制'; },
      );
    } else if (action === 'repair') {
      const code = panel.closest('.msg-code')?.querySelector('pre')?.textContent ?? '';
      const output = panel.querySelector('.snippet-output')?.textContent ?? '';
      const added = repair(`请修复以下 ${panel.querySelector<HTMLButtonElement>('[data-snippet-action="rerun"]')?.dataset.snippetLanguage ?? ''} 代码。\n\n代码：\n${code}\n\n错误输出：\n${output}`);
      actionButton.textContent = added ? '已填入草稿' : '输入框暂不可用';
    } else if (action === 'close') {
      const run = [...active].find(item => item.panel === panel);
      if (run) stopRun(run);
      panel.remove();
    }
  };
  chat.addEventListener('click', onClick);
  const observer = new MutationObserver(() => {
    for (const run of [...active]) if (!run.panel.isConnected) stopRun(run);
  });
  observer.observe(chat, { childList: true, subtree: true });

  return () => {
    if (disposed) return;
    disposed = true;
    chat.removeEventListener('click', onClick);
    observer.disconnect();
    for (const run of [...active]) stopRun(run);
  };
}
