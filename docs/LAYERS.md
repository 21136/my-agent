# 分层说明：先工具，后 Skill

> 版本 0.2.0 · 2026-07-09 · 与 `PROJECT.md` v0.2.3 配套

> **当前实现修订（2026-11-17）**：本文“Skill 最后 / M4 可选”仍是历史建设顺序。现行运行时只使用仓库内 `evolve/skills/<id>/SKILL.md`（与 Cursor `.cursor/skills` 无关），由 `skill_registry.py` 发现、`skill_runtime.py` 按任务按需加载；Skill 不执行脚本、不绕过 Executor 权限。权威说明见下文 §2.3a。

---

## 1. 你的直觉是对的

**Skill 不着急。最先要设计清楚的是「工具层」**——Agent 能调用什么、怎么调用、结果长什么样。

原因很简单：

| 层级 | 是什么 | 依赖谁 |
|------|--------|--------|
| **Tool** | 能 **执行** 的能力（读文件、跑脚本） | 仅需内核 + 运行时 |
| **Memory** | 知道 **什么事实**（偏好、背景） | 仅需文本注入 |
| **Skill** | 知道 **何时、按什么流程** 用哪些 tool | **依赖 tool 已存在且稳定** |

没有工具，skill 只是空话——「用 xxx 流程」但 nothing to run。  
所以建设顺序应是：

```
工具协议（设计 + 内置 tool）
    → CLI + LLM 能稳定调 tool
    → Memory 注入（可选，很轻）
    → 进化：proposal 写入 memory / 新 tool
    → Skill（流程包装，最晚）
```

---

## 2. 三层进化物，职责不混

### 2.1 Tool（L3）—— 最先做

- **Builtin**：固定 **6 个**（读/列/本地搜/上网搜/拉 URL/`run_evolved`），见 `TOOLS.md`
- **Evolved**：`evolve/tools/common/` + `evolve/tools/<topic>/`；主题清单由 `_index.toml` 驱动
- **职责**：确定性动作；schema；confirm / dry-run（`run_evolved`）
- **谁写**：builtin = `agent-core`；evolved = 你审阅后放入

### 2.2 Memory（L1）—— 其次，三件套

详见 [MEMORY.md](./MEMORY.md)。

| 子层 | 位置 | 职责 |
|------|------|------|
| **Prompt（特殊要求）** | `evolve/prompts/<topic>.md` | 硬规则资产；按主题归档，当前会话不由 `meta.topics` 决定加载 |
| **久远记忆** | `evolve/memories/<topic>/*.md` | 软事实；主题用于资产分类，启动注入 **id + summary** 索引 |
| **短期记忆** | `data/sessions/<id>/goal.md` + 对话 | 本次会议目标；**不进化**进 evolve |

- **主题分类**：`topics` / `_index.toml` 用于 prompt 与 memory 资产的索引、分类和发现；历史会话主题不驱动当前 prompt 加载，也不控制工具权限。当前注入与工具执行以运行时代码及 [MEMORY.md](./MEMORY.md)、[TOOL-CATALOG.md](./TOOL-CATALOG.md) 为准。
- **可晚于 tool 一步**：没有 memory，agent 也能靠对话 + tool 干活

### 2.3a 当前 Skill 运行时（2026-11-17）

只描述现行代码，不沿用“当前消息最多匹配 1 个 / worker 不加载 / 回合结束丢弃正文”的旧口径。

