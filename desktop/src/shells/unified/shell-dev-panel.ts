function esc(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/** Product dual-lane: status + peer CTAs by default; git fields under details. */
export function renderShellDevPanel(mainUrl: string, previewUrl: string): string {
  bindDraftReportEntry();
  const main = esc(mainUrl.trim() || "http://127.0.0.1:5173/");
  const preview = esc(previewUrl.trim() || "http://127.0.0.1:5174/");
  return `<div class="shell-dev-page shell-dev-evolution-space" data-dual-lane-panel data-space-phase="loading">
    <nav class="shell-dev-space-nav" aria-label="进化空间导航">
      <h1 class="sr-only" id="shell-dev-page-heading">进化空间</h1><span class="shell-dev-space-kicker">当前会话 · 实验进度</span>
      <div class="shell-dev-space-nav-actions">
        <button type="button" class="unified-btn" data-shell-dev-refresh-status title="刷新状态">刷新</button>
        <button type="button" class="unified-btn unified-btn-accent dual-lane-back-chat" data-shell-dev-back-chat title="standalone 时返回聊天">回到对话</button>
      </div>
    </nav>
    <ol class="shell-dev-flow-key" aria-label="进化空间工作流">
      <li><strong>实验会话</strong><span>在隔离实验树工作</span></li>
      <li><strong>预览</strong><span>只查看运行效果，不代表合入</span></li>
      <li><strong>合入稳定</strong><span>按检查与确认流程集成源码</span></li>
    </ol>

    <section class="shell-dev-space-core" aria-label="进化空间阶段与轨道">
      <div class="shell-dev-space-orbit shell-dev-space-orbit--outer" aria-hidden="true"></div>
      <div class="shell-dev-space-orbit shell-dev-space-orbit--inner" aria-hidden="true"></div>
      <span class="shell-dev-space-star" aria-hidden="true">✦</span>
      <div class="shell-dev-space-phase-wrap">
        <img data-space-portrait width="54" height="54" alt="" /><span>当前阶段</span><strong data-space-phase-label>读取中…</strong>
      </div>
      <button type="button" class="unified-btn shell-dev-space-chat-review" data-space-chat-review>回到当前对话审阅</button>
      <ol class="shell-dev-space-milestones" data-space-milestones aria-label="真实进度里程碑"></ol>
    </section>

    <section class="shell-dev-orbit-map" aria-label="稳定区与实验区" data-shell-dev-dual-status>
      <article class="dual-lane-card shell-dev-orbit-node" data-lane="stable">
        <header class="dual-lane-card-head shell-dev-orbit-node-head">
          <span class="shell-dev-orbit-node-symbol" aria-hidden="true">◉</span>
          <div><h2>稳定区</h2><p class="dual-lane-status" data-shell-dev-stable-status>读取中…</p></div>
        </header>
        <button type="button" class="unified-btn dual-lane-peer-cta" data-shell-dev-sync-stable title="把当前稳定版同步进实验区">同步到实验</button>
        <details class="dual-lane-details shell-dev-tech-details" data-shell-dev-stable-details>
          <summary>技术细节</summary>
          <dl class="dual-lane-card-grid">
            <div><dt>分支</dt><dd data-shell-dev-stable-branch>?</dd></div>
            <div><dt>HEAD</dt><dd data-shell-dev-stable-head>?</dd></div>
            <div><dt>未提交项</dt><dd data-shell-dev-stable-dirty>?</dd></div>
            <div><dt>领先实验</dt><dd data-shell-dev-stable-ahead>?</dd></div>
            <div class="dual-lane-card-wide"><dt>地址</dt><dd data-shell-dev-main-url>${main}</dd></div>
          </dl>
          <pre class="shell-dev-file-list" data-shell-dev-stable-files aria-label="稳定区文件列表"></pre>
          <button type="button" class="unified-btn shell-dev-restore-snapshot" data-shell-dev-restore-snapshot hidden>恢复快照</button>
        </details>
      </article>

      <div class="shell-dev-orbit-connector" aria-hidden="true"><span>同步</span></div>

      <article class="dual-lane-card shell-dev-orbit-node" data-lane="sandbox">
        <header class="dual-lane-card-head shell-dev-orbit-node-head">
          <span class="shell-dev-orbit-node-symbol" aria-hidden="true">✧</span>
          <div><h2>实验区</h2><p class="dual-lane-status" data-shell-dev-sandbox-status>读取中…</p></div>
        </header>
        <div class="shell-dev-draft-report-entry">
          <button type="button" class="unified-btn dual-lane-peer-cta" data-evolution-draft-open-report title="仅专属源码副本窗口可用；只读查看最近报告">查看最近副本改造报告</button>
          <p role="status" aria-live="polite" data-evolution-draft-report-status>源码副本模式：可查看最近报告；想检查或预览时，直接在专属对话里说一声。采用或撤回前会先核对改动并请你确认，不用编号。</p>
        </div>
        <div class="shell-dev-auto-entry">
          <div class="shell-dev-auto-entry-copy"><span class="shell-dev-auto-entry-kicker">首要操作 · 受保护的独立窗口</span><strong>启动自动改造</strong><span>选「源码副本」从当前源码开始，无需 Docker。这里可以查看最近报告；需要检查或预览时，回到专属对话直接说你的想法即可，不用编号。采用或撤回前会先核对改动并请你确认。</span></div>
          <button type="button" class="unified-btn unified-btn-accent dual-lane-peer-cta shell-dev-auto-launch" data-self-evolution-auto-launch disabled title="正在检查 Windows 稳定开发主窗口及启动授权条件">检查启动条件…</button>
          <p class="shell-dev-auto-availability" role="status" aria-live="polite" aria-atomic="true" data-self-evolution-auto-feedback>正在核对启动条件…</p>
        </div>
        <button type="button" class="unified-btn unified-btn-accent dual-lane-peer-cta" data-shell-dev-sandbox-session title="仍用当前连接。新会话只能写实验树，改坏也不会弄断这次聊天">开实验会话</button>
        <button type="button" class="unified-btn dual-lane-peer-cta" data-shell-dev-restart-sandbox title="关掉实验 sidecar 再拉起，让刚改的 agent-core 生效">重载实验运行时</button>
        <button type="button" class="unified-btn dual-lane-peer-cta" data-shell-dev-one-click title="先检查合入状态，再走项目真实合入；取消不会改代码">合入稳定</button>
        <p class="shell-dev-dual-blockers" role="status" aria-live="polite" data-shell-dev-dual-blockers hidden></p>
        <details class="dual-lane-details shell-dev-tech-details" data-shell-dev-sandbox-details>
          <summary>技术细节</summary>
          <dl class="dual-lane-card-grid">
            <div><dt>分支</dt><dd data-shell-dev-sandbox-branch>?</dd></div>
            <div><dt>HEAD</dt><dd data-shell-dev-sandbox-head>?</dd></div>
            <div><dt>未提交项</dt><dd data-shell-dev-sandbox-dirty>?</dd></div>
            <div><dt>领先稳定</dt><dd data-shell-dev-commits-ahead>?</dd></div>
            <div class="dual-lane-card-wide"><dt>地址</dt><dd data-shell-dev-url>${preview}</dd></div>
          </dl>
          <pre class="shell-dev-file-list" data-shell-dev-sandbox-files aria-label="实验区文件列表"></pre>
          <pre class="shell-dev-file-list shell-dev-experiment-history" data-space-history aria-label="最近实验提交"></pre>
        </details>
      </article>
    </section>

    <p class="shell-dev-sync-hint" role="status" aria-live="polite" data-shell-dev-sync-hint>正在读取状态…</p>
    <p class="shell-dev-feedback" role="status" aria-live="polite" data-shell-dev-feedback></p>

    <section class="dual-lane-preview shell-dev-preview-space" aria-label="预览轨道">
      <div class="dual-lane-preview-heading">
        <strong>预览（仅运行效果，不等于源码合入）</strong>
        <div class="shell-dev-actions shell-dev-actions-primary" role="group" aria-label="预览操作">
          <button type="button" class="unified-btn" data-shell-dev-reload>重新加载</button>
          <details class="shell-dev-preview-more">
            <summary>更多</summary>
            <div class="shell-dev-preview-more-menu" role="group">
              <button type="button" class="unified-btn" data-shell-dev-popout>独立窗口</button>
              <button type="button" class="unified-btn" data-shell-dev-promote title="仅临时切换主窗口 URL，不等于源码合入">临时切主壳</button>
              <button type="button" class="unified-btn" data-shell-dev-reset-main>主壳回稳定</button>
            </div>
          </details>
        </div>
      </div>
      <div class="shell-dev-web-slot" data-shell-dev-web-slot aria-label="Desktop Vite preview"></div>
    </section>

    <details class="shell-dev-help shell-dev-notes" data-shell-dev-help>
      <summary>工作流与使用说明</summary>
      <p>开实验会话只写实验树；同步到实验把稳定版送入实验区；合入稳定仍按项目流程执行。临时切主壳只改预览地址，不等于源码合入。</p>
    </details>
    <details class="shell-dev-diagnostics" data-shell-dev-diagnostics>
      <summary>技术诊断（默认收起）</summary>
      <section class="shell-dev-evolution" aria-label="当前会话演化状态">
        <div class="shell-dev-evolution-heading">
          <strong>固定测试 Host 演化</strong>
          <span role="status" aria-live="polite" data-evolution-status>未查询</span>
        </div>
        <div class="shell-dev-evolution-actions">
          <button type="button" class="unified-btn" data-evolution-begin>开始演化</button>
          <button type="button" class="unified-btn" data-evolution-inspect>查看状态</button>
          <button type="button" class="unified-btn" data-evolution-stop disabled>停止候选</button>
        </div>
        <p class="shell-dev-evolution-checks" data-evolution-checks></p>
      </section>
      <div class="shell-dev-actions shell-dev-actions-advanced-inline">
        <button type="button" class="unified-btn" data-shell-dev-adopt-status>检查合入状态</button>
        <button type="button" class="unified-btn" data-shell-dev-managed-review>只读源码审查</button>
      </div>
      <details class="shell-dev-section" aria-label="只读源码审查面板" data-managed-review-panel>
        <summary>只读源码审查面板</summary>
        <div data-managed-review-browser aria-live="polite" class="shell-dev-scroll-pane"></div>
        <pre data-managed-review-output hidden aria-live="polite" class="shell-dev-scroll-pane shell-dev-pre"></pre>
      </details>
      <details class="shell-dev-section" aria-label="源码范围选择">
        <summary>源码范围选择</summary>
        <p class="shell-dev-section-note">所选范围只生成提案，不执行合入。归属声明不等于来源证明；稳定区现有修改默认保留。</p>
        <div data-managed-source-selection aria-live="polite" class="shell-dev-scroll-pane"></div>
      </details>
    </details>
  </div>`;
}

let draftReportClickBound = false;
function bindDraftReportEntry(): void {
  if (draftReportClickBound || typeof document === "undefined") return;
  draftReportClickBound = true;
  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const button = target.closest<HTMLButtonElement>("[data-evolution-draft-open-report]");
    if (!button || button.disabled) return;
    const status = button.parentElement?.querySelector<HTMLElement>("[data-evolution-draft-report-status]");
    const api = (window as unknown as { myAgentDesktop?: { openLatestEvolutionDraftReport?: () => Promise<{ ok: boolean; message?: string }> } }).myAgentDesktop;
    if (!api?.openLatestEvolutionDraftReport) {
      if (status) status.textContent = "此桌面版本未提供源码副本报告窗口。";
      return;
    }
    button.disabled = true;
    if (status) status.textContent = "正在安全读取最近报告…";
    void api.openLatestEvolutionDraftReport().then(result => {
      if (status) status.textContent = result.ok ? "报告已在独立只读窗口打开。操作仍须回到专属对话确认。" : (result.message || "报告暂不可用。请确认当前为专属源码副本模式。");
    }).catch(() => { if (status) status.textContent = "无法打开报告；未对副本执行操作。"; })
      .finally(() => { button.disabled = false; });
  });
}

