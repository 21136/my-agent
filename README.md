# my-agent

面向真实软件项目的本地 Agent 工作台。聊天是入口，项目文件、代码与可核实的验证结果是工作产物。

- **开发前先读**：[AGENTS.md](AGENTS.md) → [当前源码地图](docs/MAP.md)。
- **文档入口**：[文档导航](docs/README.md)；按需阅读，不以旧计划或历史任务表判断当前能力。
- **产品范围**：[PRODUCTION-PROJECT-MVP](docs/PRODUCTION-PROJECT-MVP.md)。

普通「动手」对话默认使用 [Thin Harness](docs/AGENT-HARNESS.md)，可通过 `MY_AGENT_HARNESS=classic` 回退。

## 当前入口

| 入口 | 用途 |
|---|---|
| `start-desktop.bat` | 主要工作台：Electron + unified 聊天/项目界面，独立伴侣窗 pet |
| `start-terminal.bat` | Terminal Ink UI，独立会话入口 |
| `start.bat` | 备用 CLI REPL |

Desktop 与 Terminal 的会话边界不同，不把切换界面当成同一个运行过程。

## 从一个聊天入口开始

桌面端使用 `start-desktop.bat` 启动。普通浏览器直接打开开发端口时没有 Electron 提供的本地接口，不能代替桌面客户端。

| 想做什么 | 可以这样说 | 执行边界 |
|---|---|---|
| 先讨论方案 | “帮我分析这个项目的启动流程，先不要改代码。” | 选择「只聊」讨论；需要实际操作时再切换「动手」。 |
| 交给指定项目 | “在前端项目检查登录页，告诉我验证结果。” | 先配置项目工作区。主对话可派发工作、查询进度；派发成功不等于验收通过。 |
| 管理本地文件 | “在桌面创建测试文件夹，里面新建说明.txt，写入第一版。” | 在允许范围内创建目录和文件、追加内容、查看信息或重命名。以工具回执为准。 |
| 试验改进 | “在实验区验证这项改动，不修改稳定区。” | 先按[双车道说明](docs/SANDBOX-EVOLUTION.md)初始化实验树。预览、验证和合入是不同步骤。 |

多项目调度的已实现范围与限制见[工作区编排说明](docs/MULTI-PROJECT-ORCHESTRATION.md)。

## 长对话与上下文压缩

- **保留原文**：压缩改变的是发送给模型的上下文，不删除历史聊天。较早内容写入 `digest.md`，默认保留最近 8 轮完整对话。摘要与跨会话用户记忆不是同一份数据。
- **后台生成**：默认软预算为 150,000 tokens。达到预算且有足够旧消息时，符合条件的普通会话可在后台调用模型生成摘要，会产生模型用量。下一次模型请求前校验结果；旧消息或模型发生变化时丢弃过期结果。达到模型窗口的 85% 时可能需要等待或同步压缩。
- **策略评估**：在同一会话内，用相同字符预算比较两种工具输出截取方式。根据摘要中的线索覆盖率选择策略，表现退化时回退。评估本身不额外调用模型，也不会自动改写或发布源码。覆盖率不等于回答准确率。
- **查看状态**：桌面端的会话记忆详情展示压缩次数、后台摘要状态和策略评估结果。可通过 `CONTEXT_KEEP_TURNS`、`CONTEXT_COMPACT_MAX_TOKENS`、`CONTEXT_COMPACT_RATIO` 调整上述默认值。

## 当前实现边界

- 项目核心制品：`PROJECT.md`、`DESIGN.md`、`VERIFY.md`。旧任务队列、计划代理、进度门和狂奔调度已下线，不再要求按历史 Phase 或 `docs/TASKS.md` 推进。
- **Goal Runtime P0**：已接入动手回合，持久化目标状态、累计执行预算并记录验收结果；不是旧狂奔功能的恢复，也不代表无人值守全流程已验收。
- **双车道**：稳定根目录 + `.worktrees/sandbox/` 实验树，支持状态检查、合入与同步；见 [SANDBOX-EVOLUTION](docs/SANDBOX-EVOLUTION.md)。
- **managed 原生入口**与普通 Agent 工作台不同：记录页的创建/保存/重开验证不等于完整聊天、模型和工具能力验收。
- 当前分支、提交、未提交改动和验证结果以现场证据为准，不在 README 维护另一份进度表。

## 快速开始

前置：Python 3.12+；Desktop / Terminal Ink 还需要 Node.js 20+。

```powershell
if (-not (Test-Path .venv\Scripts\python.exe)) { python -m venv .venv }
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 桌面主入口
.\start-desktop.bat

# 或使用 Terminal / CLI
.\start-terminal.bat
.\start.bat
```

模型配置见 [LLM-ROUTING](docs/LLM-ROUTING.md) 与 [RUNTIME](docs/RUNTIME.md)。凭据保存在本机运行配置中，不要提交或粘贴密钥。

## 仓库结构

```text
agent-core/          Python Agent、API、权限、工具、目标与发布运行时
desktop/            Electron 主进程与 unified / pet 界面
terminal-ui/        Terminal Ink UI
evolve/             提示词、Skill、工具与记忆等进化层
docs/               当前专题说明与源码导航
.worktrees/sandbox/  实验车道，合入前不写稳定树
data/               本机运行数据（默认不进 Git）
workspace/          用户项目与产物
```

## 定向验证

先确认解释器和依赖：

```powershell
.venv\Scripts\python.exe -c "import sys, pytest; print(sys.executable)"

# 示例：目标状态模块的定向回归，不是全量测试
.venv\Scripts\python.exe -m pytest agent-core/tests/test_goal_runtime.py -q

# Desktop 定向测试示例
cd desktop
node --test tests/shell-dev-adoption.test.ts
```

根据修改对象选择测试，不为了“完成”无理由重跑全部套件。真实模型调用、正式环境启动和发布另行确认范围。

## 工作区纪律

- 保留无关既有修改，不自行 `reset`、`clean`、暂存、提交或推送。
- 实验工作按 [AGENTS.md](AGENTS.md) 写入 sandbox；源码合入与切换预览地址不是一回事。
- 测试通过、构建完成、隔离运行与客户认可分别报告，不互相替代。
- 过期设计、任务历史与现场交接不再作为新会话必读材料；需要追溯时查 Git 历史。
