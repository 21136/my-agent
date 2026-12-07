/**
 * Workbench crash/reopen: 当前工作 shows honest recovery labels and reachable controls.
 * Pairs with agent-core/tests/test_workbench_crash_reopen_recovery_harness.py (no GUI).
 */
import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

const ts = createRequire(import.meta.url)("typescript");
const cache = new Map();
function loadTs(relativePath) {
  const url = new URL(relativePath, import.meta.url);
  if (cache.has(url.href)) return cache.get(url.href);
  const exports = {};
  cache.set(url.href, exports);
  const js = ts.transpileModule(readFileSync(url, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const localRequire = (specifier) => {
    if (specifier.startsWith(".")) {
      return loadTs(new URL(specifier.endsWith(".ts") ? specifier : `${specifier}.ts`, url));
    }
    return createRequire(import.meta.url)(specifier);
  };
  new Function("exports", "require", js)(exports, localRequire);
  return exports;
}

const { buildCurrentWorkOverviewPanel, shouldShowCurrentWorkOverview } = loadTs(
  "../src/shells/unified/current-work-overview.ts",
);
const { startupRecoveryNoticeText } = loadTs("../src/shells/unified/ordinary-guards.ts");

const basePage = {
  page_size: 6, offset: 0, total_groups: 0, total_visible_groups: 0, total_visible_items: 0,
  total_collapsed_groups: 0, total_collapsed_items: 0, has_more: false, next_cursor: null,
};
const emptyCounts = { visible_groups: 0, visible_items: 0, collapsed_groups: 0, collapsed_items: 0 };

/** Fixture mirrors post-session.open recovery from the Python harness. */
const recoveryOverview = {
  type: "work-records.overview.result",
  session_id: "20261109-crash-reopen",
  request_id: "11111111-1111-4111-8111-111111111111",
  state: "visible",
  unread_status: "unknown",
  visibility_limitations: [],
  visibility_counts: { visible_groups: 2, visible_items: 3, collapsed_groups: 0, collapsed_items: 0 },
  snapshot_id: null,
  page: { ...basePage, total_groups: 2, total_visible_groups: 2, total_visible_items: 3 },
  groups: [
    {
      kind: "independent",
      id: "current",
      visibility: "visible",
      status: "unknown",
      status_counts: { unknown: 1, in_progress: 1, queued: 1 },
      item_count: 2,
      requirement_count: 3,
      items: [
        {
          item_id: "crashed",
          title: "crashed worker task",
          status: "unknown",
          status_counts: { unknown: 1 },
          requirements: [{ requirement_id: "stale", text: "stale in-flight requirement", status: "unknown" }],
          current_results: [],
        },
        {
          item_id: "live",
          title: "same-process live task",
          status: "in_progress",
          status_counts: { in_progress: 1, queued: 1 },
          requirements: [
            { requirement_id: "live", text: "live in-flight requirement", status: "in_progress" },
            { requirement_id: "queued", text: "queued stop target", status: "queued" },
          ],
          current_results: [],
        },
      ],
    },
    {
      kind: "project",
      id: "project-alpha",
      visibility: "visible",
      status: "in_progress",
      status_counts: { in_progress: 1 },
      item_count: 1,
      requirement_count: 1,
      items: [{
        item_id: "worker",
        title: "project worker task",
        status: "in_progress",
        status_counts: { in_progress: 1 },
        requirements: [{ requirement_id: "w", text: "cancel still reachable", status: "in_progress" }],
        current_results: [],
      }],
    },
  ],
};

const claimRecoveryOverview = {
  ...recoveryOverview,
  session_id: "20261109-claim-unknown",
  groups: [{
    kind: "project",
    id: "project-beta",
    source_session_id: "20261109-claim-unknown",
    source_revision: 3,
    visibility: "visible",
    status: "unknown",
    status_counts: { unknown: 1 },
    item_count: 1,
    requirement_count: 1,
    items: [{
      item_id: "claim-item",
      title: "claimed worker",
      status: "unknown",
      status_counts: { unknown: 1 },
      requirements: [{
        requirement_id: "claim-req",
        text: "claim needs human inspection",
        status: "unknown",
        claim_recovery_needed: true,
      }],
      current_results: [],
    }],
  }],
  visibility_counts: { visible_groups: 1, visible_items: 1, collapsed_groups: 0, collapsed_items: 0 },
  page: { ...basePage, total_groups: 1, total_visible_groups: 1, total_visible_items: 1 },
};

test("recovery notice stays projected before the overview arrives without adding a resume action", () => {
  const recoveryNotice = startupRecoveryNoticeText(
    "startup_recovery_unresolved",
    "无法核对已保存事项；未自动恢复或重新执行。",
  );
  assert.equal(recoveryNotice, "检测到上次工作状态待确认；未自动恢复或重新执行，请先核对当前工作。");
  const panel = buildCurrentWorkOverviewPanel(null, {
    open: false,
    recoveryNotice,
  });
  assert.equal(panel.visible, true);
  assert.equal(panel.open, false);
  assert.match(panel.label, /状态待确认/);
  assert.match(panel.bodyHtml, new RegExp(`<p class="unified-current-work-warning" role="status">${recoveryNotice}</p>`));
  assert.doesNotMatch(panel.bodyHtml, /<button|data-action=/);

  const escaped = buildCurrentWorkOverviewPanel(null, {
    open: false,
    recoveryNotice: "<script>alert(1)</script>",
  });
  assert.match(escaped.bodyHtml, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.doesNotMatch(escaped.bodyHtml, /<script>/);
});

test("startup recovery notice requires the explicit code and nonempty server text", () => {
  assert.equal(startupRecoveryNoticeText("other_warning", "异常退出，未自动续跑。"), null);
  assert.equal(startupRecoveryNoticeText("startup_recovery_unresolved", "  "), null);
  assert.equal(
    startupRecoveryNoticeText("startup_recovery_unresolved", "<script>alert(1)</script>"),
    "检测到上次工作状态待确认；未自动恢复或重新执行，请先核对当前工作。",
  );
});

test("post-reopen overview stays visible with conservative labels, not fake in-progress copy", () => {
  assert.equal(shouldShowCurrentWorkOverview(recoveryOverview), true);

  // 当前工作 opens collapsed (index.ts: currentWorkOverviewOpen = false). The entry and its
  // honest headline must remain available without expanding any item.
  const collapsed = buildCurrentWorkOverviewPanel(recoveryOverview, { open: false });
  assert.equal(collapsed.visible, true);
  assert.equal(collapsed.open, false);
  assert.match(collapsed.bodyHtml, /<strong>crashed worker task<\/strong><span>结果待你确认<\/span>/);
  assert.match(collapsed.bodyHtml, /<strong>same-process live task<\/strong><span>进行中<\/span>/);
  assert.match(collapsed.bodyHtml, /结果待你确认 1 · 进行中 1 · 排队中 1/);
  // Requirement rows stay folded until the user selects the item.
  assert.match(collapsed.bodyHtml, /class="unified-current-work-requirements"[^>]* hidden/);
  assert.doesNotMatch(collapsed.bodyHtml, /class="unified-current-work-requirements"[^>]*data-selected="1"/);

  // Expanding the crashed row keeps the conservative label; only the genuinely live row says 进行中.
  const expanded = buildCurrentWorkOverviewPanel(recoveryOverview, {
    open: true,
    expandedRequirementItemIds: new Set([
      JSON.stringify(["independent", "current", "crashed"]),
      JSON.stringify(["independent", "current", "live"]),
    ]),
  });
  assert.match(expanded.bodyHtml, /<li>stale in-flight requirement · 结果待你确认<\/li>/);
  assert.match(expanded.bodyHtml, /<li>live in-flight requirement · 进行中<\/li>/);
  assert.doesNotMatch(expanded.bodyHtml, /stale in-flight requirement · 进行中/);
  assert.doesNotMatch(expanded.bodyHtml, /crashed worker task<\/strong><span>进行中/);
  assert.doesNotMatch(expanded.bodyHtml, /正在执行|执行中/);
});

test("cancel remains reachable on live in-progress project worker after reopen", () => {
  const collapsed = buildCurrentWorkOverviewPanel(recoveryOverview, { open: false });
  // Controls are folded with their item by default, not removed from the contract.
  assert.match(collapsed.bodyHtml, /class="unified-current-work-controls" data-cw-ops hidden/);
  assert.match(collapsed.bodyHtml, /data-action="cancel_execution" data-expected-status="in_progress">请求停止 worker/);

  const projectItemKey = JSON.stringify(["project", "project-alpha", "worker"]);
  const expanded = buildCurrentWorkOverviewPanel(recoveryOverview, {
    open: true,
    expandedRequirementItemIds: new Set([projectItemKey]),
  });
  assert.match(expanded.bodyHtml, /data-cw-select-item="[^"]*project-alpha[^"]*" aria-pressed="true"/);
  assert.match(expanded.bodyHtml, /class="unified-current-work-controls" data-cw-ops data-selected="1"/);
  assert.match(expanded.bodyHtml, /data-action="cancel_execution" data-expected-status="in_progress">请求停止 worker/);
});

test("unknown schedule claim exposes inspect path without pretending cancel stopped the worker", () => {
  const collapsed = buildCurrentWorkOverviewPanel(claimRecoveryOverview, { open: false });
  assert.match(collapsed.bodyHtml, /class="unified-current-work-controls" data-cw-ops hidden/);

  const claimItemKey = JSON.stringify(["project", "project-beta", "claim-item"]);
  const panel = buildCurrentWorkOverviewPanel(claimRecoveryOverview, {
    open: true,
    expandedRequirementItemIds: new Set([claimItemKey]),
  });
  assert.match(panel.bodyHtml, /claim needs human inspection · 结果待你确认/);
  assert.match(panel.bodyHtml, /class="unified-current-work-controls" data-cw-ops data-selected="1"/);
  assert.match(panel.bodyHtml, /data-action="inspect_unknown_claim" data-expected-status="unknown"/);
  // The unresolved claim stays unresolved: inspection records evidence, never releases or re-dispatches.
  assert.match(panel.bodyHtml, /claim 仍保留为未解决；不会释放或重派/);
  assert.match(panel.bodyHtml, /记录核查（保持未解决）/);
  assert.doesNotMatch(panel.bodyHtml, /data-action="cancel_execution"[^>]*claim-req/);
  assert.doesNotMatch(panel.bodyHtml, /claim needs human inspection · 进行中/);
});
