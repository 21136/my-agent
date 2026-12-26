type AdoptResult = { ok: boolean; message: string; detail?: string; steps?: string[]; merged?: boolean; synced?: boolean; recoveryStash?: string };
type SyncResult = {
  ok: boolean; message: string; detail?: string; synced?: boolean;
  beforeStableHead?: string; beforeSandboxHead?: string; afterSandboxHead?: string;
  needsTheirsConfirm?: boolean; blockers?: string[];
};
type AdoptionDesktopApi = {
  mergeSandboxIntoStable?: () => Promise<AdoptResult>;
  getSandboxAdoptStatus?: () => Promise<Record<string, unknown>>;
  syncSandboxWorktree?: (options?: { allowTheirsMerge?: boolean; workingSnapshot?: boolean; restoreSnapshot?: boolean }) => Promise<SyncResult>;
};

export function shortHead(value: unknown): string {
  const text = typeof value === "string" ? value.trim() : "";
  return text ? text.slice(0, 7) : "—";
}

export function countList(value: unknown): number {
  return Array.isArray(value) ? value.length : 0;
}

function syncIssues(status: Record<string, unknown>): string[] {
  const issues = Array.isArray(status.syncBlockers) ? status.syncBlockers.map(String) : [];
  if (status.workingSnapshotAvailable !== true) return issues.map(line => line.startsWith("实验分支比稳定版多 ")
    ? "两个版本都有独立提交，无法直接同步。请先审阅实验提交，不会自动覆盖。" : line);
  return issues.filter(line => !line.startsWith("稳定区未提交的改动尚未同步") && !line.startsWith("实验区有未提交 product 改动"));
}

function summarizeBlocker(line: string, stable: number, sandbox: number): string {
  if (line.startsWith("实验区有未提交 product 改动")) return `实验区有 ${sandbox} 项未提交改动，请展开实验详情核对。`;
  if (line.startsWith("稳定区未提交的改动尚未同步")) return `稳定区有 ${stable} 项未提交改动，请展开稳定详情核对。`;
  return line.trim();
}

