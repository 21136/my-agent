# my-agent 当前源码地图

> 适用范围：本仓库的开发入口与现存实现；入口以分支中的源码为准。
> 本页不记录历史 Phase、任务完成表或客户验收结论；当前分支和工作区状态以 Git 为准。

## 1. 新会话阅读顺序

1. 根目录 `AGENTS.md`：工作区与 Python 运行规则。
2. [README](../README.md)：安装、启动和产品入口。
3. 本页：按修改对象定位现存代码。
4. [文档导航](./README.md)：只读取与本次任务有关的专题，不把全部设计稿塞入上下文。

文档与代码冲突时先核实实现；不要根据旧计划重建已删除的功能。历史内容可从 Git 按需查看，不作为当前任务队列。

## 2. 当前产品与边界

- Desktop 是主要工作台：`desktop/src/shells/unified/`；伴侣窗 `pet` 独立。
- Terminal 使用 `terminal-ui/` 与 `agent-core/terminal_*`，有独立启动入口和会话边界。
- 项目核心制品是 `PROJECT.md`、`DESIGN.md`、`VERIFY.md`。旧 TASKS 队列、计划代理、进度门和狂奔阶段调度已下线；兼容字段或旧项目文件不代表这些能力仍启用。
- 普通项目执行权限依据请求意图、项目绑定与根目录、目标路径、操作风险和确认策略；不以历史 Phase/任务状态授予权限。
- Goal Runtime P0 已接入动手回合：保存 `goal-state.json`、累计用量、停止/暂停和验收结果。累计用量不直接阻断人工新回合，也不代表语义进度；单 Run 自动续段另受本 Run 上限约束。默认不按总墙钟时长取消，而由无活动监测兜底。入口是 `agent-core/goal_runtime.py`、`agent-core/agent.py` 与 `runtime_guards.py`；这不是旧狂奔调度器，也不代表已完成无人值守产品验收。
- 普通 Agent 工作台与 managed 原生记录入口是不同路径。`desktop/src/main.ts` 检测到 `myAgentManaged` 后进入记录视图；不要把该路径的记录持久化验证说成完整聊天/模型/工具验收。

## 3. 源码定位

