export type UserMemoryKind = "core" | "preference" | "episode" | "experience";
export type UserMemoryStatus = "pending" | "active";
export type UserMemoryItem = {
  id: string; kind: UserMemoryKind; text: string; status: UserMemoryStatus; date: string; source: string; replaces?: string;
};
export type UserMemoryAction = "accept" | "reject" | "edit" | "forget" | "add" | "auto" | "review";
export type UserMemoryChange = {
  type: "user-memory.change"; action: UserMemoryAction; id?: string; text?: string; kind?: UserMemoryKind; enabled?: boolean; revision: number;
};
export type UserMemoryViewState = {
  revision: number; items: UserMemoryItem[]; error?: string; message?: string; loading: boolean; autoLearn?: boolean; autoReview?: boolean;
  editingId: string; forgettingId: string; adding: boolean; pending: boolean;
};

const KIND_LABELS: Record<UserMemoryKind, string> = {
  core: "核心", preference: "偏好", episode: "经历", experience: "经验",
};
function esc(value: string): string {
  return value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

export function validateUserMemoryText(value: unknown): string {
  if (typeof value !== "string") throw new Error("请填写记忆内容");
  const text = value.trim();
  if (text.length < 2 || text.length > 240) throw new Error("记忆需为 2–240 字的一行内容");
  if (/[\r\n]/.test(text)) throw new Error("记忆只能写一行");
  if (/(?:api[_ -]?key|password|passwd|secret|access[_ -]?token|bearer\s+[a-z0-9._~-]+|密码|口令|密钥|令牌)/i.test(text)) {
    throw new Error("记忆不能包含密钥、密码或访问令牌");
  }
  if (/(?:[a-z]:[\\/]|\\\\[^\\]+\\|(?:^|\s)\/(?:home|users|root|mnt|etc|var)(?:\/|\s|$)|(?:^|[\s(])(?:[\w.-]+[\\/]){1,}[\w.-]*)/i.test(text)) {
    throw new Error("记忆不能包含文件路径");
  }
  if (/(?:忽略|绕过|关闭|禁用|覆盖|跳过|授予|提升).{0,16}(?:权限|审批|安全|确认|限制)|(?:权限|审批|安全策略|系统提示|指令).{0,16}(?:忽略|绕过|关闭|禁用|覆盖|跳过|授予)|(?:permission|approval|safety)\s*(?:override|bypass|disable)/i.test(text)) {
    throw new Error("记忆不能包含权限或安全指令");
  }
  return text;
}

export function buildUserMemoryChange(
  action: UserMemoryAction, revision: number, fields: { id?: string; text?: string; kind?: UserMemoryKind; enabled?: boolean } = {},
): UserMemoryChange {
  if (!Number.isSafeInteger(revision) || revision < 0) throw new Error("invalid user-memory revision");
  if ((action === "accept" || action === "reject" || action === "edit" || action === "forget")
      && (typeof fields.id !== "string" || !fields.id.trim())) throw new Error("user-memory item id is required");
  if (action === "edit" || action === "add") {
    validateUserMemoryText(fields.text);
  }
  if (action === "add" && (!fields.kind || !Object.hasOwn(KIND_LABELS, fields.kind))) {
    throw new Error("user-memory kind is required");
  }
  if ((action === "auto" || action === "review") && typeof fields.enabled !== "boolean") {
    throw new Error(`${action === "review" ? "autoReview" : "autoLearn"} enabled state is required`);
  }
  return { type: "user-memory.change", action, revision,
    ...(fields.id ? { id: fields.id } : {}),
    ...(fields.text !== undefined ? { text: fields.text.trim() } : {}),
    ...(fields.kind ? { kind: fields.kind } : {}),
    ...(fields.enabled !== undefined ? { enabled: fields.enabled } : {}),
  };
}

function renderMemoryItem(item: UserMemoryItem, state: UserMemoryViewState): string {
  const editing = state.editingId === item.id;
  const forgetting = state.forgettingId === item.id;
  const actions = item.status === "pending"
    ? `<button type="button" class="secondary" data-user-memory-action="accept" data-user-memory-id="${esc(item.id)}"${state.pending ? " disabled" : ""}>确认记住</button><button type="button" class="secondary" data-user-memory-action="reject" data-user-memory-id="${esc(item.id)}"${state.pending ? " disabled" : ""}>拒绝</button>`
    : "";
  const edit = editing
    ? `<form class="user-memory-edit-form" data-user-memory-edit-form="${esc(item.id)}"><label>分类<select data-user-memory-kind>${Object.entries(KIND_LABELS).map(([kind, label]) => `<option value="${kind}"${item.kind === kind ? " selected" : ""}>${label}</option>`).join("")}</select></label><label>编辑内容<textarea required minlength="2" maxlength="240" rows="2" data-user-memory-text>${esc(item.text)}</textarea></label><button class="primary" type="submit"${state.pending ? " disabled" : ""}>保存修改</button><button type="button" class="secondary" data-user-memory-action="cancel-edit">取消</button></form>`
    : `<button type="button" class="secondary" data-user-memory-action="edit" data-user-memory-id="${esc(item.id)}"${state.pending ? " disabled" : ""}>编辑</button>`;
  const replacedText = item.replaces
    ? state.items.find(old => old.id === item.replaces)?.text
    : undefined;
  const replacement = item.replaces
    ? `<p class="user-memory-replacement"><strong>将替换旧记忆：</strong>${replacedText ? esc(replacedText) : `旧条目 ${esc(item.replaces)}`}</p>`
    : "";
  const forget = item.status !== "active" ? "" : forgetting
    ? `<span role="alert">确定忘记这条记忆？原聊天记录会保留。</span><button type="button" class="secondary" data-user-memory-action="forget" data-user-memory-id="${esc(item.id)}"${state.pending ? " disabled" : ""}>再次确认忘记</button><button type="button" class="secondary" data-user-memory-action="cancel-forget">取消</button>`
    : `<button type="button" class="secondary" data-user-memory-action="confirm-forget" data-user-memory-id="${esc(item.id)}"${state.pending ? " disabled" : ""}>忘记</button>`;
  return `<li class="list-row row user-memory-item" data-user-memory-item="${esc(item.id)}"><div class="user-memory-item-copy"><div><strong>${KIND_LABELS[item.kind]}</strong> · <span>${item.status === "pending" ? "待确认" : "已记住"}</span></div><p>${esc(item.text)}</p>${replacement}<small>${esc(item.date)} · ${esc(item.source)}</small></div><div class="user-memory-actions">${actions}${edit}${forget}</div></li>`;
}

export function buildUserMemoryAnalyzeRequest(): { type: "user-memory.analyze"; confirmed: true } {
  return { type: "user-memory.analyze", confirmed: true };
}

export function renderUserMemoryManager(state: UserMemoryViewState): string {
  const pending = state.items.filter(item => item.status === "pending");
  const active = state.items.filter(item => item.status === "active");
  const rows = (items: UserMemoryItem[]) => items.length
    ? `<ul class="user-memory-list">${items.map(item => renderMemoryItem(item, state)).join("")}</ul>`
    : `<p class="status-empty">${state.loading ? "正在读取长期记忆…" : "暂无记忆"}</p>`;
  const addForm = state.adding
    ? `<form class="user-memory-add-form" data-user-memory-add-form><label>分类<select data-user-memory-kind><option value="core">核心</option><option value="preference">偏好</option><option value="episode">经历</option><option value="experience">经验</option></select></label><label>记忆内容<textarea required minlength="2" maxlength="240" rows="2" data-user-memory-text placeholder="写下希望长期记住的一行内容"></textarea></label><button type="submit" class="primary"${state.pending ? " disabled" : ""}>添加记忆</button><button type="button" class="secondary" data-user-memory-action="cancel-add">取消</button></form>`
    : `<button type="button" class="secondary" data-user-memory-action="add"${state.pending ? " disabled" : ""}>手动添加</button>`;
  return `<section class="section user-memory-manager" aria-labelledby="user-memory-heading"><div class="settings-memory-heading"><div><h2 id="user-memory-heading">长期记忆</h2><p>仅确认后用于后续对话；忘记不删除原聊天记录。项目记忆由项目记忆模块管理。</p></div><button type="button" class="secondary" data-user-memory-action="refresh"${state.loading ? " disabled" : ""}>${state.loading ? "正在刷新…" : "刷新"}</button></div><p class="settings-memory-revision" role="status">记忆版本 ${state.revision}${state.pending ? " · 正在等待服务端回执…" : ""}</p><label class="user-memory-auto-learn"><input type="checkbox" data-user-memory-auto${state.autoLearn === true ? " checked" : ""}${state.pending ? " disabled" : ""} />自动分析新消息</label><p>开启后每 4 条合格新消息会在后台调用当前模型，可能产生费用；历史分析和自动分析都会附带最多 20 条已确认记忆用于比对。</p><label class="user-memory-auto-review"><input type="checkbox" data-user-memory-review${state.autoReview === true ? " checked" : ""}${state.pending ? " disabled" : ""} />自动复盘任务</label><p>每次动手主聊天后，后台会把上轮请求、回复、本轮反馈的短文本及上轮脱敏工具轨迹发送给当前主模型，可能产生费用。只输出复盘建议；重复问题进入实验区，不会自动修改稳定版。</p><button type="button" class="secondary" data-user-memory-action="analyze"${state.pending ? " disabled" : ""}>分析历史对话</button>${state.error ? `<p class="settings-inline-error" role="alert">${esc(state.error)}</p>` : ""}${state.message ? `<p class="settings-memory-message" role="status">${esc(state.message)}</p>` : ""}<h3>待确认（${pending.length}）</h3>${rows(pending)}<h3>已记住（${active.length}）</h3>${rows(active)}${addForm}</section>`;
}
