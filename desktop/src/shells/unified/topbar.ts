import type { CurrentWorkOverviewPanel } from "./current-work-overview";
import type { ProposalItem } from "../../api/ws";
import { escapeHtml } from "../chat-state";

export interface HeaderNextStepAction {
  action: string;
  label: string;
  accent?: boolean;
}

export interface TopbarState {
  proposals: ProposalItem[];
  intentLabel: string;
  checkerLabel: string;
  projectLabel: string;
  contextLabel: string;
  sessionCount: number;
  headerCtas: HeaderNextStepAction[];
  currentWorkOverview?: CurrentWorkOverviewPanel;
  autoRecognition?: { enabled: boolean; pending: boolean; available: boolean; error: boolean };
  externalHandoffPendingCount?: number;
  externalHandoffPendingTitle?: string;
}

export type TopbarHandlers = {
  onSelectTool?: (tool: "now" | "docs" | "settings" | "music" | "shell-dev" | "runtime") => void;
  onAutoRecognition?: (action: "enable" | "revoke") => void;
  onNewChat?: () => void;
  onNewProject?: () => void;
  onNewThread?: () => void;
  onOpenSessions?: () => void;
  onOpenProposals?: () => void;
  onRequestCurrentWorkOverview?: () => void;
  onToggleCurrentWorkOverview?: () => void;
  onLoadMoreCurrentWorkOverview?: () => void;
  onHeaderAction?: (action: string) => void;
};

export function renderTopbar(
  container: HTMLElement,
  state: TopbarState,
  onOpenProposals: () => void,
  onNewSession?: () => void,
  onOpenSessions?: () => void,
  onNewProject?: () => void,
  onNewThread?: () => void,
  onHeaderAction?: (action: string) => void,
  onRequestCurrentWorkOverview?: () => void,
  onToggleCurrentWorkOverview?: () => void,
  onLoadMoreCurrentWorkOverview?: () => void,
  onSelectTool?: TopbarHandlers["onSelectTool"],
): void {
  renderTopbarV2(container, state, {
    onSelectTool,
    onNewChat: onNewSession,
    onNewProject,
    onNewThread,
    onOpenSessions,
    onOpenProposals,
    onRequestCurrentWorkOverview,
    onToggleCurrentWorkOverview,
    onLoadMoreCurrentWorkOverview,
    onHeaderAction,
  });
}

const DESTINATIONS = [
  ["docs", "书阁"],
  ["music", "听歌"],
  ["shell-dev", "进化空间"],
  ["settings", "设置"],
] as const;

const NAV_GLYPHS = {
  docs: '<path d="M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14M5 9l4 1m-4 3 4 1m6-4 4-1m-4 5 4-1"/>',
  music: '<path d="M9 17V6l12-3v11M9 10l12-3"/><ellipse cx="5.5" cy="18" rx="3.5" ry="2.8"/><ellipse cx="17.5" cy="15" rx="3.5" ry="2.8"/>',
  'shell-dev': '<path d="M6 17V7m0 8c0-6 12-2 12-8M6 2l3 3-3 3-3-3zM18 2l3 3-3 3-3-3zM6 16l3 3-3 3-3-3z"/>',
};

function renderTopbarShortcuts(handlers: TopbarHandlers): string {
  if (!handlers.onSelectTool) return "";
  return `<nav class="unified-topbar-shortcuts" aria-label="主导航">${DESTINATIONS.map(([id, label]) =>
    `<button type="button" class="unified-btn unified-btn-ghost unified-topbar-shortcut" id="unified-tool-${id}" ${id === "docs" ? `data-panel="docs"` : ""} title="${label}" aria-label="${label}">${id === "settings" ? `<svg class="unified-topbar-settings-icon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false"><path d="M9.7 2.8h4.6l.6 2.1a7.7 7.7 0 0 1 1.6.9l2.1-.6 2.3 4-1.5 1.5a7.2 7.2 0 0 1 0 1.8l1.5 1.5-2.3 4-2.1-.6a7.7 7.7 0 0 1-1.6.9l-.6 2.1H9.7l-.6-2.1a7.7 7.7 0 0 1-1.6-.9l-2.1.6-2.3-4 1.5-1.5a7.2 7.2 0 0 1 0-1.8l-1.5-1.5 2.3-4 2.1.6a7.7 7.7 0 0 1 1.6-.9l.6-2.1Z"/><circle cx="12" cy="11.6" r="3.1"/></svg><span class="unified-topbar-shortcut-label">${label}</span>` : `<svg class="star-nav-glyph" aria-hidden="true" width="19" height="19" viewBox="0 0 24 24">${NAV_GLYPHS[id]}</svg><span class="star-nav-text">${label}</span>`}</button>`
  ).join("")}</nav>`;
}

function bindTopbarHandlers(container: HTMLElement, handlers: TopbarHandlers): void {
  for (const [id] of DESTINATIONS) {
    container.querySelector<HTMLButtonElement>(`#unified-tool-${id}`)?.addEventListener("click", () => handlers.onSelectTool?.(id));
  }
  container.querySelector<HTMLButtonElement>("#unified-new-project")?.addEventListener("click", () => handlers.onNewProject?.());
  container.querySelector<HTMLButtonElement>("#unified-open-sessions")?.addEventListener("click", () => handlers.onOpenSessions?.());
  container.querySelector<HTMLButtonElement>("#unified-open-proposal")?.addEventListener("click", () => handlers.onOpenProposals?.());
  container.querySelector<HTMLButtonElement>("#unified-request-current-work")?.addEventListener("click", () => handlers.onToggleCurrentWorkOverview?.());
  container.querySelectorAll<HTMLButtonElement>(".unified-header-cta").forEach(button => {
    button.addEventListener("click", () => handlers.onHeaderAction?.(button.dataset.action || ""));
  });
}

