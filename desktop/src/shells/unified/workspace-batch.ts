import type { ProjectWorkerProgressSnapshot } from './project-worker-progress';

export function showWorkspaceBatch(el: HTMLDetailsElement, batch: ProjectWorkerProgressSnapshot | null, escape: (s: string) => string) {
  if (!batch) {
    el.hidden = true;
    el.removeAttribute('open');
    el.replaceChildren();
    return;
  }
  const first = el.hidden;
  el.hidden = false;
  if (first) el.open = batch.workspaces.length <= 3;
  const rows = batch.workspaces.slice(0, 32).map(row => `<li><span>${escape(row.projectId)}</span><span>${!row.attributionComplete ? '回执不完整' : `${row.state === 'returned' ? '已返回' : row.state === 'running' ? '执行中' : '等待启动'} · ${row.returned}/${row.started}`}</span></li>`);
  el.innerHTML = `<summary>工作区派发 · 已启动 ${batch.started}/${batch.total} · 已返回 ${batch.returned}/${batch.total}</summary><ul>${rows.join('')}</ul><small>${batch.workspaces.length > 32 ? "仅展示前 32 个工作区。" : ""}返回仅表示执行结束，验收结果另计。</small>`;
}