export type SelfEvolutionAutoLaunchResult =
  | { ok: true; reused: boolean }
  | { ok: false; message: string };

export interface SelfEvolutionAutoLaunchApi {
  launchSelfEvolutionAuto?: () => Promise<SelfEvolutionAutoLaunchResult>;
  launchSelfEvolutionAutoAvailable?: () => Promise<boolean>;
}

/** Bind the optional one-click bridge; unavailable or older shells keep it hidden. */
export async function bindSelfEvolutionAutoLaunch(
  button: HTMLButtonElement,
  api: SelfEvolutionAutoLaunchApi | undefined,
  feedback: (message: string, tone: "ok" | "error" | "busy") => void,
  status?: HTMLElement,
): Promise<void> {
  button.hidden = false;
  button.disabled = true;
  const launch = api?.launchSelfEvolutionAuto;
  if (!launch) {
    if (status) { status.textContent = "当前桌面未提供自动改造桥接；请在受支持的 Windows 稳定开发主窗口中使用。"; status.dataset.tone = "unavailable"; }
    button.textContent = "当前环境不可用";
    return;
  }
  try {
    if (api?.launchSelfEvolutionAutoAvailable && !(await api.launchSelfEvolutionAutoAvailable())) {
      if (status) { status.textContent = "当前运行环境未通过启动检查。此入口仅在可信的 Windows 未打包稳定开发主窗口可用；固定测试、自动改造子进程、实验区壳或特殊实验模式会被拒绝。"; status.dataset.tone = "unavailable"; }
      button.title = "启动环境或可信窗口检查未通过；请从稳定开发主窗口打开进化空间。";
      button.textContent = "当前环境不可用";
      return;
    }
  } catch {
    if (status) { status.textContent = "无法读取桌面启动授权状态；为避免误启动，入口已禁用。"; status.dataset.tone = "unavailable"; }
    button.title = "启动授权状态读取失败。";
    button.textContent = "无法核实启动条件";
    return;
  }
  button.disabled = false;
  button.textContent = "启动自动改造";
  if (status) { status.textContent = "启动条件已通过；点击后仍会执行实验区准备与启动检查。"; status.dataset.tone = "ready"; }
  const label = button.textContent || "启动自动改造";
  const report = (message: string, tone: "ok" | "error" | "busy") => {
    if (status) {
      status.textContent = message;
      status.dataset.tone = tone;
      status.classList.toggle("is-ok", tone === "ok");
      status.classList.toggle("is-error", tone === "error");
      status.classList.toggle("is-busy", tone === "busy");
    }
    feedback(message, tone);
  };
  let pending = false;
  button.addEventListener("click", () => {
    if (pending || button.disabled) return;
    pending = true;
    button.disabled = true;
    button.textContent = "启动中…";
    report("正在启动自动改造…", "busy");
    void (async () => {
      try {
        const result = await launch.call(api);
        if (!result.ok) {
          report(result.message?.trim() || "自动改造未能启动，请检查当前环境后重试。", "error");
        } else {
          report(result.reused ? "已打开正在运行的自动改造窗口，请在该窗口继续。" : "自动改造窗口已就绪，请在该窗口输入任务。", "ok");
        }
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error);
        report("启动自动改造失败：" + (detail || "桌面桥接调用异常"), "error");
      } finally {
        pending = false;
        button.disabled = false;
        button.textContent = label;
      }
    })();
  });
}
