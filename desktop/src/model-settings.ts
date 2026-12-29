import type { AgentWsClient, ManagedModel, ManagedProvider } from "./api/ws";
import "./model-settings.css";
import { mountLegacyModelSettings } from "./legacy-model-settings";

export type ModelSettingsApi = { openSettings: () => void };
type Provider = ManagedProvider;
type Model = ManagedModel;
type Action = "list" | "save" | "delete" | "test" | "discover";
type ProviderEvent = { type: "providers.state"; request_id: string; error?: string; providers: Provider[]; saved_id?: string; discovered?: string[]; message?: string };
type Draft = Omit<Provider, "id"> & { id: string };
const blankModel = (): Model => ({ id: "", model_id: "", name: "", max_input_tokens: 128000, max_output_tokens: 8192, supports_tool_call: true, supports_image_input: false, supports_reasoning: false, reasoning_effort: "default", enabled: true });
const blankProvider = (): Draft => ({ id: "", name: "", icon: "✦", protocol: "openai", base_url: "", configured: false, source: "", readonly: false, models: [] });
const esc = (value: unknown): string => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
const normalizeBaseUrl = (input: string): string => {
  const value = input.trim().replace(/\/$/, "");
  if (!value) return "";
  try {
    const url = new URL(value.includes("://") ? value : `https://${value}`);
    if (url.pathname === "/" && !url.search && !url.hash) return `${url.origin}/v1`;
  } catch { /* keep partial input editable; validation is surfaced on save */ }
  return value;
};