| 修改对象 | 当前入口 |
|---|---|
| 项目执行 | `agent-core/project_workers/` 负责只读执行、模型循环、资源限制和证据校验。`project_worker_host.py` 保留宿主入口。 |
| 工作记录流程 | `agent-core/record_flow/` 负责识别队列、回合后确认、结算、可见性和调度。存储入口保留在 `work_records.py`。 |
| 自进化辅助模块 | `agent-core/self_evolution_support/` 负责意图、引导、归因、事件提案和状态展示。启动、验证和发布模块仍在 `agent-core/`。 |
| 按天日记与对话归档 | `agent-core/day_journal/` 负责事件、摘要与召回，`dialogue_archive.py` 负责会话归档。 |
| 桌面端会话与书阁 | `desktop/src/shells/unified/index.ts` 装配各模块；`memory-meter.ts` 管理上下文用量；`independent-documents.ts` 管理独立授权和读写回执；`library.ts` 管理书架索引；`workbench-dialog.ts` 管理工作台弹窗。 |
| Agent 主循环、回合意图 | `agent-core/agent.py`、`agent_turn_types.py`、`turn_intent.py`、`router.py` |
| 工作记录与卡片查询 | `agent_work_queries.py` 识别意图，`agent_work_handlers.py` 处理查询与卡片操作，`Agent._route_work_query` 控制顺序。 |
| 目标状态、执行生命周期、预算 | `agent-core/goal_runtime.py`、`execution_lifecycle.py`、`runtime_guards.py` |
| 项目接入、制品与验收 | `agent-core/project_mode.py`、`project_manifest.py`、`project_verify.py`、`external_project.py` |
| 权限、路径与工具执行 | `agent-core/tools/executor.py`、`write_policy.py`、`boundaries.py`、`host_scope.py` |
| 工具与子代理 | `agent-core/tools/`、`subagent.py`、`evolve/tools/`、`evolve/subagents/` |
| 单聊天入口的工作区派工 | `agent-core/workspace_dispatch.py` 匹配已登记的项目 ID 和外部目录名，`agent.py` 主模型在当轮选择 `run_project_workers`。`server.py` 的 `workspace_task` 将工作期间收到的新项目任务交给主模型。 |
| 多项目 worker 派工与隔离执行 | `agent-core/worker_dispatch_request.py` 校验批次，`agent_worker_dispatch.py` 执行派工，`agent_worker_records.py` 关联工作记录，`project_worker_host.py`、`agent-core/project_workers/project_worker_model_loop.py`、`project_worker_execution.py`；桌面进度 `desktop/src/shells/unified/project-worker-progress.ts`；验收边界见 [MULTI-PROJECT-ORCHESTRATION](./MULTI-PROJECT-ORCHESTRATION.md) |
| 会话事项记录、概况与控制 | `agent-core/work_records.py`、`work_records_overview_api.py`、`multi_project_work_records_overview_api.py`、`server.py`；Desktop `desktop/src/shells/unified/current-work-overview.ts`；当前会话概况 + 用户确认的已映射项目只读聚合，非全局调度器 |
| 生图与视频一方工具 | `agent-core/tools/builtin/generate_image.py`、`generate_video.py`；Agent 指引见 `evolve/tool-catalog/INDEX.md` 和 `docs/TOOLS.md` |
| Skill 注册与按需加载 | `agent-core/skill_runtime.py`、`skill_registry.py`、`tools/builtin/load_workflow_skill.py`、`evolve/skills/`；worker 授予见 `project_worker_host.py`、`agent-core/record_flow/work_records_schedule_dispatch.py`。现行规则见 [LAYERS.md](./LAYERS.md) §2.3a |
| 模型、路由和凭据读取 | `agent-core/llm_client.py`、`llm_routing.py`、`llm_models.py`、`llm_secrets.py` |
| 后台任务与工作记录自动识别 | `agent-core/background_tasks.py` 管理进程内活动任务去重、连接级分类并发和取消。`auto_recognition_runtime.py` 负责识别、确认和提交，识别名额在等待确认前释放。授权及原子写入检查仍由原流程执行。 |
| 错误现场持久化与 LLM 调查 | [ERROR-DIAGNOSTICS](./ERROR-DIAGNOSTICS.md)、`agent-core/error_diagnostics.py`、`diagnostic_runtime.py`、`server.py`；Desktop 卡片在 `desktop/src/shells/unified/` |
| 单聊天入口与工作区事件协议 | `agent-core/ws_chat_contract.py` 定义桌面发送的 `user.message`、聊天回执、指令状态、项目反馈和进度。运行 `python scripts/generate_chat_contract.py` 更新 `desktop/src/api/chat-contract.generated.ts`，加 `--check` 检查差异。会话绑定、权限与时序仍由两端运行时代码检查。 |
| 桌面 WebSocket 消息收发 | `agent-core/ws_inbox.py` 解析消息并并发交给 `_handle_incoming`，`ws_outbox.py` 负责顺序发送和工作卡片发送回执。连接关闭、会话切换和回合锁仍由 `server.py` 管理。 |
| 桌面 WebSocket 消息路由 | `server.py` 的 `_dispatch` 先检查运行模式，再交给 `ws_routes.py`。项目文档、终端、设置等接口在 `ws_api_handlers.py`。用户消息和命令保留独立回合返回值。新增路由时同步检查 `_handle_incoming` 的会话绑定和执行限制。 |
| API、会话和 sidecar | `agent-core/server.py`、`session.py`、`project_api.py`、`terminal_api.py` |
| 会话工具结果冲突诊断 | `agent-core/incident_repair.py`、`incident_repair_publish.py`；[使用与验收](./INCIDENT-REPAIR.md) |
| Electron 进程、预加载与 sidecar | `desktop/electron/main.ts`、`preload.ts`、`sidecar-supervisor.ts`；专属窗口启停见 `self-evolution-one-click.ts`、`self-evolution-sidecar-shutdown.ts` |
| 会话回放与用户消息保存回执 | `agent-core/session.py`、`server.py`、`desktop/src/api/ws.ts`、`desktop/src/shells/chat-state.ts`；契约见 [DESKTOP](./DESKTOP.md) |
| 自我改造 Worker 与跨区流转 | `agent-core/self_evolution_auto.py`、`self_evolution_auto_baseline.py`、`self_evolution_stable_promote.py`、`self_evolution_auto_sync.py`；一键窗口原生对话工具在 `self_evolution_chat_tools.py`、`self_evolution_sandbox_rebuild.py`、`self_evolution_source_tools.py`。见[操作范围](./SELECTED-SYNC-WORKER.md) |
| 受信 Worker 的 Skill 创建/导入 | `agent-core/skill_install.py`、`self_evolution_host.py`、`self_evolution_bootstrap.py`；见 [Skill 安装边界](./SELF-EVOLUTION-EXPERIMENT.md#受信-worker-的-skill-安装) |
| 桌面聊天、项目面板与双车道 UI | `desktop/src/shells/unified/` |
| sandbox 合入与同步 | `desktop/electron/sandbox-adopt.ts`、`agent-core/sandbox_evolution.py`、`scripts/` |
| managed 原生记录与存储 | `desktop/src/managed-session-view.ts`、`desktop/electron/managed-host-entry.ts`、`agent-core/managed_application.py`、`managed_store.py` |
| 固定控制、发布与自修改边界 | `agent-core/fixed_host.py`、`host_supervisor.py`、`release_manager.py`、`self_change.py` |
| Terminal UI 与桥接 | `terminal-ui/src/`、`agent-core/terminal_ink_bridge.py`、`terminal_app.py`、`terminal_plan.py` |

Python 模块名中的相对路径以 `agent-core/` 为基准；目录名含连字符，不能写 `import agent_core`。示例：`from paths import AgentPaths`。

## 4. 稳定 / 实验双车道

- 稳定树：仓库根目录；预览端口 `5173`。
- 实验树：`.worktrees/sandbox/`，分支 `experiment/sandbox`；预览端口 `5174`。
- 用户要求只做实验时，不修改稳定树的对应源码。
- “合入稳定”是 Git 源码操作，不是只切 URL。合入后检查 sandbox 是否需要同步；专属 Worker 的合入不会顺便追平整个 sandbox。
- 修改前分别检查两个工作区的分支和脏文件，不能因历史交接记录推断当前状态。
- 操作说明：[SANDBOX-EVOLUTION](./SANDBOX-EVOLUTION.md)。

## 5. 验证与完成定义

- Python 优先使用根目录 `.venv/Scripts/python.exe`；验证前确认解释器及所需依赖可导入。
- Python 回归位于 `agent-core/tests/`，Desktop 位于 `desktop/tests/`，Terminal 位于 `terminal-ui/tests/`。
- 只运行本次改动相关的定向检查，除非用户明确要求，不运行全量套件、不调用真实模型、不启动正式环境。
- 不能因为测试老、失败或包含字符串断言就删除；先确认对应行为已移除，或断言只约束已废止的实现细节。
- 命令退出码只证明该命令覆盖的范围；源码、构建、隔离运行、真实模型调用和客户验收必须分别报告。
- 既有脏改动、用户数据、凭据和故障证据不属于清理对象；不要自行暂存、提交、推送或同步另一个工作区。
