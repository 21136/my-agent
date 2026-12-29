import assert from 'node:assert/strict';
import { test } from 'node:test';
import { existsSync, readFileSync } from 'node:fs';
import { mainFocusForRail } from '../src/shells/unified/rail.ts';

test('settings owns a dedicated stage, other rails keep their destinations', () => {
  assert.equal(mainFocusForRail('settings'), 'settings');
  assert.equal(mainFocusForRail('now'), 'chat');
  assert.equal(mainFocusForRail('docs'), 'document');
  assert.equal(mainFocusForRail('projects'), 'projects');
});
const moduleUrl = new URL('../src/shells/unified/settings-panel.ts', import.meta.url);
async function panel() {
  assert.ok(existsSync(moduleUrl), 'production settings panel must exist');
  return import(moduleUrl.href);
}
const data = {section:'appearance',partnerName:'小魔王',nicknameDraft:'小魔王',avatarSrc:'/pet.webp',daysTogether:3,theme:'light',inactiveTerminals:0,stoppedServices:0,fontControlHtml:'<div data-chat-font-control></div>',feedback:'',roleModels:{preferences:{main:'m1',subagent:'m2'},models:[{id:'m1',name:'Model 1',configured:true},{id:'m2',name:'Model 2',configured:true}],pendingRole:'',error:''},autoRecognition:{enabled:false,pending:false,available:true,error:false},approvalPolicy:{mode:'manual',savedMode:'manual',pending:false,available:true,error:false}};
test('settings sidebar contains navigation, not cramped controls', async () => {
  const p = await panel();
  const html = p.renderSettingsSidebar('appearance');
  for (const label of ['外观与阅读','专属搭档','模型与权限','运行环境','返回聊天']) assert.ok(html.includes(label));
  assert.match(html, /data-settings-section="appearance" aria-current="page"/);
  assert.ok(!html.includes('type="range"'));
  assert.equal(p.isSettingsSection('runtime'), true);
  assert.equal(p.isSettingsSection('other'), false);
});
test('appearance contains actual theme choices, lake-themed subtitles, reusable font control and reading preview', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data, partnerName: "测试昵称"});
  assert.match(html, /role="radiogroup"/);
  assert.match(html, /data-settings-theme="light"[^>]*checked/);
  assert.ok(html.includes(data.fontControlHtml));
  assert.match(html, /settings-reading-preview/);
  assert.match(html, /<span>亮色<\/span><small>湖畔晴昼<\/small>/);
  assert.match(html, /<span>暗色<\/span><small>星夜湖畔<\/small>/);
  assert.equal((html.match(/class="theme-mini(?: is-dark)?"/g) ?? []).length, 2);
  assert.match(html, /<span class="mini-name">测试昵称<\/span>/);
  assert.doesNotMatch(html, /我都会陪你|今晚，我陪着你|placeholder="小魔王"/);
  assert.match(html, /settings-switch-cli/);
  assert.ok(!html.includes('55 天'));
});
test('companion uses actual bond age and safely escapes saved and unsaved names', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data,section:'companion',partnerName:'<img onerror="bad">',nicknameDraft:'" autofocus x="'});
  assert.ok(html.includes('3 天'));
  assert.ok(html.includes('evolve/persona.md'));
  assert.ok(!html.includes('<img onerror='));
  assert.ok(html.includes('&lt;img'));
  assert.ok(!html.includes('value="" autofocus'));
  assert.match(html, /data-settings-name-form/);
});
test('model section delegates to existing real configuration entries', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data,section:'models'});
  assert.match(html, /settings-open-model-keys/);
  assert.match(html, /settings-open-host-scope/);
  assert.ok(!html.includes('预览不会'));
});
test('models section accurately scopes approval and preserves a manual reset', async () => {
  const p = await panel();
  const defaultHtml = p.renderSettingsPane({...data,section:'models'});
  assert.match(defaultHtml, /默认逐项确认/);
  assert.match(defaultHtml, /范围内的自动放行/);
  assert.match(defaultHtml, /项目内命令自动放行/);
  assert.doesNotMatch(defaultHtml, /完全放行/);
  assert.match(defaultHtml, /已绑定项目.*动手/);
  assert.match(defaultHtml, /任务范围明确/);
  assert.match(defaultHtml, /只读检查命令/);
  assert.match(defaultHtml, /默认逐项确认/);
  assert.doesNotMatch(defaultHtml, /未分类的简单前台命令/);
  assert.match(defaultHtml, /data-approval-mode="manual"[^>]*checked/);
  assert.match(defaultHtml, /data-action="settings-approval-reset"/);
  assert.match(defaultHtml, /技术说明/);
  assert.match(defaultHtml, /不等于沙箱/);
  assert.match(defaultHtml, /run_command/);
  assert.doesNotMatch(defaultHtml, /settings-approval-shell-warning/);
  assert.match(defaultHtml, /终端命令可能访问网络或密钥、删除数据/);
  assert.match(defaultHtml, /后端保留特定高风险工具的硬性拦截/);
  assert.doesNotMatch(defaultHtml, /项目外路径.*仍按原规则拦截/);
  const fullHtml = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'full',savedMode:'auto',pending:false,available:true,error:false}});
  assert.match(fullHtml, /data-approval-mode="full"[^>]*checked/);
  assert.match(fullHtml, /本次运行实际生效/);
  assert.doesNotMatch(fullHtml, /重启后回到默认逐项确认/);
  assert.match(fullHtml, /不要求单独任务范围/);
  assert.match(fullHtml, /普通终端命令可自动放行/);
  assert.match(fullHtml, /终端命令可能访问网络或密钥、删除数据/);
  assert.match(defaultHtml, /默认逐项确认/);
  assert.match(defaultHtml, /范围内的自动放行/);
  assert.match(fullHtml, /data-action="settings-approval-apply-saved"/);
  assert.match(fullHtml, /data-approval-mode="auto"/);
  assert.match(fullHtml, /<strong>范围内的自动放行<\/strong>/);
  const unavailableHtml = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'manual',savedMode:'manual',pending:false,available:false,error:false}});
  assert.match(unavailableHtml, /disabled/);
  assert.match(unavailableHtml, /不会本地模拟/);
  const unknownHtml = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'manual',savedMode:'manual',known:false,pending:false,available:false,error:true,message:'当前实际档位未知，无法确认或切换。'}});
  assert.match(unknownHtml, /当前实际审批档位未知/);
  assert.doesNotMatch(unknownHtml, /data-approval-mode="manual"[^>]*checked/);
  assert.match(unknownHtml, /无法确认或切换/);
  const pendingHtml = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'manual',savedMode:'manual',pending:true,available:false,error:false}});
  assert.doesNotMatch(pendingHtml, /审批设置接口暂不可用/);
  assert.match(pendingHtml, /正在读取或保存审批设置/);
  const invalidHtml = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'unknown',savedMode:'full',pending:false,available:true,error:false}} as typeof data);
  assert.match(invalidHtml, /data-approval-mode="manual"[^>]*checked/);
});

