import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const testDir = path.dirname(fileURLToPath(import.meta.url));
const desktopRoot = path.resolve(testDir, "..");
const ts = createRequire(path.join(desktopRoot, "package.json"))("typescript");
const moduleCache = new Map();

function loadTsModule(sourcePath) {
  const resolvedPath = path.resolve(sourcePath);
  if (moduleCache.has(resolvedPath)) return moduleCache.get(resolvedPath);

  const exports = {};
  moduleCache.set(resolvedPath, exports);
  const javascript = ts.transpileModule(readFileSync(resolvedPath, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const localRequire = specifier => {
    if (specifier.startsWith(".")) {
      const dependencyPath = path.resolve(path.dirname(resolvedPath),
        specifier.endsWith(".ts") ? specifier : `${specifier}.ts`);
      return loadTsModule(dependencyPath);
    }
    return createRequire(path.join(desktopRoot, "package.json"))(specifier);
  };
  new Function("exports", "require", javascript)(exports, localRequire);
  return exports;
}

const { buildCurrentWorkOverviewPanel, renderCurrentWorkShellPanel } = loadTsModule(
  path.join(desktopRoot, "src/shells/unified/current-work-overview.ts"),
);

function projectGroup(projectId, items) {
  return {
    kind: "project",
    id: projectId,
    source_session_id: `${projectId}-session`,
    source_revision: 3,
    visibility: "visible",
    status: "queued",
    status_counts: { queued: items.length },
    item_count: items.length,
    requirement_count: items.length,
    items: items.map(({ id, title }) => ({
      item_id: id,
      title,
      status: "queued",
      status_counts: { queued: 1 },
      requirements: [{ requirement_id: `${id}-requirement`, text: `${title} requirement`, status: "queued" }],
      current_results: [],
    })),
  };
}

function overviewResult(groups, overrides = {}) {
  const visibleItems = groups.reduce((count, group) => count + group.items.length, 0);
  return {
    type: "work-records.overview.result",
    session_id: "selected-session",
    request_id: "selected-request",
    state: "visible",
    aggregation_scope: "selected_project_sessions",
    selected_project_ids: groups.map(group => group.id),
    groups,
    unread_important_results: [],
    unread_status: "known",
    visibility_limitations: [],
    visibility_counts: {
      visible_groups: groups.length,
      visible_items: visibleItems,
      collapsed_groups: 0,
      collapsed_items: 0,
      attention_visible_items: 0,
      attention_visible_groups: 0,
    },
    snapshot_id: "selected-snapshot",
    page: {
      page_size: 20,
      offset: 0,
      total_groups: groups.length,
      total_visible_groups: groups.length,
      total_visible_items: visibleItems,
      total_collapsed_groups: 0,
      total_collapsed_items: 0,
      has_more: false,
      next_cursor: null,
    },
    ...overrides,
  };
}

function renderPanel(result) {
  const panel = buildCurrentWorkOverviewPanel(result, { open: true });
  return renderCurrentWorkShellPanel(panel, "", "overview");
}

function twoProjectResult() {
  return overviewResult([
    projectGroup("project-alpha", [
      { id: "alpha-item-1", title: "Alpha first" },
      { id: "alpha-item-2", title: "Alpha second" },
    ]),
    projectGroup("project-beta", [
      { id: "beta-item-1", title: "Beta first" },
      { id: "beta-item-2", title: "Beta second" },
    ]),
  ]);
}

test("multi-project overview renders one loaded-items-only rollup preserving project and item identity", () => {
  const shell = renderPanel(twoProjectResult());
  const overview = shell;
  const overviewStart = shell.indexOf('data-cw-segment-panel="overview"');
  const queueStart = shell.indexOf('data-cw-segment-panel="queue"');
  const rollupStart = shell.indexOf("data-cw-multi-project-item-rollup");

  assert.equal((overview.match(/data-cw-multi-project-item-rollup/g) ?? []).length, 1);
  assert.ok(overviewStart < rollupStart && rollupStart < queueStart, "rollup belongs to the overview panel");
  assert.match(overview, /<ul[^>]*data-cw-multi-project-item-rollup/);
  for (const [projectId, itemId] of [
    ["project-alpha", "alpha-item-1"],
    ["project-alpha", "alpha-item-2"],
    ["project-beta", "beta-item-1"],
    ["project-beta", "beta-item-2"],
  ]) {
    assert.match(overview, new RegExp(`<li[^>]*data-project-id="${projectId}"[^>]*data-item-id="${itemId}"`));
  }
  assert.match(overview, /仅汇总已加载事项/);
  assert.match(overview, /不会合并底层项目事项/);
});

test("overview does not render the rollup without selected-project scope or with one project", () => {
  const multiProjectWithoutScope = twoProjectResult();
  delete multiProjectWithoutScope.aggregation_scope;
  assert.doesNotMatch(renderPanel(multiProjectWithoutScope), /data-cw-multi-project-item-rollup/);

  const oneProject = overviewResult([
    projectGroup("project-only", [{ id: "only-item", title: "Only project item" }]),
  ]);
  assert.doesNotMatch(renderPanel(oneProject), /data-cw-multi-project-item-rollup/);
});

test("rendering the multi-project overview does not mutate its input", () => {
  const result = twoProjectResult();
  const beforeRender = structuredClone(result);

  renderPanel(result);

  assert.deepEqual(result, beforeRender);
});
