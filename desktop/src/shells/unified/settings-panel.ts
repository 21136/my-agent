import type { LlmModelListItem, LlmRoleModelPreferences, WebSearchProvider } from "../../api/ws";
import type { McpSettingsState } from "./mcp-settings";
import { renderChatAppearanceControls } from "./chat-appearance.ts";
import { renderUserMemoryManager, type UserMemoryViewState } from "./user-memory.ts";
/** Settings content is independent of chat rendering and the backend transport. */
export const SETTINGS_SECTIONS = [
  { id: 'appearance', label: '外观与阅读', description: '舒服的界面，刚刚好的阅读节奏。' },
  { id: 'companion', label: '专属搭档', description: '熟悉的名字，你们自己的默契。' },
  { id: 'models', label: '模型与权限', description: '能力从哪里来，边界由你决定。' },
  { id: 'runtime', label: '运行环境', description: '偶尔整理一下，继续轻装上阵。' },
] as const;
export type SettingsSection = typeof SETTINGS_SECTIONS[number]['id'];
export function isSettingsSection(value: string | undefined): value is SettingsSection {
  return SETTINGS_SECTIONS.some(section => section.id === value);
}
function esc(value: string): string {
  return value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}
export function renderSettingsSidebar(section: SettingsSection = 'appearance'): string {
  return `<nav class="settings-category-nav" aria-label="设置分类">${SETTINGS_SECTIONS.map(item =>
    `<button type="button" data-settings-section="${item.id}"${section === item.id ? ' aria-current="page"' : ''}>${item.label}</button>`
  ).join('')}</nav><button type="button" class="settings-back-chat" data-action="settings-back-chat">← <span>返回聊天</span></button><p class="settings-device-note">偏好留在本机，陪伴始终如一。</p>`;
}
export type ApprovalMode = "manual" | "auto" | "full" | "unrestricted";
export interface SettingsPaneData {
  section: SettingsSection;
  partnerName: string;
  nicknameDraft: string;
  avatarSrc: string;
  daysTogether: number;
  theme: 'light' | 'dark';
  inactiveTerminals: number;
  stoppedServices: number;
  /** Trusted markup from the existing font control, never user input. */
  fontControlHtml: string;
  feedback: string;
  roleModels: { preferences: LlmRoleModelPreferences; models: LlmModelListItem[]; pendingRole: "main" | "subagent" | ""; error: string };
  webSearch?: { provider: WebSearchProvider; known: boolean; pending: boolean; error: string };
  autoRecognition: { enabled: boolean; pending: boolean; available: boolean; error: boolean };
  hostRoots?: Array<{ id: string; label: string; read: boolean; write: boolean; execute?: boolean }>;
  approvalPolicy?: { mode: ApprovalMode; savedMode?: ApprovalMode; known?: boolean; pending: boolean; available: boolean; error: boolean; message?: string };
  mcpSettings?: McpSettingsState;
  userMemory?: UserMemoryViewState;
}
const count = (value: number): number => Number.isFinite(value) ? Math.max(0, Math.floor(value)) : 0;
export function renderSettingsPane(data: SettingsPaneData): string {
  const section = SETTINGS_SECTIONS.find(item => item.id === data.section) || SETTINGS_SECTIONS[0];
  const name = esc(data.partnerName), avatar = esc(data.avatarSrc);
  let body = '';
  if (section.id === 'appearance') {
    body = `<section class="section" aria-labelledby="settings-theme-heading"><div class="section-heading"><h2 id="settings-theme-heading">界面主题</h2><span class="muted">亮暗主题</span></div>
      <div class="theme-options" role="radiogroup" aria-label="界面主题">${(['light', 'dark'] as const).map(theme => `<label class="theme-option"><input type="radio" name="settings-theme" data-settings-theme="${theme}" value="${theme}"${data.theme === theme ? ' checked' : ''} /><span class="theme-mini${theme === 'dark' ? ' is-dark' : ''}" aria-hidden="true"><span class="theme-mini-side"><img src="${avatar}" alt="" /><i class="mini-nav-dot"></i><i class="mini-nav-dot"></i></span><span class="theme-mini-chat"><span class="mini-name">${name}</span><span class="mini-bubble">${theme === 'light' ? '湖面映着晴昼' : '星光落在湖畔'}</span></span></span><span class="theme-meta"><i class="radio" aria-hidden="true"></i><span>${theme === 'light' ? '亮色' : '暗色'}</span><small>${theme === 'light' ? '湖畔晴昼' : '星夜湖畔'}</small></span></label>`).join('')}</div></section>
      <section class="section reading-section" aria-label="聊天字号">${data.fontControlHtml}
        <div class="settings-reading-preview"><div class="preview-header"><span>阅读预览</span><span><span data-chat-font-value>14px</span> · 实时预览</span></div><div class="preview-person"><img src="${avatar}" alt="${name}的头像" /><div class="preview-words"><div class="preview-byline">${name}</div><div class="preview-bubble">短句与长文的阅读效果</div><p class="preview-prose">字号调整会应用到聊天内容。可在此预览段落、行距与整体阅读节奏。</p></div></div></div>
      </section>${renderChatAppearanceControls()}<section class="section row row-section"><div><h3>在终端中继续</h3><p>偏爱命令行？随时切换回熟悉的工作方式。</p></div><button type="button" class="secondary" data-action="settings-switch-cli">改用终端</button></section>`;
  } else if (section.id === 'companion') {
    body = `<section class="section"><div class="profile-head"><img src="${avatar}" alt="${name}的头像" /><div><strong>${name}</strong><p>已经陪你走过 ${Math.max(1, count(data.daysTogether))} 天。</p></div></div><h2>怎么称呼她</h2><p class="page-desc">保存后，聊天界面和搭档自我介绍都会使用这个昵称。</p><form class="name-form" data-settings-name-form><input aria-label="搭档昵称" id="settings-partner-name-input" maxlength="24" value="${esc(data.nicknameDraft)}" placeholder="输入搭档昵称" autocomplete="off" /><button class="primary" type="submit">保存昵称</button></form></section><section class="section"><h2>性格与说话默契</h2><p class="persona-description">喜欢简短一点，还是多一点调侃？直接在聊天里告诉她。<br />不必在一堆开关中，定义你们的相处方式。</p><details class="quiet-details"><summary>查看配置文件位置</summary><p>人物预设和说话方式　<code>evolve/persona.md</code></p><p>昵称和桌面同步信息　<code>evolve/user_profile.md</code></p></details></section>`;
  } else if (section.id === 'models') {
    const roleModels = data.roleModels;
    const options = (selected: string) => roleModels.models.map(model => `<option value="${esc(model.id)}"${model.id === selected ? ' selected' : ''}>${model.vendor ? `${esc(model.vendor)} · ` : ''}${esc(model.configured ? model.name : `${model.name} · 未配置`)}</option>`).join('');
    const recognition = data.autoRecognition;
    const approval = data.approvalPolicy ?? { mode: "manual" as const, known: false, pending: false, available: false, error: false };
    const approvalMode: ApprovalMode = ["manual", "auto", "full", "unrestricted"].includes(approval.mode) ? approval.mode : "manual";
    const approvalDisabled = approval.pending || !approval.available ? " disabled" : "";
    const approvalOptions: { mode: ApprovalMode; title: string; description: string; risk: string }[] = [
      { mode: "manual", title: "默认逐项确认", description: "写文件、运行脚本前先问你。部分只读检查无需确认。", risk: "01 · 手动确认" },
      { mode: "auto", title: "范围内的自动放行", description: "已绑定项目且任务范围明确时，范围内的普通文件修改和清单内的只读检查命令可免确认。", risk: "02 · 限本次任务" },
      { mode: "full", title: "绑定项目后自动运行命令", description: "已绑定项目且处于「动手」时，Agent 根目录内的普通终端命令可自动放行，包括安装、测试和删除。不要求单独任务范围。", risk: "03 · 高风险 · 不限当前项目目录" },
      { mode: "unrestricted", title: "全局无需逐次审批", description: "无需绑定项目，普通工具免确认。已授权执行的托管目录也可直接运行脚本，未授权的目录不会自动开启执行。", risk: "04 · 最高风险 · 全局授权" },
    ];
    const hostPanel = `<section class="section settings-host-access"><div class="settings-approval-heading"><div><h3>托管区文件夹</h3><p>读写文件和启动命令分开授权。执行仅指定启动目录，不限制进程能访问的位置。</p></div><button type="button" class="secondary" data-action="settings-open-host-scope">管理文件夹</button></div>
      ${!data.hostRoots ? '<p>目录权限尚未获取</p>' : !data.hostRoots.length ? '<p>尚未添加托管目录</p>' : data.hostRoots.map(root => `<div class="settings-host-row"><strong>${esc(root.label || root.id)}</strong>${([['读取',root.read],['写入',root.write],['执行',root.execute]] as const).map(([name,on]) => `<span data-enabled="${!!on}">${name} · ${on ? '允许' : '关闭'}</span>`).join('')}</div>`).join('')}</section>`;
    const approvalDetail = `${approval.known === true && approval.available && !approval.pending && approvalMode === "unrestricted" ? '<p class="settings-inline-error settings-approval-unrestricted-warning" role="alert"><strong>全局无需逐次审批已生效：</strong>「动手」时普通工具不再询问。关闭将撤销此授权并清除设备记忆。</p>' : ""}<details class="quiet-details settings-approval-tech"><summary>技术说明（审批档位与 run_command）</summary><p>受限自动档须绑定项目且为「动手」意图；全局无需逐次审批不要求项目绑定，但仍要求 Agent 模式与「动手」意图。“记住此设备”默认关闭，恢复默认会清除设备记忆。</p><p><strong>全局档是审批策略，不是操作系统沙箱或安全边界的移除。</strong>后端保留特定高风险工具的硬性拦截；其余操作可跳过逐项审批，请谨慎使用。</p><p>项目内命令自动放行不等于沙箱：终端命令可能访问网络或密钥、删除数据。审批档位不会扩大操作系统权限。</p></details>`;
    body = `<div class="list-row row"><div><h3>模型服务</h3><p>添加厂商、配置密钥、获取并管理可用模型。</p></div><button type="button" class="secondary" data-action="settings-open-model-keys">管理厂商与模型</button></div><section class="section settings-role-models" aria-label="全局模型选择"><h2>主子模型</h2><label>主代理<select class="settings-role-model-select" data-role="main" aria-label="主代理模型"${!roleModels.models.length || roleModels.pendingRole ? ' disabled' : ''}>${options(roleModels.preferences.main)}</select></label><label>子代理<select class="settings-role-model-select" data-role="subagent" aria-label="子代理模型"${!roleModels.models.length || roleModels.pendingRole ? ' disabled' : ''}>${options(roleModels.preferences.subagent)}</select></label>${!roleModels.models.length && !roleModels.error ? '<p role="status">正在读取可用模型…</p>' : ''}${roleModels.pendingRole ? '<p role="status">正在保存，已发出的请求不受影响。</p>' : ''}${roleModels.error ? `<p class="settings-inline-error" role="status">${esc(roleModels.error)}</p>` : ''}</section><section class="section settings-approval-policy" aria-labelledby="settings-approval-heading"><div class="settings-approval-heading"><div><h2 id="settings-approval-heading">操作审批</h2><p>这里决定是否弹窗，不授予系统权限。自动放行仅在 Agent「动手」时生效。要在桌面运行脚本，请在下方单独开启执行。</p></div><button type="button" class="secondary" data-action="settings-approval-reset"${approvalDisabled}>恢复默认</button></div>${approval.known === false ? '<p class="settings-inline-error" role="status">当前实际审批档位未知；显示档位不可作为实际状态，请求核实前已禁用切换。</p>' : ""}${approval.available && approval.savedMode && approval.savedMode !== approvalMode ? `<div class="settings-approval-saved-note" role="status"><span>本次运行实际生效：${approvalMode === "manual" ? "默认逐项确认" : approvalMode === "auto" ? "范围内的自动放行" : approvalMode === "unrestricted" ? "全局无需逐次审批" : "绑定项目后自动运行命令"}；已保存偏好：${approval.savedMode === "manual" ? "默认逐项确认" : approval.savedMode === "auto" ? "范围内的自动放行" : approval.savedMode === "unrestricted" ? "全局无需逐次审批" : "绑定项目后自动运行命令"}。此档位仅在确认应用后生效；确认时可勾选“记住此设备”用于后续启动（默认关闭）。</span><button type="button" class="secondary" data-action="settings-approval-apply-saved"${approvalDisabled}>应用已保存档位</button></div>` : ""}<fieldset class="settings-approval-options"${approvalDisabled}><legend class="sr-only">操作审批档位</legend>${approvalOptions.map(option => `<label class="settings-approval-option"><input type="radio" name="settings-approval-mode" data-approval-mode="${option.mode}" value="${option.mode}"${approval.known !== false && approvalMode === option.mode ? " checked" : ""}${approvalDisabled} /><span class="settings-approval-card"><strong>${option.title}</strong><small>${option.risk}</small><span>${option.description}</span></span></label>`).join("")}</fieldset>${approvalDetail}${!approval.available && !approval.pending && !approval.error ? '<p role="status">审批设置接口暂不可用；此处不会本地模拟或切换权限。</p>' : ''}${approval.pending ? '<p role="status">正在读取或保存审批设置…</p>' : ''}${approval.error ? `<p class="settings-inline-error" role="status">${esc(approval.message || "审批设置请求失败，请核对当前状态；你可以恢复默认。")}</p>` : ""}</section>${hostPanel}<section class="section settings-semantic-recognition" aria-label="自动识别语义"><h2>自动识别语义</h2><button type="button" class="settings-recognition-toggle" data-action="settings-auto-recognition" role="switch" aria-label="自动识别语义" aria-checked="${recognition.enabled ? 'true' : 'false'}"${recognition.pending || !recognition.available ? ' disabled' : ''}>${recognition.enabled ? '关闭' : '开启'}</button>${recognition.error ? '<span class="settings-inline-error" role="status">请求未获确认。</span>' : ''}</section><p class="page-note">厂商配置保存后会刷新模型列表。已发出的请求保持原设置。</p>`;
  } else {
    const terminals = count(data.inactiveTerminals), services = count(data.stoppedServices);
    const mcp = data.mcpSettings ?? { loading: false, status: 'unsupported' as const, services: [], results: {}, testingNames: [], message: '' };
    const mcpStatusLabels = { not_configured: '未配置', disabled: '已禁用', invalid: '配置无效', configured: '已配置', unsupported: '当前运行环境不支持' };
    const mcpResultLabels = { connected: '已连接', failed: '连接失败', changed: '配置已变化，请刷新后重试', cancelled: '已取消', unsupported: '当前运行环境不支持测试', busy: '正在处理中' };
    const mcpServiceRows = mcp.services.map(service => {
      const result = Object.hasOwn(mcp.results, service.name) ? mcp.results[service.name] : undefined;
      const testing = mcp.testingNames.includes(service.name);
      const resultLabel = testing ? '正在测试…' : result ? `${mcpResultLabels[result.status]}${result.status === 'connected' ? `（${count(result.tool_count ?? 0)} 个已授权工具）` : ''}` : '尚未测试（已配置不等于已连接）';
      return `<li class="settings-mcp-service" data-mcp-service="${esc(service.name)}"><div class="settings-mcp-service-meta"><strong>${esc(service.name)}</strong><span class="settings-mcp-transport">${service.transport === 'stdio' ? 'stdio' : 'Streamable HTTP'}</span><span class="settings-mcp-result" role="status">${esc(resultLabel)}</span></div><button type="button" class="secondary" data-action="settings-mcp-test" data-mcp-service-name="${esc(service.name)}"${mcp.loading || mcp.status !== 'configured' || testing ? ' disabled' : ''}>${testing ? '测试中…' : '测试此服务'}</button></li>`;
    }).join('');
    const mcpSection = `<section class="section settings-mcp" aria-labelledby="settings-mcp-heading"><div class="settings-mcp-heading"><div><h2 id="settings-mcp-heading">MCP 外部工具</h2><p>统一查看 MCP 客户端配置；这里只测试单个服务，不会发送聊天、调用工具、创建草稿或展示本机路径。</p></div><button type="button" class="secondary" data-action="settings-mcp-reload"${mcp.loading ? ' disabled' : ''}>${mcp.loading ? '正在刷新…' : '刷新状态'}</button></div><p class="settings-mcp-consent-note">点击测试后，系统还会先单独征求授权，再发现该服务的工具；未经授权不会开始连接。</p><p class="settings-mcp-global-status" role="status" aria-live="polite">${mcp.loading ? '正在读取 MCP 配置状态…' : `状态：${mcpStatusLabels[mcp.status]}`}${mcp.message ? ` · ${esc(mcp.message)}` : ''}</p>${mcp.services.length ? `<ul class="settings-mcp-services">${mcpServiceRows}</ul>` : `<p class="settings-mcp-empty">${mcp.loading ? '正在读取已配置服务…' : mcp.status === 'not_configured' ? '尚未配置 MCP 服务。' : mcp.status === 'disabled' ? 'MCP 已禁用。' : mcp.status === 'invalid' ? '配置无法使用，请先检查 MCP 设置。' : mcp.status === 'unsupported' ? '此环境未提供 MCP 配置读取能力。' : '当前没有可测试的 MCP 服务。'}</p>`}</section>`;
    body = `${mcpSection}<section class="section row"><div><h2>终端与服务</h2><p>打开运行面板，访问当前终端和本机服务。</p></div><button type="button" class="secondary" data-action="settings-open-runtime-status">查看终端与服务</button></section><div class="list-row row"><div><h3>终端记录</h3><p>失效或已结束的终端。</p></div><span class="status-empty" data-settings-terminal-count>${terminals ? terminals + ' 个可清理' : '暂无可清理记录'}</span></div><div class="list-row row"><div><h3>已停止服务</h3><p>保留中的历史服务记录。</p></div><span class="status-empty" data-settings-service-count>${services ? services + ' 个可清理' : '暂无可清理记录'}</span></div><div class="section row"><div><h3>清理残留记录</h3><p>不影响正在运行的终端和服务。</p></div><button type="button" class="secondary" data-action="settings-prune-runtime"${terminals + services === 0 ? ' disabled' : ''}>${terminals + services === 0 ? '无需清理' : '清理记录'}</button></div><p class="page-note">数量随运行环境刷新；清理仅移除已结束的记录。</p>`;
  }
  if (section.id === 'companion' && data.userMemory) body += renderUserMemoryManager(data.userMemory);
  if (section.id === 'models') {
    const search = data.webSearch ?? { provider: 'deepseek' as const, known: false, pending: false, error: '' };
    const ox567 = data.roleModels.models.find(model => model.id === '0x567-flash');
    const searchOptions: Array<{ value: WebSearchProvider; label: string }> = [
      { value: 'deepseek', label: 'DeepSeek 原生搜索' },
      { value: '0x567', label: `0x567 GPT-6 Luna${ox567 && !ox567.configured ? ' · 未配置密钥' : ''}` },
      { value: 'brave', label: 'Brave Search' },
    ];
    const selected = search.known
      ? ''
      : '<option value="" selected disabled>当前服务状态未知</option>';
    const options = searchOptions.map(option => `<option value="${option.value}"${search.known && search.provider === option.value ? ' selected' : ''}>${esc(option.label)}</option>`).join('');
    const disabled = search.pending ? ' disabled' : '';
    const searchHtml = `<section class="section settings-web-search" aria-labelledby="settings-web-search-heading"><div><h2 id="settings-web-search-heading">网页搜索服务</h2><p>选择 Agent 调用网页搜索时使用的服务；更改会保存在本机。0x567 使用已配置的 GPT-6 Luna 模型和 0x567 密钥。</p></div><label>搜索提供方<select class="settings-web-search-provider" aria-label="网页搜索提供方"${disabled}>${search.known ? options : selected + options}</select></label>${search.pending ? '<p role="status">正在读取或保存搜索服务设置…</p>' : ''}${search.error ? `<p class="settings-inline-error" role="status">${esc(search.error)}</p>` : ''}${!search.known || search.error ? `<button type="button" class="secondary settings-web-search-reload" data-action="settings-web-search-reload"${search.pending ? ' disabled' : ''}>重新读取</button>` : ''}</section>`;
    body = body.replace('</section><section class="section settings-approval-policy"', `</section>${searchHtml}<section class="section settings-approval-policy"`);
  }
  return `<div class="settings-pane"><select class="settings-category-mobile" aria-label="设置分类">${SETTINGS_SECTIONS.map(item => `<option value="${item.id}"${section.id === item.id ? ' selected' : ''}>${item.label}</option>`).join('')}</select><header class="page-heading"><div><h1 id="settings-page-heading">${section.label}</h1><p class="page-desc">${section.description}</p></div>${section.id === 'appearance' ? '<span class="saved-state">更改自动保存</span>' : ''}</header>${body}<p class="settings-feedback" role="status" aria-live="polite">${esc(data.feedback)}</p></div>`;
}