test('unrestricted approval is opt-in and unknown state is never displayed as effective', async () => {
  const p = await panel();
  const unknown = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'manual',known:false,pending:false,available:false,error:true,message:'状态未知'}});
  assert.match(unknown,/全局无需逐次审批/);
  assert.doesNotMatch(unknown,/settings-approval-unrestricted-warning/);
  assert.doesNotMatch(unknown,/data-approval-mode="manual"[^>]*checked/);
  const enabled = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'unrestricted',savedMode:'unrestricted',known:true,pending:false,available:true,error:false}});
  assert.match(enabled,/data-approval-mode="unrestricted"[^>]*checked/);
  assert.match(enabled,/role="alert"><strong>全局无需逐次审批已生效/);
  assert.match(enabled,/最高风险 · 全局授权/);
});

test('saved approval tier explains native remember opt-in and reset without claiming automatic persistence', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'full',savedMode:'auto',pending:false,available:true,error:false}});
  assert.match(html, /应用已保存档位/);
  assert.match(html, /仅在确认应用后生效/);
  assert.match(html, /记住此设备/);
  assert.match(html, /恢复默认/);
  assert.doesNotMatch(html, /重启后回到默认逐项确认/);
  assert.match(html, /项目内命令自动放行/);
  assert.match(html, /终端命令可能访问网络或密钥、删除数据/);

  const alreadyEffective = p.renderSettingsPane({...data,section:'models',approvalPolicy:{mode:'auto',savedMode:'auto',pending:false,available:true,error:false}});
  assert.doesNotMatch(alreadyEffective, /data-action="settings-approval-apply-saved"/);
  assert.match(alreadyEffective, /记住此设备/);
});
test('runtime reflects real counts and disables cleanup only when empty', async () => {
  const p = await panel();
  const empty = p.renderSettingsPane({...data,section:'runtime'});
  assert.match(empty, /data-action="settings-prune-runtime" disabled/);
  const populated = p.renderSettingsPane({...data,section:'runtime',inactiveTerminals:2,stoppedServices:1});
  assert.ok(populated.includes('2 个可清理'));
  assert.ok(populated.includes('1 个可清理'));
  assert.ok(!populated.includes('data-action="settings-prune-runtime" disabled'));
});