/** Pure formatter for product dual-lane cards (status line + details). */
export function formatDualLaneStrip(status: Record<string, unknown> | undefined): {
  stableHead: string; sandboxHead: string; stableBranch: string; sandboxBranch: string;
  commitsAhead: string; stableAhead: string;
  sandboxDirty: string; stableDirty: string; hint: string; blockers: string; showBlockers: boolean;
  stableStatus: string; sandboxStatus: string;
  stableTone: "ok" | "warn" | "blocked" | ""; sandboxTone: "ok" | "warn" | "blocked" | "";
  openDetails: boolean;
} {
  if (!status || status.ok === false || !status.stableHead || !status.sandboxHead) {
    return {
      stableHead: "—", sandboxHead: "—", stableBranch: "—", sandboxBranch: "—",
      commitsAhead: "—", stableAhead: "—",
      sandboxDirty: "—", stableDirty: "—",
      hint: String(status?.message || (status?.fatalBlockers as string[] | undefined)?.[0] || "暂时无法读取两个版本，请检查实验环境后刷新。"),
      blockers: "", showBlockers: false,
      stableStatus: "未连接", sandboxStatus: "未连接",
      stableTone: "blocked", sandboxTone: "blocked",
      openDetails: false,
    };
  }
  const branch = (value: unknown) => {
    const text = typeof value === "string" ? value.trim() : "";
    return text || "—";
  };
  const commitsAheadNum = status.commitsAhead == null ? NaN : Number(status.commitsAhead);
  const stableAheadNum = status.stableAheadOfSandbox == null ? NaN : Number(status.stableAheadOfSandbox);
  const commitsAhead = status.commitsAhead == null ? "未知" : String(status.commitsAhead);
  const stableAhead = status.stableAheadOfSandbox == null ? "未知" : String(status.stableAheadOfSandbox);
  const sandboxDirtyCount = countList(status.sandboxDirtyProduct);
  const stableDirtyCount = countList(status.stableDirtyProduct);
  const sandboxDirty = String(sandboxDirtyCount);
  const stableDirty = String(stableDirtyCount);
  const syncBlockers = syncIssues(status);
  const fatalBlockers = Array.isArray(status.fatalBlockers) ? status.fatalBlockers.map(String) : [];
  // Prefer sync-oriented blockers for the cards; also surface fatal adopt blockers that are not the benign "nothing to merge".
  const adoptNoise = new Set(["没有待合入的实验改动。"]);
  const usefulFatal = fatalBlockers.filter((b) => !adoptNoise.has(b));
  const blockers = [...syncBlockers, ...usefulFatal.filter((b) => !syncBlockers.includes(b))];
  const stableHead = shortHead(status.stableHead);
  const sandboxHead = shortHead(status.sandboxHead);
  const aligned = stableDirtyCount === 0 && !blockers.length
    && sandboxDirtyCount === 0
    && !(status.needsSandboxSync === true && stableAheadNum > 0)
    && !(commitsAheadNum > 0);

  let stableStatus = `已对齐 · ${stableHead}`;
  let sandboxStatus = `已对齐 · ${sandboxHead}`;
  let stableTone: "ok" | "warn" | "blocked" | "" = "ok";
  let sandboxTone: "ok" | "warn" | "blocked" | "" = "ok";
  let hint = "已对齐。可开实验会话，让助手改实验版。";

  if (status.needsSandboxSync === true && stableAheadNum > 0) {
    stableStatus = `领先实验 ${stableAheadNum} · ${stableHead}`;
    sandboxStatus = `落后稳定 ${stableAheadNum} · ${sandboxHead}`;
    stableTone = "warn";
    sandboxTone = "warn";
    hint = `稳定领先 ${stableAheadNum}，可同步到实验。`;
  } else if (commitsAheadNum > 0) {
    stableStatus = `可合入 · ${stableHead}`;
    sandboxStatus = `领先稳定 ${commitsAheadNum} · ${sandboxHead}`;
    stableTone = "warn";
    sandboxTone = "warn";
    hint = `实验领先 ${commitsAheadNum}，可合入。`;
  }

  if (stableDirtyCount > 0) {
    if (!stableAheadNum && !commitsAheadNum) {
      hint = "提交号相同，稳定区仍有未提交文件。";
      sandboxStatus = `同一提交 · ${sandboxHead}`;
      sandboxTone = "warn";
    }
    stableStatus = `有未提交 ${stableDirtyCount} · ${stableHead}`;
    stableTone = "warn";
  }
  if (sandboxDirtyCount > 0) {
    sandboxStatus = `有未提交 ${sandboxDirtyCount} · ${sandboxHead}`;
    sandboxTone = "warn";
    if (!(status.needsSandboxSync === true && stableAheadNum > 0) && !(commitsAheadNum > 0)) {
      hint = `实验有 ${sandboxDirtyCount} 个未提交；展开详情可核对文件。`;
    }
  }

  if (blockers.length) {
    hint = `稳定区 ${stableDirtyCount} 项未提交 · 实验区 ${sandboxDirtyCount} 项未提交`;
    if (syncBlockers.length) sandboxTone = "blocked";
    if (usefulFatal.length) sandboxTone = "blocked";
  } else if (aligned) {
    hint = "已对齐。可开实验会话，让助手改实验版。";
    stableStatus = `已对齐 · ${stableHead}`;
    sandboxStatus = `已对齐 · ${sandboxHead}`;
    stableTone = "ok";
    sandboxTone = "ok";
  }

  if (status.workingSnapshotAvailable === true && !blockers.length) {
    hint = "可同步稳定区的未提交产品文件。保留实验改动，遇到冲突停止。" + (stableAheadNum > 0 ? `另有 ${stableAheadNum} 个稳定提交不在本次快照内。` : "");
  }
  const openDetails = false;

  return {
    stableHead,
    sandboxHead,
    stableBranch: branch(status.currentBranch),
    sandboxBranch: branch(status.sandboxBranch),
    commitsAhead,
    stableAhead,
    sandboxDirty,
    stableDirty,
    hint,
    blockers: [...new Set(blockers.map(line => summarizeBlocker(line, stableDirtyCount, sandboxDirtyCount)).filter(Boolean))].join("\n"),
    showBlockers: blockers.length > 0,
    stableStatus,
    sandboxStatus,
    stableTone,
    sandboxTone,
    openDetails,
  };
}

