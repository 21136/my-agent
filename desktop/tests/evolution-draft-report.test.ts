import assert from "node:assert/strict";
import { readFileSync, mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { readLatestEvolutionDraftReport, renderEvolutionDraftReportPage } from "../electron/evolution-draft-report.ts";
import { renderShellDevPanel } from "../src/shells/unified/shell-dev-panel.ts";

const draftId = "b4b2a8df-3d61-4db7-a410-5c6bded14041";
const reportId = "f3f2d73b-6e5a-4f86-9d40-1bca36d80b26";
function fixture() {
  const root = mkdtempSync(path.join(os.tmpdir(), "evolution-report-"));
  const reports = path.join(root, ".worktrees", "evolution-drafts", draftId, ".reports", reportId);
  mkdirSync(reports, { recursive: true });
  const report = { receipt_id: draftId, summary: "完成 <安全> 展示", ok: true, files: ["desktop/src/demo.ts"], diff: "<script>bad()</script>", steps: ["npm test"], created_at: "2026-12-30T12:00:00Z" };
  writeFileSync(path.join(reports, "report.json"), JSON.stringify(report));
  return { root, reports, report };
}

test("reads most recent valid report and optional screenshots only from sealed report directory", () => {
  const f = fixture();
  try {
    writeFileSync(path.join(f.reports, "day.png"), Buffer.from([137, 80, 78, 71]));
    const loaded = readLatestEvolutionDraftReport(f.root);
    assert.equal(loaded?.report.receipt_id, draftId);
    assert.match(loaded?.dayPng ?? "", /^data:image\/png;base64,/);
    assert.equal(loaded?.nightPng, undefined);
  } finally { rmSync(f.root, { recursive: true, force: true }); }
});

test("rejects linked report files and malformed report identity", () => {
  const f = fixture();
  const outside = path.join(path.dirname(f.root), `outside-${path.basename(f.root)}.json`);
  try {
    writeFileSync(outside, JSON.stringify(f.report));
    rmSync(path.join(f.reports, "report.json"));
    try {
      symlinkSync(outside, path.join(f.reports, "report.json"));
      assert.equal(readLatestEvolutionDraftReport(f.root), null);
      rmSync(path.join(f.reports, "report.json"));
    } catch (error) {
      assert.ok(error && typeof error === "object" && "code" in error && ["EPERM", "EACCES", "ENOTSUP"].includes(String(error.code)));
    }
    writeFileSync(path.join(f.reports, "report.json"), JSON.stringify({ ...f.report, receipt_id: reportId }));
    assert.equal(readLatestEvolutionDraftReport(f.root), null);
  } finally { rmSync(f.root, { recursive: true, force: true }); rmSync(outside, { force: true }); }
});

test("report page escapes content, blocks navigation and gives confirmation-only instructions", () => {
  const f = fixture();
  const html = renderEvolutionDraftReportPage({ report: f.report, dayPng: "data:image/png;base64,AA==" });
  assert.doesNotMatch(html, /<script>bad\(\)<\/script>/);
  assert.match(html, /&lt;script&gt;bad\(\)&lt;\/script&gt;/);
  assert.match(html, /default-src 'none'/);
  assert.match(html, /直接说你想做什么即可/);
  assert.match(html, /不用编号或记命令/);
  assert.match(html, /采用改动或撤回副本/);
  assert.match(html, /再次确认/);
  assert.doesNotMatch(html, /<code>(?:验证副本|预览副本|采用副本|撤回副本)<\/code>/);
});

test("dedicated evolution space exposes recent draft report entry and clear operation guidance", () => {
  const html = renderShellDevPanel("", "");
  assert.match(html, /data-evolution-draft-open-report/);
  assert.match(html, /查看最近副本改造报告/);
  assert.match(html, /需要检查或预览时/);
  assert.match(html, /直接说你的想法即可/);
  assert.match(html, /不用编号/);
  assert.match(html, /采用或撤回前会先核对改动并请你确认/);
  assert.doesNotMatch(html, /<code>(?:验证副本|预览副本|采用副本|撤回副本)<\/code>/);
});


test("IPC is limited to trusted source-draft child and preload exposes only the report action", () => {
  const main = readFileSync(new URL("../electron/main.ts", import.meta.url), "utf8");
  const preload = readFileSync(new URL("../electron/preload.ts", import.meta.url), "utf8");
  assert.match(main, /oneClickChildRequested && process\.env\.MY_AGENT_SOURCE_DRAFT_ONLY === "1"/);
  assert.match(main, /MY_AGENT_SOURCE_DRAFT_ONLY = sourceDraftOnly \? "1" : "0"/);
  assert.match(main, /需要采用改动或撤回副本时，会先核对差异并请你单独确认/);
  assert.match(main, /!assertShellDevWorkbenchSender\(event\) \|\| !workbenchWindow \|\| !sourceDraftOnly/);
  assert.match(main, /nodeIntegration: false, contextIsolation: true, sandbox: true/);
  assert.match(preload, /openLatestEvolutionDraftReport: \(\) => ipcRenderer\.invoke\("evolution-draft:open-latest-report"\)/);
});