test('models section lets the user choose main and subagent models and control semantic recognition', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data,section:'models'});
  assert.match(html, /data-role="main"/);
  assert.match(html, /data-role="subagent"/);
  assert.match(html, /<option value="m1" selected>Model 1<\/option>/);
  assert.match(html, /role="switch"[^>]*aria-checked="false"/);
  assert.match(html, /aria-label="自动识别语义"/);
  const recognition = html.match(/<section class="section settings-semantic-recognition"[\s\S]*?<\/section>/)?.[0] ?? '';
  assert.match(recognition, /<h2>自动识别语义<\/h2>/);
  assert.match(recognition, /role="switch"/);
  assert.doesNotMatch(recognition, /<p|settings-recognition-description/);
  assert.match(html, /aria-checked="false">开启<\/button>/);
  const shell = readFileSync(new URL('../src/shells/unified/index.ts', import.meta.url), 'utf8');
  const transport = readFileSync(new URL('../src/api/ws.ts', import.meta.url), 'utf8');
  assert.match(shell, /client\.listRoleModels\(\)/);
  assert.match(shell, /client\.setRoleModel\(role, model\)/);
  assert.match(shell, /case "llm_role_models\.done"/);
  assert.match(shell, /setAutoRecognition\(autoRecognition\.enabled \? "revoke" : "enable"\)/);
  assert.match(transport, /type: "llm_role_models\.get"/);
  assert.match(transport, /type: "llm_role_models\.set"/);
});

