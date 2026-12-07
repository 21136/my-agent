import type { WorkRecordsOverviewResultEvent } from "../../api/ws.ts";
import { OVERVIEW_ITEM_STATUS_LABELS } from "./current-work-queue-copy.ts";

const escapeHtml = (value: unknown): string => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;").replaceAll("'", "&#39;");

function isDisplayablePriority(priority: unknown): priority is number {
  return Number.isInteger(priority) && typeof priority === "number" && priority >= 0 && priority <= 5;
}

function loadedPageCaveats(result: WorkRecordsOverviewResultEvent, groups: typeof result.groups): string {
  const notes = groups.flatMap(group => {
    if (group.items_page?.has_more) {
      const total = Number.isSafeInteger(group.items_page.total) ? ` (${group.items.length}/${group.items_page.total})` : "";
      return [`${group.id}: \u8be5\u9879\u76ee\u8fd8\u6709\u4e8b\u9879\u672a\u52a0\u8f7d${total}`];
    }
    if (Number.isSafeInteger(group.omitted_item_count) && (group.omitted_item_count ?? 0) > 0) {
      return [`${group.id}: \u8fd8\u6709 ${group.omitted_item_count} \u9879\u4e8b\u9879\u672a\u52a0\u8f7d`];
    }
    return [];
  });
  if (result.page.has_more) notes.push("\u8fd8\u6709\u672a\u52a0\u8f7d\u7684\u9879\u76ee\u5206\u7ec4");
  return notes.length
    ? `<p class="cw-multi-project-rollup-caveat">\u4ec5\u5c55\u793a\u5f53\u524d\u5df2\u52a0\u8f7d\u7684\u5206\u9875\u5185\u5bb9\uff1a${notes.map(escapeHtml).join("\uff1b")}</p>`
    : "";
}

export function renderCurrentWorkMultiProjectItemRollup(
  result: WorkRecordsOverviewResultEvent,
  expandedRequirementItemIds: ReadonlySet<string>,
): string {
  if (result.aggregation_scope !== "selected_project_sessions") return "";
  const groups = result.groups.filter(group => group.kind === "project" && group.visibility === "visible");
  if (groups.length < 2) return "";

  const rows = groups.flatMap(group => group.items.map(item => {
    const itemKey = JSON.stringify(["project", group.id, item.item_id]);
    const selected = expandedRequirementItemIds.has(itemKey);
    const sourceSessionId = group.source_session_id ?? "";
    const priority = isDisplayablePriority(item.priority)
      ? `<span class="cw-multi-project-rollup-priority">\u4f18\u5148\u7ea7 ${item.priority}</span>`
      : "";
    const status = OVERVIEW_ITEM_STATUS_LABELS[item.status] ?? "\u72b6\u6001\u5f85\u786e\u8ba4";
    return `<li class="cw-multi-project-rollup-row" data-project-id="${escapeHtml(group.id)}" data-item-id="${escapeHtml(item.item_id)}" data-source-session-id="${escapeHtml(sourceSessionId)}" data-status="${escapeHtml(item.status)}"><button type="button" class="cw-multi-project-rollup-select${selected ? " is-selected" : ""}" data-cw-select-item="${escapeHtml(itemKey)}" aria-pressed="${selected ? "true" : "false"}"><span class="cw-multi-project-rollup-source">${escapeHtml(group.id)} · ${escapeHtml(sourceSessionId || "\u6765\u6e90\u4f1a\u8bdd\u672a\u63d0\u4f9b")}</span><strong>${escapeHtml(item.title || item.item_id)}</strong><span class="cw-multi-project-rollup-meta"><span>${escapeHtml(status)}</span>${priority}</span></button></li>`;
  })).join("");

  return `<section class="cw-multi-project-rollup" aria-label="\u8de8\u9879\u76ee\u4e8b\u9879"><header class="cw-multi-project-rollup-head"><h4>\u8de8\u9879\u76ee\u4e8b\u9879</h4><span>${groups.reduce((count, group) => count + group.items.length, 0)}</span></header><p class="cw-multi-project-rollup-note">\u4ec5\u6c47\u603b\u5df2\u52a0\u8f7d\u4e8b\u9879\uff1b\u4e0d\u4f1a\u5408\u5e76\u5e95\u5c42\u9879\u76ee\u4e8b\u9879</p><ul class="cw-multi-project-rollup-list" data-cw-multi-project-item-rollup>${rows}</ul>${loadedPageCaveats(result, groups)}</section>`;
}
