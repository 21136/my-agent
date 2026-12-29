import type { ProcessToolCard } from "../activity-state";

const STATUS_LABEL: Record<ProcessToolCard["status"], string> = {
  running: "进行中",
  ok: "完成",
  fail: "失败",
  note: "后续验证",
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

const ACTION_LABELS: Record<string, string> = {
  create_directory: '创建文件夹', create_file: '创建文件', command: '运行命令',
  read_file: "读取文件", read_utf8_text: "读取文件", host_read: "读取托管文件",
  write_file: "写入文件", write_text: "写入文件", write_utf8_text: "写入文件", append_text: "追加文件内容",
  patch_file: "修改文件", write_evolve: "写入实验文件", copy_move: "复制或移动文件", host_copy_move: "复制或移动托管文件", move_to_trash: "移入回收站",
  grep: "搜索内容", host_grep: "搜索托管内容", glob_file_search: "查找文件", list_dir: "列出目录", host_list: "列出托管目录", codebase_search: "搜索代码",
  run_project_tests: "运行项目测试", run_quality: "运行质量检查", verify_local_web: "验证本地页面", deliverable_review: "检查交付结果",
  web_search: "搜索网页", fetch_url: "获取网页", browser_open: "打开浏览器", generate_image: "生成图片", run_python: "运行 Python", run_command: "运行命令",
  run_service: "运行服务", git_diff: "查看代码差异", git_snapshot: "检查版本状态", git_commit: "提交版本", git_push: "推送版本", explore: "探索代码库", search_replace: "替换文件内容",
};

function effectiveToolName(tool: string, summary = ""): string {
  const raw = tool.trim().toLowerCase();
  if (raw === "run_evolved" || raw === "evolved") {
    const inner = summary.trim().match(/^([a-z][\w]*)\s*:/i)?.[1]?.toLowerCase();
    return inner && /^(?:create|write|read|patch|append|copy|move|run|git|search|host|verify|test)/.test(inner) ? inner : raw;
  }
  return raw;
}

export function toolLabel(tool: ProcessToolCard): string {
  const effective = effectiveToolName(tool.tool, tool.summary);
  // Never fall back to raw IDs, summaries, command lines, or script names.
  return ACTION_LABELS[effective] ?? "执行工具操作";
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
  let failed = 0;
  let pendingVerification = 0;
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
    if (tool.status === "fail") failed += 1;
    if (tool.status === "note") pendingVerification += 1;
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
      <span class="work-timeline-title">工作时间线</span>
      <span class="work-timeline-summary">${valid.length} 步${running ? ` · ${running} 进行中` : ""}${failed ? ` · ${failed} 项失败` : ""}${pendingVerification ? ` · ${pendingVerification} 项待后续验证` : ""}</span>
      ${stats ? `<span class="work-timeline-stats">${stats}</span>` : ""}
    </header>
    <ol class="work-timeline-steps">${steps}</ol>
  </section>`;
}

/** A receipt for observed writes, never a claim that the project is finished. */
export function renderDelivery(tools: readonly ProcessToolCard[]): string {
  const files = new Map<string,string>();
  let check = '';
  for (const t of tools) {
    const name = effectiveToolName(t.tool,t.summary);
    if (/^(create_file|write_file|write_text|write_utf8_text|append_text|patch_file|search_replace|write_evolve)$/.test(name)) {
      check = '';
      if (t.status === 'ok' && t.path?.trim()) {
        const path = t.path.trim().replace(/\\/g,'/');
        files.set(path, t.diff || '');
      }
    } else if (name === 'run_project_tests') {
      check = t.status === 'fail' ? '项目测试未通过' : t.status === 'ok' && /^(?:测试通过|全部通过|passed|exit_code=0,\s*expected_exit_code=0)$/i.test(t.endSummary?.trim() || '') ? '项目测试通过' : '';
    }
  }
  if (!files.size) return '';
  const failures = tools.filter(t=>t.status==='fail').length;
  const rows = [...files].map(([path,diff]) => {
    const label = `<bdi>${escapeHtml(path)}</bdi>`;
    return diff ? `<details><summary>${label} · 查看最近改动</summary><pre>${escapeHtml(diff)}</pre></details>` : `<div>${label}</div>`;
  });
  return `<section class="dream-delivery" aria-label="本轮文件变更"><header><strong>✦　已写入 ${files.size} 个文件</strong><button type="button" data-work-history>工作记录 ↗</button></header>
    ${rows.slice(0,3).join('')}${rows.length>3?`<details><summary>另有 ${rows.length-3} 个文件</summary>${rows.slice(3).join('')}</details>`:''}
    <footer>${tools.length} 次工具调用 · ${check || '暂无明确的项目测试结果'}${failures ? ` · 曾有 ${failures} 次失败` : ''}</footer></section>`;
}