export function mountModelSettings(client: AgentWsClient): ModelSettingsApi {
  const root = document.createElement("div");
  root.className = "provider-settings-overlay hidden";
  root.innerHTML = `<section class="provider-settings-panel" role="dialog" aria-modal="true" aria-labelledby="provider-title">
    <header class="provider-header"><div><span class="provider-eyebrow">模型与权限　/　连接管理</span><h2 id="provider-title">模型厂商</h2></div><div class="provider-header-actions"><button class="provider-legacy-link" data-action="legacy">旧版密钥管理</button><button class="provider-icon-btn" data-action="close" aria-label="关闭">×</button></div></header>
    <div class="provider-layout"><aside class="provider-sidebar"><div class="provider-search"><span>⌕</span><input type="search" aria-label="搜索厂商和模型" placeholder="搜索厂商、模型"></div><div class="provider-list" id="provider-list"></div><button class="provider-add" data-action="new">＋ 添加厂商</button></aside>
    <main class="provider-main"><div class="provider-content" id="provider-content"></div><footer class="provider-footer"><p id="provider-status" role="status"></p><div class="provider-actions" id="provider-actions"></div></footer></main></div>
  </section>`;
  document.body.append(root);
  const list = root.querySelector<HTMLElement>("#provider-list")!;
  const content = root.querySelector<HTMLElement>("#provider-content")!;
  const footer = root.querySelector<HTMLElement>("#provider-actions")!;
  const status = root.querySelector<HTMLElement>("#provider-status")!;
  let providers: Provider[] = [];
  let selected = "";
  let draft: Draft | null = null;
  let originalUrl = "";
  let key = "";
  let message = "";
  let busy = false;
  let discovered: string[] = [];
  let importSelection = new Set<string>();
  let search = "";
  const pending = new Map<string, { action: Action; providerId: string; saveThenTest: boolean; timer: number }>();
  const openLegacy = mountLegacyModelSettings(client);
  const close = (): void => { root.classList.add("hidden"); key = ""; draft = null; content.replaceChildren(); discovered = []; importSelection.clear(); message = ""; busy = false; for (const [id, item] of pending) { window.clearTimeout(item.timer); pending.delete(id); } };
  const request = (action: Action, providerId = "", provider?: Draft, apiKey?: string, testAfterSave = false): string => {
    const request_id = crypto.randomUUID();
    const timer = window.setTimeout(() => { const item = pending.get(request_id); if (!item) return; pending.delete(request_id); busy = pending.size > 0; message = "请求超时，请检查连接后重试。"; render(); }, 20000);
    pending.set(request_id, { action, providerId, saveThenTest: action === "save" && testAfterSave, timer });
    busy = true;
    const payload: Record<string, unknown> = { type: "providers.manage", request_id, action };
    if (action === "save") { payload.provider = provider; if (apiKey) payload.api_key = apiKey; }
    else if (action === "discover" && apiKey && draft) {
      payload.base_url = normalizeBaseUrl(draft.base_url);
      payload.api_key = apiKey;
    } else if (action !== "list") payload.id = providerId;
    try { client.send(payload); } catch { window.clearTimeout(timer); pending.delete(request_id); busy = false; message = "发送失败，请检查连接。"; }
    render();
    return request_id;
  };
  const current = (): Provider | undefined => providers.find((item) => item.id === selected);
  function renderList(): void {
    const q = search.trim().toLocaleLowerCase();
    const filtered = providers.filter((p) => !q || `${p.name} ${p.id} ${p.models.map((m) => `${m.name} ${m.model_id}`).join(" ")}`.toLocaleLowerCase().includes(q));
    list.innerHTML = filtered.length ? filtered.map((p) => `<button class="provider-list-item ${p.id === selected ? "is-active" : ""}" data-provider="${esc(p.id)}"><span class="provider-avatar" aria-hidden="true">${esc(p.icon && p.icon !== "✦" ? p.icon : Array.from(p.name.trim())[0]?.toUpperCase() || "✦")}</span><span class="provider-list-copy"><strong>${esc(p.name || "未命名厂商")}</strong><small>${p.models.length} 个模型${p.readonly ? " · 兼容" : ""}</small></span><i class="provider-dot ${p.configured ? "is-ready" : ""}"></i></button>`).join("") : `<div class="provider-empty-small">${providers.length ? "没有匹配结果" : "还没有厂商配置"}</div>`;
    list.querySelectorAll<HTMLButtonElement>("[data-provider]").forEach((button) => button.onclick = () => { selected = button.dataset.provider ?? ""; draft = null; key = ""; discovered = []; message = ""; render(); });
  }
  function field(label: string, name: string, value: unknown, type = "text", placeholder = "", editable = false): string {
    return `<label class="provider-field"><span>${label}</span><input data-field="${name}" type="${type}" value="${esc(value)}" placeholder="${esc(placeholder)}" ${!editable ? "disabled" : ""} autocomplete="${type === "password" ? "new-password" : "off"}"></label>`;
  }
  function readDraft(): void {
    if (!draft) return;
    content.querySelectorAll<HTMLInputElement | HTMLSelectElement>("[data-field]").forEach((el) => {
      const name = el.dataset.field as keyof Draft;
      if (name === "protocol") draft!.protocol = el.value as Draft["protocol"];
      else if (name === "name" || name === "icon" || name === "base_url") (draft as any)[name] = el.value;
    });
  }
  function renderEditor(): void {
    const provider = current();
    if (!draft && !provider) { content.innerHTML = `<div class="provider-welcome"><span class="provider-welcome-mark">✦</span><h3>把模型接入你的工作台</h3><p>管理兼容 OpenAI 协议的厂商与模型。密钥仅保存在本机配置中。</p><button class="provider-primary" data-action="new">添加第一个厂商</button></div>`; return; }
    const editing = draft ?? { ...provider!, models: provider!.models.map((m) => ({ ...m })) };
    const isDraft = !!draft;
    const readonly = !isDraft && !!provider?.readonly;
    const editable = isDraft;
    const urlChanged = isDraft && !!provider?.configured && normalizeBaseUrl(editing.base_url) !== normalizeBaseUrl(originalUrl);
    content.innerHTML = `<div class="provider-editor-head"><div><span class="provider-eyebrow">${isDraft && !provider ? "添加连接" : readonly ? "兼容配置" : "连接配置"}</span><h3>${esc(editing.name || (isDraft ? "新建厂商" : "厂商设置"))}</h3></div>${readonly ? `<span class="provider-legacy-pill">只读兼容</span>` : ""}</div>
      ${readonly ? `<div class="provider-notice">这是旧密钥管理入口中的兼容厂商。可复制后独立配置；复制不会携带密钥。</div>` : ""}
      <div class="provider-form-grid">${field("显示名称", "name", editing.name, "text", "例如：团队网关", editable)}${field("图标", "icon", editing.icon, "text", "✦", editable)}
      <label class="provider-field"><span>协议</span><select data-field="protocol" ${!editable ? "disabled" : ""}><option value="openai" ${editing.protocol === "openai" ? "selected" : ""}>OpenAI 兼容</option><option value="deepseek" ${editing.protocol === "deepseek" ? "selected" : ""}>DeepSeek</option></select></label>
      ${field("API 根地址", "base_url", editing.base_url, "url", "https://api.example.com", editable)}</div>
      <p class="provider-help">仅填写域名会自动补为 <code>/v1</code>；包含路径时按原 API 根地址使用，也可填写完整的 <code>/chat/completions</code> 地址。</p>
      ${urlChanged ? `<div class="provider-warning">地址已变更。为避免新地址误用旧凭据，请重新输入 API Key 后保存。</div>` : ""}
      ${!readonly ? `<div class="provider-key-row"><label class="provider-field"><span>API Key ${provider?.configured && !urlChanged ? "· 留空保持不变" : ""}</span><input data-key type="password" ${!editable ? "disabled" : ""} autocomplete="new-password" placeholder="${urlChanged ? "地址变更后必须重新填写" : provider?.configured ? "输入新 Key 以替换" : "粘贴 API Key"}"></label><span class="provider-key-state">${provider?.configured ? "● 已配置" : "○ 未配置"}</span></div>` : ""}
      <section class="provider-model-section"><div class="provider-section-head"><div><h4>模型目录</h4><p>填写 API 地址和密钥即可拉取，导入后再保存。</p></div><div class="provider-section-actions">${!readonly ? `<button class="provider-secondary" data-action="model-add">＋ 手动添加</button><button class="provider-secondary" data-action="discover" ${provider?.configured ? "" : "disabled"}>拉取模型</button>` : ""}</div></div>
      ${discovered.length && !readonly ? `<div class="provider-import"><div class="provider-import-head"><strong>发现 ${discovered.length} 个可导入模型</strong><button class="provider-link" data-action="import-all">全选</button></div><div class="provider-import-list">${discovered.map((id) => `<label><input type="checkbox" data-discovered="${esc(id)}" ${importSelection.has(id) ? "checked" : ""}><span>${esc(id)}</span></label>`).join("")}</div><button class="provider-primary provider-import-button" data-action="import">导入选中模型（${importSelection.size}）</button></div>` : ""}
      <div class="provider-model-list">${editing.models.map((model, index) => modelRow(model, index, !editable)).join("") || `<div class="provider-model-empty">尚无模型。你可以稍后手动添加或从 API 拉取。</div>`}</div></section>`;
    content.querySelectorAll<HTMLInputElement | HTMLSelectElement>("[data-field]").forEach((el) => el.addEventListener("input", () => { readDraft(); renderList(); }));
    const password = content.querySelector<HTMLInputElement>("[data-key]");
    const refreshDiscovery = () => {
      const url = normalizeBaseUrl(editing.base_url);
      const saved = !!provider?.configured && url === normalizeBaseUrl(provider.base_url);
      const ready = !!url && (!!key.trim() || saved);
      const button = content.querySelector<HTMLButtonElement>('[data-action="discover"]');
      if (button) {
        button.disabled = !ready;
        button.title = ready ? "从当前地址获取模型，不保存配置" : "请填写 API 地址和密钥";
      }
      const state = content.querySelector<HTMLElement>(".provider-key-state");
      if (state) state.textContent = key.trim() ? "● 已填写，未保存" : saved ? "● 已配置" : "○ 待填写";
    };
    if (password) password.value = key;
    refreshDiscovery();
    const invalidateList = () => {
      discovered = [];
      importSelection.clear();
      content.querySelector('.provider-import')?.remove();
      refreshDiscovery();
    };
    content.querySelector('[data-field="base_url"]')?.addEventListener('input', invalidateList);
    password?.addEventListener("input", (event) => { key = (event.target as HTMLInputElement).value; invalidateList(); });
    content.querySelectorAll<HTMLInputElement>("[data-model-field]").forEach((el) => el.addEventListener("input", () => updateModel(el)));
    content.querySelectorAll<HTMLInputElement>("[data-discovered]").forEach((el) => el.addEventListener("change", () => { const id = el.dataset.discovered!; el.checked ? importSelection.add(id) : importSelection.delete(id); renderEditor(); }));
  }
  function modelSummary(model: Model): string {
    const limit = Number(model.max_input_tokens);
    const tags = [model.enabled ? '已启用' : '已停用', limit > 0 ? '输入 ' + limit.toLocaleString('zh-CN') + ' tokens' : '输入上限未设',
      model.supports_tool_call && '工具', model.supports_image_input && '图像', model.supports_reasoning && '推理'];
    return '<strong>' + esc(model.name || model.model_id || '新模型') + '</strong>' + tags.filter(Boolean).map(tag => '<span>' + tag + '</span>').join('');
  }
  function modelRow(model: Model, index: number, readonly: boolean): string {
    return `<article class="provider-model-card"><div class="provider-model-top"><div class="provider-summary">${modelSummary(model)}</div>${!readonly ? `<button class="provider-link provider-remove-model" data-remove-model="${index}">移除</button>` : ""}</div><div class="provider-model-grid">
      ${modelInput("模型 ID", "model_id", model.model_id, index, "例如：gpt-4.1-mini", "text", readonly || !draft)}${modelInput("显示名称", "name", model.name, index, "名称", "text", readonly || !draft)}${modelInput("输入上限", "max_input_tokens", model.max_input_tokens, index, "128000", "number", readonly || !draft)}${modelInput("输出上限", "max_output_tokens", model.max_output_tokens, index, "8192", "number", readonly || !draft)}
      </div><div class="provider-model-flags">${flag("启用", "enabled", model.enabled, index)}${flag("工具调用", "supports_tool_call", model.supports_tool_call, index)}${flag("图像输入", "supports_image_input", model.supports_image_input, index)}${flag("推理", "supports_reasoning", model.supports_reasoning, index)}<label class="provider-effort">推理强度<select data-model-field="reasoning_effort" data-index="${index}" ${readonly || !draft || !model.supports_reasoning ? "disabled" : ""}>${["default", "low", "medium", "high"].map((v) => `<option value="${v}" ${model.reasoning_effort === v ? "selected" : ""}>${({default:"跟随会话",low:"低",medium:"中",high:"高"} as Record<string,string>)[v]}</option>`).join("")}</select></label></div></article>`;
  }
  function modelInput(label: string, prop: string, value: unknown, index: number, placeholder: string, type = "text", disabled = false): string { return `<label class="provider-field"><span>${label}</span><input data-model-field="${prop}" data-index="${index}" type="${type}" value="${esc(value)}" placeholder="${placeholder}" ${disabled ? "disabled" : ""}></label>`; }
  function flag(label: string, prop: string, value: boolean, index: number): string { return `<label class="provider-toggle"><input type="checkbox" data-model-field="${prop}" data-index="${index}" ${draft ? "" : "disabled"} ${value ? "checked" : ""}><span>${label}</span></label>`; }
  function updateModel(el: HTMLInputElement | HTMLSelectElement): void {
    if (!draft) { const p = current(); if (!p || p.readonly) return; draft = { ...p, models: p.models.map((m) => ({ ...m })) }; originalUrl = p.base_url; }
    const model = draft.models[Number(el.dataset.index)]; if (!model) return;
    const prop = el.dataset.modelField as keyof Model;
    if (prop === "supports_reasoning") {
      const effort = el.closest("article")?.querySelector<HTMLSelectElement>("[data-model-field=reasoning_effort]");
      if (effort) effort.disabled = !(el as HTMLInputElement).checked;
    }
    if (prop === "enabled" || prop.startsWith("supports_")) (model as any)[prop] = (el as HTMLInputElement).checked;
    else if (prop === "max_input_tokens" || prop === "max_output_tokens") (model as any)[prop] = Math.max(0, Number(el.value) || 0);
    else (model as any)[prop] = el.value;
    const summary = el.closest('article')?.querySelector('.provider-summary');
    if (summary) summary.innerHTML = modelSummary(model);
  }
  function render(): void {
    renderList(); renderEditor();
    list.inert = busy;
    content.inert = busy;
    root.querySelector<HTMLButtonElement>(".provider-add")!.disabled = busy;
    status.textContent = message; status.className = message.toLowerCase().includes("失败") || message.toLowerCase().includes("请") ? "is-error" : "";
    footer.innerHTML = "";
    const p = current();
    if (draft) {
      const cancel = button("取消", "cancel", busy); footer.append(cancel);
      const save = button(busy ? "处理中…" : "保存", "save", busy); footer.append(save);
      if (!p?.readonly) footer.append(button("保存并测试", "save-test", busy));
    } else if (p) {
      if (!p.readonly) footer.append(button("编辑配置", "edit", busy));
      if (!p.readonly) { footer.append(button("测试连接", "test", busy || !p.configured), button("删除", "delete", busy)); }
      footer.append(button("复制配置", "clone", busy));
    }
  }
  function button(text: string, action: string, disabled = false): HTMLButtonElement { const b = document.createElement("button"); b.type = "button"; b.className = action === "save" || action === "save-test" ? "provider-primary" : action === "delete" ? "provider-danger" : "provider-secondary"; b.textContent = text; b.dataset.action = action; b.disabled = disabled; return b; }
  function addModel(model = blankModel()): void { if (!draft) { const p = current(); if (p && !p.readonly) { draft = { ...p, models: p.models.map((m) => ({ ...m })) }; originalUrl = p.base_url; } else draft = blankProvider(); } draft.models.push(model); render(); }
  root.addEventListener("click", (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>("[data-action], [data-remove-model]"); if (!target) { if (event.target === root) close(); return; }
    const action = target.dataset.action;
    if (action === "close") close();
    else if (action === "legacy") { close(); openLegacy.openSettings(); }
    else if (action === "new") { discovered = []; importSelection.clear(); selected = ""; draft = blankProvider(); originalUrl = ""; key = ""; message = ""; render(); }
    else if (action === "cancel") { discovered = []; importSelection.clear(); draft = null; key = ""; message = ""; render(); }
    else if (action === "model-add") addModel();
    else if (target.dataset.removeModel !== undefined && draft) { draft.models.splice(Number(target.dataset.removeModel), 1); render(); }
    else if (action === "clone") { const p = current()!; selected = ""; draft = { ...p, id: "", name: `${p.name}（副本）`, configured: false, source: "", readonly: false, models: p.models.map((m) => ({ ...m, id: "" })) }; originalUrl = ""; key = ""; message = "已复制配置；密钥不会复制。"; render(); }
    else if (action === "edit") { const p = current()!; draft = { ...p, models: p.models.map((m) => ({ ...m })) }; originalUrl = p.base_url; key = ""; message = ""; render(); }
    else if (action === "delete") { const p = current()!; if (confirm(`确定删除「${p.name}」及其模型配置吗？`)) request("delete", p.id); }
    else if (action === "test") { const p = current()!; message = "正在通过 GET /models 测试连接…"; request("test", p.id); render(); }
    else if (action === "discover") {
      const p = current();
      readDraft();
      message = "正在拉取模型列表…";
      if (draft && key.trim()) request("discover", "", undefined, key.trim());
      else if (p?.configured && !p.readonly && (!draft || normalizeBaseUrl(draft.base_url) === normalizeBaseUrl(p.base_url))) request("discover", p.id);
      else { message = "请填写 API 地址和密钥。"; render(); }
    }
    else if (action === "save" || action === "save-test") {
      readDraft(); if (!draft) return;
      const name = draft.name.trim(); const url = normalizeBaseUrl(draft.base_url); const urlChanged = !!current()?.configured && url !== normalizeBaseUrl(originalUrl);
      const apiKey = content.querySelector<HTMLInputElement>("[data-key]")?.value.trim() || "";
      if (!name || !url) { message = "请填写厂商名称和 API 地址。"; render(); return; }
      if (urlChanged && !apiKey) { message = "API 地址已变更，请重新填写 API Key。"; render(); return; }
      key = apiKey;
      draft.name = name; draft.base_url = url;
      for (const model of draft.models) { model.model_id = model.model_id.trim(); if (!model.model_id) { message = "每个模型都必须填写模型 ID。"; render(); return; } if (!model.name.trim()) model.name = model.model_id; }
      message = "正在保存…";
      request("save", draft.id, draft, key || undefined, action === "save-test");
    }
    else if (action === "import-all") { importSelection = new Set(discovered); render(); }
    else if (action === "import" && draft) { for (const id of importSelection) if (!draft.models.some((m) => m.model_id === id)) draft.models.push({ ...blankModel(), model_id: id, name: id }); discovered = []; importSelection.clear(); render(); }
  });
  root.querySelector<HTMLInputElement>(".provider-search input")!.addEventListener("input", (event) => { search = (event.target as HTMLInputElement).value; renderList(); });
  const unsubscribe = client.onEvent((raw) => {
    const event = raw as ProviderEvent; if (event.type !== "providers.state") return;
    const item = pending.get(event.request_id); if (!item) return;
    window.clearTimeout(item.timer); pending.delete(event.request_id); busy = pending.size > 0;
    if (event.error) message = `操作失败：${event.error}`;
    else {
      providers = event.providers ?? providers;
      if (item.action === "list") {
        selected = providers[0]?.id ?? "";
        message = event.message ?? "";
      }
      else if (item.action === "save") { const saved = providers.find((p) => p.id === event.saved_id) ?? providers.find((p) => p.id === item.providerId) ?? providers.find((p) => p.name === draft?.name); if (saved) { selected = saved.id; originalUrl = saved.base_url; } const wantsTest = item.saveThenTest; draft = null; key = ""; message = event.message ?? "配置已保存"; if (wantsTest && saved && !saved.readonly) { request("test", saved.id); message = "已保存，正在通过 GET /models 测试连接…"; } }
      else if (item.action === "delete") { selected = ""; draft = null; message = event.message ?? "厂商已删除"; }
      else if (item.action === "test") message = event.message ?? "连接测试完成";
      else if (item.action === "discover") { discovered = [...new Set(event.discovered ?? [])]; importSelection = new Set(); message = event.message ?? `发现 ${discovered.length} 个模型`; if (discovered.length && !draft) { const p = current(); if (p) { draft = { ...p, models: p.models.map((m) => ({ ...m })) }; originalUrl = p.base_url; } } }
    }
    render();
  });
  root.addEventListener("keydown", event => {
    if (event.key === "Escape") { event.stopPropagation(); close(); }
  });
  void unsubscribe;

  return { openSettings(): void { root.classList.remove("hidden"); selected = ""; draft = null; key = ""; message = "正在读取厂商配置…"; request("list"); root.querySelector<HTMLInputElement>(".provider-search input")?.focus(); } };
}