test('approval settings use trusted Electron IPC with security rejection and settings wiring', async () => {
  const preload = readFileSync(new URL('../electron/preload.ts', import.meta.url), 'utf8');
  const main = readFileSync(new URL('../electron/main.ts', import.meta.url), 'utf8');
  const transport = readFileSync(new URL('../src/api/ws.ts', import.meta.url), 'utf8');
  const shell = readFileSync(new URL('../src/shells/unified/index.ts', import.meta.url), 'utf8');
  const browserBridge = readFileSync(new URL('../src/browser-desktop-bridge.ts', import.meta.url), 'utf8');

  assert.match(preload, /getApprovalPreferences: \(\) => ipcRenderer\.invoke\("approval-preferences:get"\)/);
  assert.match(preload, /setApprovalMode: \(mode: "manual" \| "auto" \| "full" \| "unrestricted"\) => ipcRenderer\.invoke\("approval-preferences:set", mode\)/);
  const getStart = main.indexOf('ipcMain.handle("approval-preferences:get"');
  const setStart = main.indexOf('ipcMain.handle("approval-preferences:set"');
  const unavailableStart = main.indexOf('function unavailableApprovalPreferences', setStart);
  assert.ok(getStart >= 0 && setStart > getStart && unavailableStart > setStart, 'main process must register both approval IPC handlers');
  const getHandler = main.slice(getStart, setStart);
  const setHandler = main.slice(setStart, unavailableStart);
  assert.match(getHandler, /assertShellDevWorkbenchSender\(event\)/);
  assert.match(getHandler, /审批设置仅允许可信工作台主页面读取/);
  assert.match(setHandler, /assertShellDevWorkbenchSender\(event\)/);
  assert.match(setHandler, /审批设置仅允许可信工作台主页面修改/);
  assert.match(setHandler, /rawMode !== "manual" && rawMode !== "auto" && rawMode !== "full" && rawMode !== "unrestricted"/);
  assert.match(setHandler, /审批档位无效/);
  assert.match(setHandler, /dialog\.showMessageBox\(parent/);
  assert.match(setHandler, /buttons: \["确认切换", "取消"\], defaultId: 1, cancelId: 1/);
  const postDialogGuard = setHandler.match(/^\s*if \((answer\.response !== 0[^\r\n]*)\) \{/m)?.[1].split(" || ") ?? [];
  assert.ok(postDialogGuard.includes("answer.response !== 0"));
  assert.ok(postDialogGuard.includes("!assertShellDevWorkbenchSender(event)"));
  assert.ok(postDialogGuard.includes("workbenchWindow !== parent"));
  assert.ok(postDialogGuard.includes("parent.isDestroyed()"));
  assert.ok(postDialogGuard.includes("quitting"), "reject confirmation during shutdown");
  assert.match(setHandler, /用户未确认切换；请重新读取当前审批档位/);
  assert.match(setHandler, /approvalControl !== control/);

  assert.match(transport, /getApprovalPreferences\(\): void/);
  assert.match(transport, /window\.myAgentDesktop\?\.getApprovalPreferences/);
  assert.match(transport, /setApprovalMode\(mode: ApprovalPreferenceMode\): void/);
  assert.match(transport, /window\.myAgentDesktop\?\.setApprovalMode/);
  assert.match(transport, /invalid approval mode/);
  assert.match(transport, /Only authenticated Electron IPC may update this view/);
  assert.match(browserBridge, /status: "rejected"/);
  assert.match(browserBridge, /浏览器预览不提供审批设置授权/);

  assert.match(shell, /client\.getApprovalPreferences\(\)/);
  assert.match(shell, /client\.setApprovalMode\(mode\)/);
  assert.match(shell, /case "approval_preferences\.state":/);
  assert.match(shell, /case "approval_preferences\.done":/);
  assert.match(shell, /const stateKnown = \(event\.status === "ok" && event\.state_known !== false\)\s*\|\|\s*\(event\.status === "rejected" && event\.state_known === true\);/);
  assert.match(shell, /known: stateKnown, pending: false, available: stateKnown/);
  assert.match(shell, /known: false, pending: false, available: false, error: true/);
  assert.match(shell, /event\.state_known !== false/);
  assert.match(shell, /known: false, pending: false, available: false, error: true, message: "读取审批设置失败/);
  assert.match(shell, /known: false, pending: false, available: false, error: true, message: "请求未能发送/);
  assert.match(main, /state_known: false/);
  assert.match(transport, /当前实际审批档位未知/);
  assert.match(shell, /case "settings-approval-reset": setApprovalPreference\("manual"\)/);
  assert.match(shell, /case "settings-approval-apply-saved": setApprovalPreference\(approvalPreferences\.savedMode\)/);
});

test('runtime settings provides access to the existing terminal and service controls', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data,section:'runtime'});
  assert.match(html, /settings-open-runtime-status/);
  assert.match(html, /终端与服务/);
  const shell = readFileSync(new URL('../src/shells/unified/index.ts', import.meta.url), 'utf8');
  assert.match(shell, /case "settings-open-runtime-status": selectSingleChatTool\("runtime"\)/);
});
test('runtime MCP settings renders status, escaped service aliases and per-service test controls', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data,section:'runtime',mcpSettings:{
    loading:false,status:'configured',services:[{name:'<img src=x onerror=bad>',transport:'stdio'}],results:{},testingNames:[],message:''
  }});
  assert.match(html, /MCP 外部工具/);
  assert.match(html, /已配置/);
  assert.match(html, /&lt;img src=x onerror=bad&gt;/);
  assert.doesNotMatch(html, /<img src=x/);
  assert.match(html, /data-action="settings-mcp-test"/);
  assert.match(html, /stdio/);
  assert.match(html, /尚未测试/);
  assert.match(html, /单独征求授权/);
  assert.match(html, /不会发送聊天|不会发送对话/);
});

test('MCP settings controller reloads on activation and ignores stale results after leave or reattach', async () => {
  const { McpSettingsController } = await import('../src/shells/unified/mcp-settings.ts');
  let resolveStatus!: (value: any) => void;
  const states: any[] = [];
  let testCalls = 0;
  const bridge = {
    getMcpSettingsStatus: () => new Promise(resolve => { resolveStatus = resolve; }),
    testMcpSettingsService: async () => { testCalls++; return {status:'connected' as const, tool_count:2}; },
  };
  const controller = new McpSettingsController(bridge, state => states.push(state));
  const opening = controller.activate();
  assert.equal(states.at(-1).loading, true);
  controller.deactivate();
  resolveStatus({status:'configured',services:[{name:'old',transport:'stdio'}]});
  await opening;
  assert.equal(states.at(-1).status, 'unsupported');
  assert.equal(states.at(-1).services.length, 0);

  let resolveFresh!: (value: any) => void;
  bridge.getMcpSettingsStatus = () => new Promise(resolve => { resolveFresh = resolve; });
  const reattached = controller.activate();
  resolveFresh({status:'configured',services:[{name:'fresh',transport:'streamable-http'}]});
  await reattached;
  assert.equal(states.at(-1).services[0].name, 'fresh');
  assert.equal(testCalls, 0, 'opening/reloading settings must not connect to MCP');
});