/** Direct destinations stay visible; contextual and utility entries remain available without an overflow menu. */
export function renderTopbarV2(container: HTMLElement, state: TopbarState, handlers: TopbarHandlers): void {
  const proposal = state.proposals[0];
  const projectName = state.projectLabel
    ? `<span class="unified-topbar-project" title="${escapeHtml(state.projectLabel)}">${escapeHtml(state.projectLabel)}</span>`
    : "";
  const newProject = !state.projectLabel && handlers.onNewProject
    ? `<button type="button" class="unified-btn unified-btn-ghost" id="unified-new-project">新建项目</button>`
    : "";
  const leading = `<div class="unified-topbar-leading">${projectName}${renderTopbarShortcuts(handlers)}${newProject}</div>`;

  // Single-chat callers leave this callback unset; retaining the optional path does not add a session list.
  const sessionsButton = handlers.onOpenSessions && !state.headerCtas.length
    ? `<button type="button" class="unified-btn unified-btn-ghost" id="unified-open-sessions" title="最近会话">会话${state.sessionCount ? ` ${state.sessionCount}` : ""}</button>`
    : "";
  const overview = state.currentWorkOverview;
  const currentWorkCount = overview?.label.match(/(?:^|[\s·])([0-9]+)\s*$/)?.[1] ?? "";
  const currentWorkButton = overview?.visible
    ? `<div class="unified-topbar-current-work-wrap"><button type="button" class="unified-btn unified-btn-ghost unified-topbar-current-work" id="unified-request-current-work" aria-controls="unified-current-work-popover" aria-expanded="${overview.open ? "true" : "false"}" title="${escapeHtml(overview.label === '✦' ? '查看动态与停止管理' : overview.label)}" aria-label="${overview.label === '✦' ? '查看动态与停止管理' : escapeHtml(overview.label)}"><svg class="unified-topbar-current-work-icon" viewBox="0 0 24 24" width="19" height="19" aria-hidden="true" focusable="false"><path d="m12 2.8 2.7 5.48 6.05.88-4.38 4.27 1.03 6.03L12 16.61l-5.4 2.85 1.03-6.03L3.25 9.16l6.05-.88L12 2.8Z"/></svg>${currentWorkCount ? `<span class="unified-topbar-current-work-count" aria-hidden="true">${escapeHtml(currentWorkCount)}</span>` : ""}</button></div>`
    : "";
  const trailing = `<div class="unified-topbar-trailing">${currentWorkButton}${sessionsButton}</div>`;
  const restartCta = state.headerCtas.find(item => item.action === "restart_today");
  const visibleHeaderCtas = state.headerCtas.filter(item => item.action !== "restart_today");
  const headerCtaButton = (item: HeaderNextStepAction) => `<button type="button" class="unified-btn${item.accent ? " unified-btn-accent" : ""} unified-header-cta" data-action="${escapeHtml(item.action)}">${escapeHtml(item.label)}</button>`;
  const moreMenu = restartCta
    ? `<details class="unified-topbar-more"><summary class="unified-btn unified-btn-ghost" aria-label="更多操作">更多</summary><div class="unified-topbar-more-panel">${headerCtaButton(restartCta)}</div></details>`
    : "";
  const headerCtas = visibleHeaderCtas.length || moreMenu
    ? `<div class="unified-header-ctas">${visibleHeaderCtas.map(headerCtaButton).join("")}${moreMenu}</div>`
    : "";

  if (!overview?.visible && (proposal || (state.externalHandoffPendingCount ?? 0) > 0)) {
    const proposalLabel = proposal ? (proposal.summary || proposal.proposal_id) : `外部交接：${state.externalHandoffPendingTitle || "继续审核"}`;
    const pendingCount = state.proposals.length + (state.externalHandoffPendingCount ?? 0);
    const context = `<span class="unified-topbar-context-text">${pendingCount} 条待处理 · ${escapeHtml(proposalLabel)}</span><button type="button" class="unified-btn unified-btn-accent unified-topbar-proposal-btn" id="unified-open-proposal">去处理</button>`;
    container.innerHTML = `${leading}<div class="unified-topbar-context is-proposal">${context}</div>${trailing}`;
  } else {
    if (!state.projectLabel && !state.contextLabel && !state.headerCtas.length && !handlers.onSelectTool && !overview?.visible) {
      container.innerHTML = "";
      container.classList.add("is-empty-bar");
      return;
    }
    const context = state.contextLabel
      ? `<span class="unified-topbar-context-text" title="${escapeHtml(state.contextLabel)}">${escapeHtml(state.contextLabel)}</span>`
      : "";
    container.innerHTML = `${leading}<div class="unified-topbar-context${headerCtas ? " has-next-step" : ""}">${context}${headerCtas}</div>${trailing}`;
  }
  container.classList.remove("is-empty-bar");
  bindTopbarHandlers(container, handlers);
}
