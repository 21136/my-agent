import { existsSync, lstatSync, readFileSync, readdirSync, realpathSync } from "node:fs";
import path from "node:path";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const MAX_REPORT_BYTES = 2 * 1024 * 1024;
const MAX_IMAGE_BYTES = 12 * 1024 * 1024;
export type EvolutionDraftReport = { receipt_id: string; summary: string; ok: boolean; files: string[]; diff: string; steps: string[]; created_at: string };

function regularFileNoLink(file: string, maxBytes: number): boolean {
  try { const s = lstatSync(file); return s.isFile() && !s.isSymbolicLink() && s.nlink === 1 && s.size <= maxBytes && realpathSync.native(file) === file; } catch { return false; }
}
function safeDirectory(dir: string): boolean {
  try { const s = lstatSync(dir); return s.isDirectory() && !s.isSymbolicLink() && realpathSync.native(dir) === dir; } catch { return false; }
}
function validateReport(value: unknown, draftId: string): EvolutionDraftReport | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const v = value as Record<string, unknown>;
  if (v.receipt_id !== draftId || typeof v.summary !== "string" || typeof v.ok !== "boolean"
    || !Array.isArray(v.files) || !v.files.every(x => typeof x === "string")
    || typeof v.diff !== "string" || !Array.isArray(v.steps) || !v.steps.every(x => typeof x === "string")
    || typeof v.created_at !== "string" || !Number.isFinite(Date.parse(v.created_at))) return null;
  if (v.summary.length > 20_000 || v.diff.length > 1_000_000 || v.files.length > 10_000 || v.steps.length > 10_000) return null;
  return v as unknown as EvolutionDraftReport;
}
export function readLatestEvolutionDraftReport(stableRoot: string): { report: EvolutionDraftReport; dayPng?: string; nightPng?: string } | null {
  const base = path.resolve(stableRoot);
  const parent = path.join(base, ".worktrees", "evolution-drafts");
  if (!safeDirectory(base) || !safeDirectory(path.join(base, ".worktrees")) || !safeDirectory(parent)) return null;
  const candidates: Array<{ report: EvolutionDraftReport; dir: string }> = [];
  for (const draftId of readdirSync(parent)) {
    if (!UUID.test(draftId)) continue;
    const draft = path.join(parent, draftId);
    if (!safeDirectory(draft)) continue;
    const reportsDir = path.join(draft, ".reports");
    if (!safeDirectory(reportsDir)) continue;
    for (const reportId of readdirSync(reportsDir)) {
      if (!UUID.test(reportId)) continue;
      const dir = path.join(reportsDir, reportId);
      const reportPath = path.join(dir, "report.json");
      if (!safeDirectory(dir) || !regularFileNoLink(reportPath, MAX_REPORT_BYTES)) continue;
      try {
        const report = validateReport(JSON.parse(readFileSync(reportPath, "utf8")), draftId);
        if (report) candidates.push({ report, dir });
      } catch { /* Ignore incomplete or malformed reports; never execute draft content. */ }
    }
  }
  candidates.sort((a, b) => Date.parse(b.report.created_at) - Date.parse(a.report.created_at));
  const latest = candidates[0];
  if (!latest) return null;
  const image = (name: "day.png" | "night.png") => {
    const file = path.join(latest.dir, name);
    if (!regularFileNoLink(file, MAX_IMAGE_BYTES)) return undefined;
    try { return `data:image/png;base64,${readFileSync(file).toString("base64")}`; } catch { return undefined; }
  };
  return { report: latest.report, dayPng: image("day.png"), nightPng: image("night.png") };
}
function esc(s: string): string { return s.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;"); }
function imageSection(title: string, data?: string): string { return data ? `<figure><figcaption>${title}</figcaption><img alt="${title}" src="${data}"></figure>` : ""; }
export function renderEvolutionDraftReportPage(data: { report: EvolutionDraftReport; dayPng?: string; nightPng?: string }): string {
  const r = data.report;
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline';"><meta name="viewport" content="width=device-width,initial-scale=1"><title>最近源码副本改造报告</title><style>body{margin:0;background:#101923;color:#e9f1f5;font:15px/1.65 system-ui,sans-serif}main{max-width:1100px;margin:auto;padding:28px}h1,h2{color:#b9e6ef}section,figure{background:#172530;border:1px solid #2b4654;border-radius:12px;padding:18px;margin:16px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#0b1218;padding:14px;border-radius:8px;max-height:55vh;overflow:auto}img{display:block;max-width:100%;max-height:65vh;margin:auto}figure{display:inline-block;vertical-align:top;width:min(46%,520px);box-sizing:border-box}code{color:#bdebdc}.result{font-weight:700;color:${r.ok ? "#9be7bc" : "#ffb7a6"}}</style></head><body><main><h1>最近源码副本改造报告</h1><p>回执 ${esc(r.receipt_id)} · ${esc(r.created_at)}</p><section><h2>结果</h2><p class="result">${r.ok ? "验证通过" : "验证未通过"}</p><p>${esc(r.summary)}</p></section><section><h2>改造文件</h2><ul>${r.files.map(x => `<li><code>${esc(x)}</code></li>`).join("") || "<li>无文件记录</li>"}</ul></section><section><h2>截图</h2>${imageSection("日间预览", data.dayPng)}${imageSection("夜间预览", data.nightPng)}${!data.dayPng && !data.nightPng ? "<p>此报告未附截图。</p>" : ""}</section><section><h2>差异</h2><pre>${esc(r.diff)}</pre></section><section><h2>验证步骤</h2><ol>${r.steps.map(x => `<li>${esc(x)}</li>`).join("") || "<li>无验证步骤记录</li>"}</ol></section><section><h2>接下来</h2><p>此窗口只读展示记录，不运行副本、不写入或合并文件。想继续检查或预览时，回到专属源码副本对话，直接说你想做什么即可，不用编号或记命令。若要采用改动或撤回副本，会先展示相关内容并请你再次确认。</p></section></main></body></html>`;
}
