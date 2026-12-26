import type { ProcessToolCard } from "../activity-state";

const STATUS_LABEL: Record<ProcessToolCard["status"], string> = {
  running: "进行中",
  ok: "完成",
  fail: "失败",
  note: "记录",
};

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[char]!);
}

function cleanText(value: unknown): string {
  return typeof value === "string" ? value.replace(/\s+/g, " ").trim() : "";
}

function normalizedPath(value: unknown): string {
  return cleanText(value).replace(/\\/g, "/");
}

function diffCounts(diff: string): { additions: number; deletions: number } {
  let additions = 0;
  let deletions = 0;
  for (const line of diff.split(/\r?\n/)) {
    if (line.startsWith("+++") || line.startsWith("---")) continue;
    if (line.startsWith("+")) additions += 1;
    else if (line.startsWith("-")) deletions += 1;
  }
  return { additions, deletions };
}

const clockFormat = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
function formatTime(timestamp: number): { label: string; iso: string } {
  if (!Number.isFinite(timestamp) || timestamp <= 0) return { label: "", iso: "" };
  const date = new Date(timestamp);
  if (!Number.isFinite(date.getTime())) return { label: "", iso: "" };
  return {
    label: clockFormat.format(date),
    iso: date.toISOString(),
  };
}

function toolLabel(tool: ProcessToolCard): string {
  return cleanText(tool.summary) || cleanText(tool.tool) || "工具步骤";
}

/**
 * Render a compact, data-only timeline from accepted process tool records.
 * File and line statistics are emitted only when the corresponding real path
 * and diff fields are present; logs and detailed result bodies stay elsewhere.
 */
export function renderWorkTimeline(tools: readonly ProcessToolCard[]): string {
  const valid = tools.filter((tool) =>
    tool && typeof tool.callId === "string" && tool.callId.trim()
    && typeof tool.tool === "string" && Number.isFinite(tool.startedAt),
  );
  if (!valid.length) return "";

  const uniquePaths = new Set<string>();
  let additions = 0;
  let deletions = 0;
  let hasDiff = false;
  let running = 0;
  for (const tool of valid) {
    const filePath = normalizedPath(tool.path);
    if (filePath) uniquePaths.add(filePath);
    if (typeof tool.diff === "string" && tool.diff.length) {
      hasDiff = true;
      const counts = diffCounts(tool.diff);
      additions += counts.additions;
      deletions += counts.deletions;
    }
    if (tool.status === "running") running += 1;
  }

  const stats = uniquePaths.size
    ? `<span class="work-timeline-stat"><strong>${uniquePaths.size}</strong> 个关联路径</span>`
      + (hasDiff ? `<span class="work-timeline-stat work-timeline-diff-stat"><strong>+${additions}</strong> / <strong>−${deletions}</strong></span>` : "")
    : (hasDiff ? `<span class="work-timeline-stat work-timeline-diff-stat"><strong>+${additions}</strong> / <strong>−${deletions}</strong></span>` : "");

  const steps = valid.map((tool, index) => {
    const label = toolLabel(tool);
    const filePath = normalizedPath(tool.path);
    const time = formatTime(tool.startedAt);
    const progress = tool.status === "running" ? cleanText(tool.progressText) : "";
    const elapsed = tool.endedAt !== undefined && Number.isFinite(tool.endedAt)
      ? Math.max(0, Math.round((tool.endedAt - tool.startedAt) / 1000))
      : null;
    const facts = [
      /\.md$/i.test(filePath) ? `<button type="button" class="work-timeline-path" data-action="open-agent-doc" data-doc-path="${escapeHtml(filePath)}">${escapeHtml(filePath)}</button>` :
      filePath ? `<span class="work-timeline-path" title="${escapeHtml(filePath)}">${escapeHtml(filePath)}</span>` : "",
      progress ? `<span class="work-timeline-progress">${escapeHtml(progress)}</span>` : "",
      elapsed !== null ? `<span class="work-timeline-duration">${elapsed}s</span>` : "",
    ].filter(Boolean).join("");
    return `<li class="work-timeline-step is-${tool.status}" data-trace-call="${escapeHtml(tool.callId)}">
      <span class="work-timeline-node" aria-hidden="true"></span>
      <div class="work-timeline-step-main">
        <div class="work-timeline-step-heading">
          <span class="work-timeline-step-index">${index + 1}</span>
          <span class="work-timeline-step-label">${escapeHtml(label)}</span>
          <span class="work-timeline-step-status">${STATUS_LABEL[tool.status]}</span>
        </div>
        ${facts ? `<div class="work-timeline-step-facts">${facts}</div>` : ""}
      </div>
      ${time.label ? `<time class="work-timeline-time" datetime="${escapeHtml(time.iso)}">${escapeHtml(time.label)}</time>` : ""}
    </li>`;
  }).join("");

  return `<section class="work-timeline${running ? " has-running" : " is-settled"}" aria-label="工具执行时间线">
    <header class="work-timeline-head">
      <span class="work-timeline-title">工具时间线</span>
      <span class="work-timeline-summary">${valid.length} 步${running ? ` · ${running} 进行中` : ""}</span>
      ${stats ? `<span class="work-timeline-stats">${stats}</span>` : ""}
    </header>
    <ol class="work-timeline-steps">${steps}</ol>
  </section>`;
}