/** Keep view orchestration separate from the main-process authorization boundary. */
export function createShellDevAdoptionController(
  api: AdoptionDesktopApi | undefined,
  feedback: (text: string, tone?: "ok" | "error" | "busy") => void,
  setBusy: (busy: boolean) => void,
  onStatus?: (status: Record<string, unknown> | undefined) => void,
) {
  let busy = false;

  function formatResult(result: AdoptResult): string {
    return [result.message, result.steps?.join(" → "), result.detail,
      result.recoveryStash ? "本次恢复备份：" + result.recoveryStash : ""].filter(Boolean).join("\n");
  }

  function formatSync(result: SyncResult): string {
    const before = shortHead(result.beforeSandboxHead);
    const after = shortHead(result.afterSandboxHead || result.beforeSandboxHead);
    const heads = result.beforeSandboxHead ? `实验 HEAD ${before} → ${after}` : "";
    return [...new Set([result.message, result.beforeSandboxHead !== result.afterSandboxHead && result.afterSandboxHead ? heads : "", result.detail, ...(result.blockers || [])].filter(Boolean))].join("\n");
  }

  async function refreshStatus(): Promise<Record<string, unknown> | undefined> {
    if (!api?.getSandboxAdoptStatus) {
      onStatus?.(undefined);
      return undefined;
    }
    const status = await api.getSandboxAdoptStatus();
    onStatus?.(status);
    return status;
  }

  async function merge(): Promise<void> {
    if (busy) return;
    if (!api?.mergeSandboxIntoStable) { feedback("请在 Electron 桌面工作台中使用合入功能；网页仅供预览。", "error"); return; }
    busy = true; setBusy(true);
    try {
      feedback("正在检查合入范围，请在桌面原生窗口确认；取消不会修改代码。", "busy");
      const result = await api.mergeSandboxIntoStable();
      feedback(formatResult(result), result.ok ? "ok" : "error");
      await refreshStatus();
    } catch (error) { feedback("合入未完成：" + (error instanceof Error ? error.message : String(error)), "error"); }
    finally { busy = false; setBusy(false); }
  }

  /** One-click path: refresh status first, surface fatal blockers in-panel, then same native adopt merge. */
  async function oneClick(): Promise<void> {
    if (busy) return;
    if (!api?.mergeSandboxIntoStable) { feedback("请在 Electron 桌面工作台中使用合入功能；网页仅供预览。", "error"); return; }
    busy = true; setBusy(true);
    try {
      if (api.getSandboxAdoptStatus) {
        feedback("正在检查合入状态…", "busy");
        const status = await api.getSandboxAdoptStatus();
        onStatus?.(status);
        const blockers = Array.isArray(status.fatalBlockers) ? status.fatalBlockers : [];
        if (blockers.length) {
          feedback(blockers.map(String).join("\n"), "error");
          return;
        }
      }
      feedback("正在检查合入范围，请在桌面原生窗口确认；取消不会修改代码。", "busy");
      const result = await api.mergeSandboxIntoStable();
      feedback(formatResult(result), result.ok ? "ok" : "error");
      await refreshStatus();
    } catch (error) { feedback("合入未完成：" + (error instanceof Error ? error.message : String(error)), "error"); }
    finally { busy = false; setBusy(false); }
  }

  async function inspect(): Promise<void> {
    if (!api?.getSandboxAdoptStatus) { feedback("请在 Electron 桌面工作台中检查合入状态。", "error"); return; }
    try {
      const status = await api.getSandboxAdoptStatus();
      onStatus?.(status);
      const blockers = Array.isArray(status.fatalBlockers) ? status.fatalBlockers : [];
      if (blockers.length) { feedback(blockers.map(String).join("\n"), "error"); return; }
      feedback([
        "稳定 HEAD " + shortHead(status.stableHead) + " · 实验 HEAD " + shortHead(status.sandboxHead),
        "已有实验提交：" + (status.commitsAhead ?? "未知") + "；稳定领先实验：" + (status.stableAheadOfSandbox ?? "未知"),
        "待保存实验文件：" + countList(status.sandboxDirtyProduct) + "；稳定区待备份：" + countList(status.stableDirtyProduct),
        "点击合入稳定后，还会由桌面主进程展示实际文件范围并请求确认。",
        "代码合入不代表真实运行或模型验收已通过。",
      ].join("\n"));
    } catch (error) { feedback("检查失败：" + String(error), "error"); }
  }

  async function transfer(restore: boolean): Promise<void> {
    if (busy) return;
    if (!api?.syncSandboxWorktree) { feedback("请在桌面工作台中同步。", "error"); return; }
    busy = true; setBusy(true);
    try {
      feedback(restore ? "正在核对撤销范围…" : "正在核对两个版本…", "busy");
      const status = await refreshStatus();
      if (!status || status.ok === false) { feedback("未读取到版本状态，未执行操作。", "error"); return; }
      const hard = syncIssues(status);
      if (!restore && hard.length) { feedback(hard.join("\n"), "error"); return; }
      const result = await api.syncSandboxWorktree(restore ? { restoreSnapshot: true }
        : status.workingSnapshotAvailable === true ? { workingSnapshot: true } : {});
      feedback(formatSync(result), result.ok ? "ok" : "error");
      await refreshStatus();
    } catch (error) { feedback("请刷新核对操作结果：" + String(error), "error"); }
    finally { busy = false; setBusy(false); }
  }
  const sync = () => transfer(false);
  return { merge, oneClick, inspect, sync, refreshStatus, syncFromStable: sync, restore: () => transfer(true) };
}
