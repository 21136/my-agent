import type { ProjectWorkerProgressSnapshot } from './project-worker-progress';

const STATE_LABELS = {
  queued: "等待启动", running: "执行中", returned: "已返回", unknown: "归属未确认",
} as const;

function renderNode(row: ProjectWorkerProgressSnapshot["workspaces"][number], index: number, openId: string, escape: (s: string) => string): string {
  const id = `workspace-orbit-detail-${index}`;
  const expanded = openId === row.projectId;
  const label = row.attributionComplete ? STATE_LABELS[row.state] : "回执不完整";
  return `<div class="workspace-orbit-node-wrap" data-workspace-state="${row.attributionComplete ? row.state : "unknown"}">
    <button type="button" class="workspace-orbit-node" data-workspace-orbit-node="${escape(row.projectId)}" aria-expanded="${expanded}" aria-controls="${id}">
      <span class="workspace-orbit-node-star" aria-hidden="true">✦</span><strong>${escape(row.projectId)}</strong><span class="workspace-orbit-node-state">${label}</span>
    </button>
    <div class="workspace-orbit-detail" id="${id}"${expanded ? "" : " hidden"}><strong>${escape(row.projectId)}</strong><dl><div><dt>状态</dt><dd>${label}</dd></div><div><dt>已启动 / 已返回</dt><dd>${row.started} / ${row.returned}</dd></div><div><dt>归属回执</dt><dd>${row.attributionComplete ? "完整" : "不完整"}</dd></div><div><dt>验收</dt><dd>未提供</dd></div></dl></div>
  </div>`;
}

export function showWorkspaceBatch(el: HTMLDetailsElement, batch: ProjectWorkerProgressSnapshot | null, escape: (s: string) => string) {
  if (!el.dataset.workspaceOrbitBound) {
    el.dataset.workspaceOrbitBound = "1";
    el.addEventListener("click", event => {
      if (!(event.target instanceof Element)) return;
      const button = event.target.closest<HTMLButtonElement>("[data-workspace-orbit-node]");
      const projectId = button?.dataset.workspaceOrbitNode;
      if (!button || !projectId) return;
      const wasOpen = button.getAttribute("aria-expanded") === "true";
      el.dataset.workspaceOrbitOpen = wasOpen ? "" : projectId;
      el.querySelectorAll<HTMLButtonElement>("[data-workspace-orbit-node]").forEach(node => {
        const open = !wasOpen && node.dataset.workspaceOrbitNode === projectId;
        node.setAttribute("aria-expanded", String(open));
        const panelId = node.getAttribute("aria-controls");
        if (panelId) {
          const panel = el.querySelector<HTMLElement>(`#${CSS.escape(panelId)}`);
          if (panel) panel.hidden = !open;
        }
      });
    });
  }
  if (!batch) {
    el.hidden = true;
    el.removeAttribute('open');
    el.dataset.workspaceOrbitOpen = "";
    el.replaceChildren();
    return;
  }
  const first = el.hidden;
  el.hidden = false;
  if (first) el.open = batch.workspaces.length <= 3;
  const openId = el.dataset.workspaceOrbitOpen || "";
  const nodes = batch.workspaces.slice(0, 32).map((row, index) => renderNode(row, index, openId, escape));
  el.innerHTML = `<summary class="workspace-orbit-summary">工作区派发 · 已启动 ${batch.started}/${batch.total} · 已返回 ${batch.returned}/${batch.total}</summary><div class="workspace-orbit-map" role="list" aria-label="工作区队列星图">${nodes.map(node => `<div role="listitem">${node}</div>`).join("") || `<p class="workspace-orbit-empty">当前没有可显示的工作区节点。</p>`}</div><small class="workspace-orbit-note">${batch.workspaces.length > 32 ? "仅展示前 32 个工作区。" : ""}返回仅表示执行结束，验收结果另计。</small>`;
}
