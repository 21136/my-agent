import type { StopControlStateEvent } from '../../api/ws';

export function renderStopManager(topbarEl: HTMLElement, stopControlState: StopControlStateEvent | null,
  stopOpen: boolean | undefined, emergencyPending: boolean, emergencyMessage: string, escapeHtml: (text: string) => string): void {
    const counts = stopControlState
      ? `前台 ${stopControlState.foreground} · 后台 ${stopControlState.background}（含实验 ${stopControlState.experiments}） · 并行 ${stopControlState.parallel}`
      : "状态待确认";
    const idle = !!stopControlState && !stopControlState.stopping
      && stopControlState.foreground === 0 && stopControlState.background === 0
      && stopControlState.experiments === 0 && stopControlState.parallel === 0;
    const stopSummary = !stopControlState ? "状态待确认"
      : stopControlState.stopping ? `正在停止 · ${counts}`
      : idle ? (stopControlState.paused ? "当前空闲 · 实验已暂停" : "当前空闲")
      : `${stopControlState.paused ? "实验已暂停" : "运行中"} · ${counts}`;
    topbarEl.classList.remove("is-empty-bar");
    topbarEl.insertAdjacentHTML("beforeend", `<details class="stop-manager" id="stop-manager" ${stopOpen ? "open" : ""}>
      <summary class="stop-manager-trigger" aria-label="打开停止管理">停止管理 <span class="stop-manager-summary-state">${escapeHtml(stopControlState?.stopping ? "停止中" : stopControlState?.paused ? "实验暂停" : "")}</span></summary>
      <div class="stop-manager-panel" role="group" aria-label="停止管理操作">
        <p class="stop-manager-state" role="status" aria-live="polite">${escapeHtml(stopSummary)}</p>
        <div class="stop-manager-actions">
          <button type="button" data-stop-control="all">全局停止</button>
          <button type="button" data-stop-control="${stopControlState?.paused ? "resume" : "pause"}">${stopControlState?.paused ? "恢复实验" : "暂停实验"}</button>
          <button type="button" data-stop-control="experiment">停止后台实验</button>
          ${window.myAgentDesktop?.emergencyStopAgent ? `<button type="button" data-stop-control="emergency" ${emergencyPending ? "disabled" : ""}>紧急停止</button>` : ""}
          ${window.myAgentDesktop?.resumeAgent && !stopControlState ? `<button type="button" data-stop-control="restart" ${emergencyPending ? "disabled" : ""}>恢复服务</button>` : ""}
          <button type="button" data-stop-control="status">刷新状态</button>
        </div>
        <p class="stop-manager-note">全局停止覆盖当前服务的所有连接。暂停实验会持续到手动恢复。${escapeHtml(emergencyMessage)}</p>
      </div>
    </details>`);
}
