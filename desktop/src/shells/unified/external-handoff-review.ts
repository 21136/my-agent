
function escapeHtml(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
export const EXTERNAL_HANDOFF_REVIEW_PREFIX = "MY_AGENT_EXTERNAL_HANDOFF_REVIEW_V1\n";

export type ExternalHandoffReview = {
  commit: string;
  title: string;
  check: "isolated_syntax_only";
  files: Array<{ path: string; operation: "added" | "modified"; diff: string }>;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function hasExactKeys(value: Record<string, unknown>, keys: string[]): boolean {
  return Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));
}

function trimmedText(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value === value.trim();
}

/** The marked body is one JSON document; diff contents are never delimiter-parsed. */
export function parseExternalHandoffReview(preview: string): ExternalHandoffReview | null {
  if (!preview.startsWith(EXTERNAL_HANDOFF_REVIEW_PREFIX)) return null;
  try {
    const value: unknown = JSON.parse(preview.slice(EXTERNAL_HANDOFF_REVIEW_PREFIX.length));
    if (!isRecord(value) || !hasExactKeys(value, ["commit", "title", "check", "files"])
      || typeof value.commit !== "string" || !/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(value.commit) || !trimmedText(value.title)
      || value.check !== "isolated_syntax_only" || !Array.isArray(value.files) || value.files.length < 1 || value.files.length > 64) return null;
    const files: ExternalHandoffReview["files"] = [];
    const seenPaths = new Set<string>();
    for (const item of value.files) {
      if (!isRecord(item) || !hasExactKeys(item, ["path", "operation", "diff"])
        || !trimmedText(item.path) || !isScopedRelativePath(item.path) || (item.operation !== "added" && item.operation !== "modified")
        || typeof item.diff !== "string" || !item.diff.length || seenPaths.has(item.path)) return null;
      seenPaths.add(item.path);
      files.push({ path: item.path, operation: item.operation, diff: item.diff });
    }
    return { commit: value.commit, title: value.title, check: "isolated_syntax_only", files };
  } catch {
    return null;
  }
}

export function isExternalHandoffReviewPreview(preview: string): boolean {
  return preview.startsWith(EXTERNAL_HANDOFF_REVIEW_PREFIX);
}

export function requiresExternalHandoffReview(_preview: string, confirmKind?: string): boolean {
  // The trusted backend kind is the routing boundary; the marker validates payload only.
  return confirmKind === "external_handoff_review";
}

function isScopedRelativePath(path: string): boolean {
  return !path.startsWith("/") && !path.includes("\\") && !path.includes("\0")
    && !/^[A-Za-z]:/.test(path) && path.split("/").every((part) => part.length > 0 && part !== "." && part !== "..");
}

export function renderExternalHandoffReviewHtml(
  review: ExternalHandoffReview,
  options: { requestId: string; disabled: boolean; resolvedStatus?: string },
): string {
  const added = review.files.filter((file) => file.operation === "added").length;
  const modified = review.files.filter((file) => file.operation === "modified").length;
  const disabled = options.disabled ? " disabled" : "";
  const actions = options.resolvedStatus
    ? `<div class="unified-confirm-resolved">${escapeHtml(options.resolvedStatus)}</div>`
    : `<div class="external-handoff-review-actions">
      <button type="button" class="unified-btn unified-btn-accent" data-confirm="y" data-id="${escapeHtml(options.requestId)}"${disabled}>同意合入</button>
      <button type="button" class="unified-btn unified-btn-ghost" data-confirm="n" data-id="${escapeHtml(options.requestId)}"${disabled}>拒绝</button>
      <button type="button" class="unified-btn unified-btn-ghost" data-external-handoff-defer="${escapeHtml(options.requestId)}"${disabled}>稍后处理</button>
    </div>`;
  const fileDetails = review.files.map((file) => `<details class="external-handoff-file" data-external-handoff-file-diff>
    <summary><code>${escapeHtml(file.path)}</code><span>${file.operation === "added" ? "新增" : "更新"}</span></summary>
    <div class="external-handoff-diff-scroll" tabindex="0" role="region" aria-label="文件差异：${escapeHtml(file.path)}"><pre>${escapeHtml(file.diff)}</pre></div>
  </details>`).join("");
  return `<section class="external-handoff-review" data-external-handoff-review role="region" aria-label="外部交接审核">
    <header class="external-handoff-review-heading"><strong>${escapeHtml(review.title)}</strong><span>本地稳定版（不推送）</span></header>
    <p class="external-handoff-review-count">${review.files.length} 个文件 · 新增 ${added} · 更新 ${modified}</p>
    <p class="external-handoff-review-scope">已通过隔离语法检查；未运行功能测试</p>
    <details class="external-handoff-review-details"><summary>展开完整差异</summary><div class="external-handoff-review-files">${fileDetails}</div></details>
    ${actions}
  </section>`;
}

export function renderMalformedExternalHandoffReviewHtml(preview: string, requestId: string): string {
  return `<section class="external-handoff-review is-invalid" data-external-handoff-review role="alert" aria-label="外部交接无法核对">
    <strong>外部交接内容无法安全核对，请拒绝或稍后处理。</strong>
    <pre class="external-handoff-invalid-preview">${escapeHtml(preview)}</pre>
    <div class="external-handoff-review-actions">
      <button type="button" class="unified-btn unified-btn-ghost" data-confirm="n" data-id="${escapeHtml(requestId)}">拒绝</button>
      <button type="button" class="unified-btn unified-btn-ghost" data-external-handoff-defer="${escapeHtml(requestId)}">稍后处理</button>
    </div>
  </section>`;
}

export function renderExternalHandoffPendingHtml(items: Array<{ commit: string; title: string }>): string {
  if (!items.length) return "";
  return `<div class="external-handoff-pending" data-external-handoff-pending aria-label="待处理外部交接">
    <strong>待处理外部交接</strong>
    ${items.map((item) => `<div class="external-handoff-pending-item"><span>${escapeHtml(item.title)}</span><button type="button" class="unified-btn unified-btn-ghost" data-external-handoff-resume="${escapeHtml(item.commit)}">继续审核</button><button type="button" class="unified-btn unified-btn-ghost" data-external-handoff-dismiss="${escapeHtml(item.commit)}">关闭</button></div>`).join("")}
  </div>`;
}