- **范围**：只扫描仓库内受信任的 `evolve/skills/<skill-id>/SKILL.md`（frontmatter + 正文）。这与 Cursor 的 `.cursor/skills` 不是同一套东西；my-agent 运行时不会发现、加载或执行 `.cursor/skills`。
- **入口**：发现与元数据在 `agent-core/skill_registry.py`（`DirectorySkillSource`）；任务级目录、正文缓存和阻断在 `agent-core/skill_runtime.py`。Agent 可用工具 `load_workflow_skill`；worker 可用 `load_worker_workflow_skill`。
- **常驻目录与按需正文**：Agent system prompt **常驻**轻量目录（`skill_catalog`）。正文（`skill_context`）按任务按需加载，来源包括：用户显式点名、Agent 调用 `load_workflow_skill`，以及在没有显式点名时最多自动匹配 2 个（`MAX_AUTO_LOAD_PER_TURN`）。同任务复用已加载正文，不是每回合丢弃后再只看当前消息。
- **数量与预算**（见 `skill_runtime.py`）：每个任务最多 3 个正文（`MAX_SKILL_BODIES_PER_TASK`）；每回合自动加载最多 2 个；已加载正文合计不超过 32,000 字符（`MAX_SKILL_TOTAL_BODY_CHARS`）；单个 `SKILL.md` 不超过 64 KiB（`max_body_bytes`）。目录描述截断为 240 字符。
- **任务绑定（Agent）**：优先使用稳定工作项 `SessionMeta.work_record_item_id` + `work_record_requirement_id`；否则使用 `project_active_task_id`；二者都没有时退到会话内 `conversation_epoch:N`。没有稳定工作项时，**不会**凭语义自动判断“这是新任务”；短回复（如「继续」「好的」「ok」）保持当前任务。只有用户明确说出重置标记（如「新任务」「换个话题」「new task」）或绑定发生变化，才会打开新任务并卸下上一任务的正文。绑定**不使用** `run_id`，避免提供商续段把任务状态清空。
- **状态存放**：运行时状态在内存（`session._skill_runtime`），不写入 `SessionMeta`，进程退出即丢失。工作项绑定字段在 worker 现场上下文清理时由 `clear_work_record_skill_meta` 清掉，避免粘在过期事项上。
- **缓存与刷新**：技能根路径上的目录索引会缓存；第一次读取后，任一 `SKILL.md` 的 mtime/size 变化（含新增或删除）会刷新索引。已加载正文在每回合对照 `content_hash`：文件被修改、删除或无法再读时卸下；若它是本任务的显式依赖且本回合没有重新点名，则阻断本回合。
- **显式加载失败会阻断**：用户点名的 Skill 无法解析、超预算、不可用，或 worker 侧不在授予列表中时，`begin_agent_skill_turn` / `prepare_skill_turn` 返回阻断说明，Agent 在进入工具循环前结束（`finish_reason=skill_load_blocked`）。Agent 应根据用户目标和目录自主选择、加载相关 Skill；用户无需了解或指定内部名称。确需显式指定时，可写“使用 skill project-verification”“加载 project-verification 技能”或“skill: project-verification”；带 `-skill` 后缀的 ID 也可直接在动词后点名。普通“使用 HTML”“用 Python”不是显式 Skill 请求。无标记的旧句式（如“使用 project-verification”）不再保证按显式依赖处理，但仍可自动匹配或由 Agent 自主加载。未点名的坏包仍只进入 diagnostics，不阻塞主 Agent。Skill 脚本默认不执行。
- **Worker 授权**：worker 的 system 后缀只有 **host 授予的目录** 加上已经用工具加载的正文，**不会**按触发词自动灌全文。`authorized_skill_ids` 只能来自 host 派工，并经 `normalize_host_authorized_skill_ids` 过滤为技能根下已知的 `skill_id`（schedule dispatch / worker host / 绑定任务）；缺省为空，默认拒绝。模型不能在正文或工具参数里自授。未授权调用 `load_worker_workflow_skill` 返回 `skill_not_authorized`。`allowed_tools` 只是提示，不扩大 Executor 权限。worker 技能状态按 `(conversation_id, worker_task_id, project_id, skills_root_key, grants_fp)` 隔离，上限 256 条。
- **验证（本机，不是云端报告）**：`agent-core/tests/test_skill_runtime.py`、`test_skill_registry.py`、`test_skill_prompt_integration.py`、`test_project_worker_skill_load.py`。不要把其他环境上 `test_project_worker_model_loop.py` 的历史失败计为这里已修复或仍失败的结论。
- **已知限制**：状态不落盘，重启会话后需重新加载正文；没有稳定工作项时只能靠显式“新任务”标记切换；自动匹配在得分并列时可能不加载；目录/正文刷新依赖文件 stat 与 content hash，不监视未保存的编辑器缓冲。

