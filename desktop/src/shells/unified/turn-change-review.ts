import { AgentWsClient, type ServerEvent } from "../../api/ws";

export interface TurnDiffFile { path: string; status: "added" | "modified" | "deleted"; before_hash: string | null; after_hash: string | null; diff: string }
export interface TurnDiffTest { name: string; status: "passed" | "failed" | "unknown"; duration_ms: number; exit_code: number | null; detail: string }
export interface TurnDiffConflict { path: string; reason: string }
const esc = (s: string) => s.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
const uuid = () => crypto.randomUUID();

/** A top-layer review dialog; it never resizes or reflows the chat transcript. */
export function mountTurnChangeReview(options: {
  client: AgentWsClient;
  getSessionId: () => string;
  confirm?: (message: string) => boolean;
}): { handleEvent: (event: ServerEvent) => boolean; dispose: () => void } {
  const dialog = document.createElement("dialog");
  dialog.className = "turn-change-review";
  dialog.setAttribute("aria-label", "本回合文件差异与撤销");
  document.body.append(dialog);
  let active: { requestId: string; sessionId: string; turnId: string } | null = null;
  let files: TurnDiffFile[] = [];
  let tests: TurnDiffTest[] | null = null;
  let conflicts: TurnDiffConflict[] = [];
  let status = "";
  let busy = false;
  let timeout = 0;
  const reason = (code: string) => ({
    write_denied_failed_or_postcheck_mismatch: '写入未获授权、执行失败或恢复后内容不符',
    trash_denied_failed_or_postcheck_mismatch: '未能确认文件已移入回收站',
    'external or noncanonical project root is not eligible for turn undo': '仅支持内置工作区项目',
    changed_outside_authorized_tool_between_writes: '两次写入之间文件被其他操作修改，无法安全撤销',
    could_not_verify_post_write: '写入后无法核对文件内容，已排除',
    changed_since_turn: '文件后来被修改过',
    not_in_turn: '本轮没有记录该文件',
    write_permission_denied_or_failed: '未获写入授权或写入失败',
    trash_permission_denied_or_failed: '无法移入回收站',
    binary_restore_not_supported_by_write_text: '暂不支持恢复二进制文件',
    'turn history not found': '本轮暂无记录，若仍在执行请稍后再看',
    'turn history is unavailable or corrupt': '本轮变更记录不可用或已损坏',
    'turn history is invalid': '本轮变更记录格式无效',
    '项目目录已变化，不能使用此前的改动记录': '项目目录已变化，不能沿用旧的改动记录',
    'invalid or stale session request': '会话或请求已失效，请重新打开本轮差异',
    'current Agent is not bound to the active Session': '当前会话绑定已变化，请重新打开本轮差异',
    conflict: '文件与本轮记录不一致',
    changed: '文件已在本轮之后发生变化',
  } as Record<string, string>)[code] ?? code;
  const labels = { added: '新增', modified: '修改', deleted: '删除' };
  const diffHtml = (diff: string) => diff.split('\n').map(line => {
    const kind = line.startsWith('+') ? 'ins' : line.startsWith('-') ? 'del' : line.startsWith('@@') ? 'range' : 'line';
    return `<span class="diff-${kind}">${esc(line)}</span>`;
  }).join('\n');
  const render = () => {
    const cards = files.map((file) => `<article class="turn-change-file"><header><strong>${esc(file.path)}</strong><span>${labels[file.status]}</span></header><details class="turn-change-hashes"><summary>版本指纹</summary><code>之前 ${esc(file.before_hash || "不存在")}</code><code>之后 ${esc(file.after_hash || "不存在")}</code></details><pre>${diffHtml(file.diff || "此文件无法作为文本显示；哈希仍可核对。")}</pre><button type="button" data-turn-undo-file="${esc(file.path)}">确认撤销此文件</button></article>`).join("");
    const testReport = tests === null ? "" : '<section class="turn-change-tests" aria-label="测试报告"><h3>测试报告</h3>' + (tests.length ? '<ul>' + tests.map(test => '<li class="is-' + (test.status === 'passed' || test.status === 'failed' ? test.status : 'unknown') + '"><div><strong>' + esc(test.name) + '</strong><span>' + (test.status === 'passed' ? '通过' : test.status === 'failed' ? '失败' : '未知') + '</span></div><small>耗时 ' + Math.max(0, Number.isFinite(test.duration_ms) ? test.duration_ms : 0) + ' ms · 退出码 ' + (test.exit_code === null ? '未提供' : String(test.exit_code)) + '</small>' + (test.detail ? '<pre>' + esc(test.detail) + '</pre>' : '') + '</li>').join('') + '</ul>' : '<p>本回合没有测试报告。</p>') + '</section>';
    const conflictReport = conflicts.length ? '<section class="turn-change-conflicts" role="status"><h3>冲突与跳过</h3><ul>' + conflicts.map(item => '<li><code>' + esc(item.path) + '</code><span>' + esc(reason(item.reason)) + '</span></li>').join('') + '</ul></section>' : '';
    dialog.innerHTML = `<form method="dialog"><button class="turn-change-close" aria-label="关闭">×</button></form><h2>本回合改动与测试</h2><p>仅列出本轮通过文件工具记录的改动。撤销会跳过后来改过的文件。</p><div class="turn-change-files">${cards || (busy ? "" : "<p>暂无可显示的改动</p>")}${testReport}${conflictReport}</div><footer><span role="status">${esc(status)}</span><button type="button" data-turn-undo-all ${files.length ? "" : "disabled"}>确认撤销整轮</button></footer>`;
    if (busy) dialog.querySelectorAll<HTMLButtonElement>('[data-turn-undo-all],[data-turn-undo-file]').forEach(b => b.disabled = true);
  };
  const send = (payload: Record<string, unknown>) => {
    busy = true; render(); window.clearTimeout(timeout);
    const fail = () => { busy = false; active = null; files = []; status = '未收到回执，请重新打开核对文件状态。'; render(); };
    try { options.client.send(payload); timeout = window.setTimeout(fail, 90000); } catch { fail(); }
  };
  const requestDiff = (turnId: string) => {
    const sessionId = options.getSessionId();
    if (!sessionId || !turnId) return;
    const requestId = uuid(); active = { requestId, sessionId, turnId }; files = []; tests = null; conflicts = []; status = "正在读取本回合差异…"; render(); dialog.showModal();
    send({ type: "project.turn.diff", request_id: requestId, session_id: sessionId, turn_id: turnId });
  };
  const doUndo = (path?: string) => {
    if (busy) return;
    if (!active || active.sessionId !== options.getSessionId()) { status = "会话已切换，请重新读取差异。"; render(); return; }
    const prompt = path ? `确认撤销本回合对“${path}”的变更？如果文件已被后续修改，服务端会跳过，不覆盖新内容。` : `确认撤销本回合全部 ${files.length} 个文件变更？存在后续修改的文件会被跳过。`;
    if (!(options.confirm ?? window.confirm)(prompt)) return;
    const requestId = uuid(); active = { ...active, requestId }; status = "已提交确认，等待安全检查与结果…"; render();
    send({ type: "project.turn.undo", request_id: requestId, session_id: active.sessionId, turn_id: active.turnId, ...(path ? { path } : {}), confirm: true });
  };
  const click = (event: MouseEvent) => {
    const target = event.target instanceof Element ? event.target : null; if (!target) return;
    const open = target.closest<HTMLElement>("[data-action='turn-change-review']");
    if (open?.dataset.turnId && !dialog.open) { requestDiff(open.dataset.turnId); return; }
    if (!dialog.contains(target)) return;
    const one = target.closest<HTMLElement>("[data-turn-undo-file]"); if (one?.dataset.turnUndoFile) { doUndo(one.dataset.turnUndoFile); return; }
    if (target.closest("[data-turn-undo-all]")) doUndo();
  };
  document.addEventListener("click", click);
  const handleEvent = (event: ServerEvent): boolean => {
    if (event.type === 'confirm.request' && dialog.open) dialog.close();
    if (active && active.sessionId !== options.getSessionId()) {
      dialog.close(); active = null; window.clearTimeout(timeout); files = []; busy = false;
    }
    if (!active || !("request_id" in event) || event.request_id !== active.requestId || !("session_id" in event) || event.session_id !== active.sessionId) return false;
    if (event.type !== 'project.turn.diff.result' && event.type !== 'project.turn.undo.result') return false;
    if (event.turn_id !== active.turnId) return true;
    busy = false; window.clearTimeout(timeout);
    if (!dialog.open && event.type === "project.turn.undo.result") dialog.showModal();
    if (event.error) { status = `未能完成操作 · ${reason(event.error)}`; render(); return true; }
    if (event.type === "project.turn.diff.result") {
      files = event.files.filter((file) => typeof file.path === "string" && ["added", "modified", "deleted"].includes(file.status));
      tests = event.tests ?? [];
      conflicts = event.conflicts ?? [];
      status = `${files.length} 个文件；撤销操作需单独确认。`; render(); return true;
    }
    if (event.type === "project.turn.undo.result") {
      conflicts = event.conflicts;
      status = `${event.ok ? "撤销完成" : "部分撤销"}：已恢复 ${event.restored.length} 个；${event.conflicts.length} 个跳过/冲突。`;
      files = files.filter((file) => !event.restored.includes(file.path)); render(); return true;
    }
    return false;
  };
  return { handleEvent, dispose: () => { window.clearTimeout(timeout); document.removeEventListener("click", click); dialog.remove(); } };
}