test('MCP settings controller deduplicates testing and preserves connected tool count', async () => {
  const { McpSettingsController } = await import('../src/shells/unified/mcp-settings.ts');
  let finish!: (value: any) => void;
  const controller = new McpSettingsController({
    getMcpSettingsStatus: async () => ({status:'configured' as const,services:[{name:'daily',transport:'streamable-http' as const}]}),
    testMcpSettingsService: () => new Promise(resolve => { finish = resolve; }),
  }, () => {});
  await controller.activate();
  const first = controller.test('daily');
  const duplicate = await controller.test('daily');
  assert.equal(duplicate.status, 'busy');
  finish({status:'connected',tool_count:3});
  await first;
  assert.equal(controller.state.results.daily.status, 'connected');
  assert.equal(controller.state.results.daily.tool_count, 3);
});
test('MCP settings displays every native test outcome without leaking untrusted text', async () => {
  const p = await panel();
  const outcomes = ['connected','failed','changed','cancelled','unsupported','busy'] as const;
  for (const status of outcomes) {
    const html = p.renderSettingsPane({...data,section:'runtime',mcpSettings:{
      loading:false,status:'configured',services:[{name:'daily',transport:'streamable-http'}],results:{daily:{status,tool_count:2}},testingNames:[],message:''
    }});
    const labels = {connected:'已连接（2 个已授权工具）',failed:'连接失败',changed:'配置已变化',cancelled:'已取消',unsupported:'当前运行环境不支持测试',busy:'正在处理中'};
    assert.ok(html.includes(labels[status]), `missing label for ${status}`);
  }
  const disabled = p.renderSettingsPane({...data,section:'runtime',mcpSettings:{
    loading:false,status:'disabled',services:[{name:'daily',transport:'stdio'}],results:{},testingNames:[],message:''
  }});
  assert.match(disabled, /data-action="settings-mcp-test"[^>]*disabled/);
});


test('web search settings renders only confirmed providers and blocks duplicate submissions while pending', async () => {
  const p = await panel();
  const base = {...data, section:'models' as const};
  const pending = p.renderSettingsPane({...base, webSearch:{provider:'deepseek' as const,known:false,pending:true,error:''}});
  assert.match(pending, /网页搜索服务/);
  assert.match(pending, /value="" selected disabled>当前服务状态未知/);
  assert.match(pending, /settings-web-search-provider[^>]* disabled/);
  assert.match(pending, /正在读取或保存搜索服务设置/);
  const confirmed = p.renderSettingsPane({...base, webSearch:{provider:'0x567' as const,known:true,pending:false,error:''}});
  assert.match(confirmed, /value="0x567" selected>0x567 GPT-6 Luna/);
  assert.match(confirmed, /DeepSeek 原生搜索/);
  const failed = p.renderSettingsPane({...base, webSearch:{provider:'deepseek' as const,known:false,pending:false,error:'<拒绝>'}});
  assert.match(failed, /&lt;拒绝&gt;/);
  assert.match(failed, /settings-web-search-reload/);
  const shell = readFileSync(new URL('../src/shells/unified/index.ts', import.meta.url), 'utf8');
  assert.match(shell, /client\.getWebSearchPreferences\(\)/);
  assert.match(shell, /client\.setWebSearchProvider\(provider\)/);
  assert.match(shell, /case "web_search_preferences\.state":/);
  assert.match(shell, /case "web_search_preferences\.done":/);
  assert.match(shell, /if \(webSearchPreferences\.pending \|\| \(webSearchPreferences\.known && provider === webSearchPreferences\.provider\)\) return/);
  assert.match(shell, /if \(projectState\.settingsSection === "models"\) \{[\s\S]*?refreshWebSearchPreferences\(\);/);
  assert.match(shell, /case "web_search_preferences\.done":/);
  assert.match(shell, /case "client\.connection\.opened":/);
  assert.match(shell, /refreshWebSearchPreferences\(\)/);
});

test('host execution is distinct from write and global approval', async () => {
  const p = await panel();
  const html = p.renderSettingsPane({...data,section:'models',hostRoots:[{id:'desktop',label:'<桌面>',read:true,write:true,execute:false}]});
  assert.match(html, /&lt;桌面&gt;.*写入 · 允许.*执行 · 关闭/);
  assert.match(html, /settings-open-host-scope/);
});