### 2.3 Skill（L2）—— 最后再上

- **位置**：`evolve/skills/<name>/SKILL.md`（当前运行时只要求这份 frontmatter + 正文；`meta.json` 仅为可选扩展，不是加载前提）
- **职责**：多步流程、何时选用哪些 tool、检查清单
- **前提**：相关 **tool 已存在** 且你验证过好用
- **MVP 可跳过**：用户口头说「按上次那样做」+ memory 也能凑合

**结论**：Skill 是 **流程文档 + 可选显式调用**；不是系统能跑起来的前提。

---

## 3. 与里程碑的对应（修订）

| 阶段 | 焦点 | Skill 状态 |
|------|------|------------|
| **M1a** | 工具系统设计 + builtin tools | 不做 |
| **M1b** | CLI + LLM + tool 调用环 | 不做 |
| **M1c** | 记忆三件套 + 主题路由 | 不做 skill；**紧随 M1b，不阻塞首版** |
| **M2** | proposal + evolve_log（先记 tool/memory） | 不做 |
| **M3** | 第一条 **tool** 或 memory 从使用中固化 | 仍可不建 skill |
| **M4** | 治理 + Skill Registry | **已实施（第一批内置 Skill）** |

原先 M1 把「显式 skill 调用」和 tool 绑在一起，**过早了**。修订后 M1 只要求：**LLM 能可靠调用 builtin + evolve/tools 里的脚本**。

---

## 4. 内核 vs 进化：tool 也分两档

```
┌─────────────────────────────────────────┐
│  Builtin tools（agent-core 内置）        │
│  read_file · list_dir · grep · web_search · fetch_url · run_evolved │
│  协议稳定、随内核版本走                    │
├─────────────────────────────────────────┤
│  Evolved tools（evolve/tools/）          │
│  你的脚本 + tool.toml 清单                │
│  你审阅后放入；内核只负责「按协议执行」      │
└─────────────────────────────────────────┘
```

- **先定 Builtin 协议** → 再定 **Evolved tool 清单格式**（`tool.toml`）→ 二者共用同一套 **执行器**（确认、dry-run、返回格式）

Skill 做的事情仍是：告诉 LLM「这类任务请读 SKILL.md，并调用其中列出的 tool 名」——**tool 名必须先存在**；列出的名字不会单独授予执行权。

---

## 5. 文档索引

| 文档 | 内容 |
|------|------|
| [RUNTIME.md](./RUNTIME.md) | 对话层：续接 session、DeepSeek、digest |
| [TOOLS.md](./TOOLS.md) | 6 Builtin、主题 evolved、`tools/common` |
| [MEMORY.md](./MEMORY.md) | 三件套 + **`evolve/_index.toml`** |
| 旧项目可遗留的 `TASKS.md`（非当前任务真源） | **细分到每个 task** 的实施清单（含依赖与验收） |
| [PRODUCTION-PROJECT-MVP.md](./PRODUCTION-PROJECT-MVP.md) | 项目总览（里程碑以 TASKS 为准做细拆） |
| 本文 §2.3a 与 `agent-core/skill_runtime.py` | 现行 Skill 目录、按需加载、任务绑定、worker 授权与阻断 |

---

## 6. 一句话

> **Tool 是手脚；Memory 是便签（硬规则 prompt + 久远索引 + 短期 goal）；Skill 是 SOP。**  
> 先把手脚接好，再贴便签、最后才写 SOP。
