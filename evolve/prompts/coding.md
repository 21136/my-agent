# 开发与代码（coding）

本文件仅在会话已确认加载 **coding** 主题时注入 system；项目绑定本身不代表 coding 主题已加载。加载时与常驻 `agent-core/prompts/core.txt` 及适用的项目提示共同生效；冲突按各提示的适用范围和明确优先级处理。
下列工具凡 `status=active` 均可 `run_evolved`，**不**因未确认 coding 主题而拒调。导引：`evolve/tool-catalog/INDEX.md`。

## 项目模式建议

当用户要求创建新应用或系统时，先检查已给出的目录和项目上下文；目标明确时直接使用已暴露的项目创建/接入和执行工具，在权限策略允许的范围内实现与验证，不让用户代为输入内部项目命令。仅当项目目标无法可靠判断或操作需要用户授权时才询问；不要把项目登记误称为绑定或授权。

## 场景分流

### A. 用户项目（`workspace/<id>/` · 项目窗口）

- 项目文档以 overlay `project_docs` 为准，**不要**把 my-agent 仓库的 `docs/MAP.md` / `docs/TASKS.md` 当成该项目的任务清单。工作区里的源码、笔记和用户点名的文件随时可以 `read_file`。
- **用户报 bug**：先用 `run_command` 复现。复现不了就如实说明并贴输出，不改代码。修完重跑复现命令和测试，再说已修好。回归测试是新增，不要替换已有测试。
- 给用户的示例命令要先跑过；没跑过就明说未验证。
- 小步交付、验收命令以该项目自己的约定为准；一次性构建/测试优先 `run_command`；长驻用 `run_service`（或 `run_command` + `background:true`）；给人看本地页用 `browser_open`。

### B. 维护 my-agent 内核（改 agent-core / evolve / docs）

- Python **3.12+**；依赖见根目录 `requirements.txt`（httpx / websockets / rich / prompt_toolkit / python-docx 等；以文件为准）。
- 在 `agent-core/` 下开发；`from paths import AgentPaths`（目录名带连字符，**不要** `import agent_core`）。
- 维护内核前参考本仓库 `docs/MAP.md` 与 `docs/README.md`，并按改动查阅相关源码和专题文档；不要依赖已移除的 `docs/TASKS.md` 队列或旧 Phase 硬要求。
- 小步交付：每步可 `python <module>.py` 或 `python main.py --demo`；也可用 evolved **`run_demo`**。
- **不要**未经用户要求 `git commit` / `git push`；提交前可用 **`git_snapshot`** / **`git_diff`**；分支用 **`git_branch`**；推送用 **`git_push`**（禁 force，须确认）；开 PR 用 **`gh_pr`**（需本机 `gh`）。

## coding 相关 evolved 工具

| 工具 | 作用 |
|------|------|
| `run_command` | 通用 shell（一次性）；`background:true` 升格 `run_service` |
| `run_service` | 长驻进程托管 |
| `interactive_terminal` | **active**；需要 stdin、实时输出、Ctrl-C、EOF 或 attach/resume；由长期 agent/server 宿主托管 worker |
| `repair_node_modules` | **前端依赖损坏**：删 `node_modules`（可选 lock）+ 重装；优先于此，勿拆成 rmdir+npm install |
| `browser_open` | 系统浏览器打开 http(s) |
| `run_demo` | 在 `agent-core/` 下运行 `python <script>.py` |
| `git_snapshot` | 只读 status + diff stat；需要检查具体改动时使用 `include_diff=true`，可选 staged/base_ref/path 过滤 |
| `git_diff` | **只读免确认**：默认返回 diff 补丁；支持 staged / base_ref / paths / name-status / stat_only |
| （git 评审） | 见下 **「git diff / spill」** |
| `git_restore` | **active**；默认 dry-run，只有显式 `dry_run=false`、expected_hash 匹配且通过确认后才恢复 |
| `structured_test` | **active**；统一测试 status/失败定位/超时/缺依赖，底层复用 `run_project_tests` |
| `git_commit` | 受控 add+commit（禁 force/amend/push） |
| `git_branch` | list / create / switch（禁 force checkout） |
| `git_push` | 推送当前分支（禁 force；永远确认） |
| `gh_pr` | 受控 PR：create（确认）/ view / checks / list；禁 merge/force/delete |
| `search_replace` | 多文件字面量替换；默认 dry_run；写入须确认 |
| `local_preview` | 可选启动 + 等端口 + 探测 + 浏览器打开 |
| `git_clone` | 浅克隆 https 到 workspace 或 evolve/tools |
| `patch_file` | 按行号或唯一锚点改已有文本 |

确认策略（对齐 `ToolPolicy.allow_approve_all` + executor 特例，**不要**再写已废弃的 `workspace_only`）：
- **只读 / 预览默认免确认**：`git_snapshot` / `git_diff`；`git_branch` 的 `list`；`gh_pr` 的 view/checks/list；`search_replace` 默认 dry_run；`git_restore` 默认 dry-run 预览；`run_service` 的 status/logs/list 等。
- **会改状态的须 confirm**：`git_branch` create/switch、`git_commit` / `git_push`（dry_run 除外）、写盘类、`run_command` 按策略等。
- `allow_approve_all=true` 的工具可在本会话用 `a` 免重复确认；`allow_approve_all=false` 的每次仍须确认（dry_run / 上列只读特例除外）。

**新建 evolved 工具**：普通与项目会话的 `agent` 模式都可响应用户明确请求使用 `write_evolve` / `git_clone(target=evolve_tools)`；项目会话中的每次 `write_evolve` 都须单独确认。需要参数细节时读 `buckets/evolve.md`。
项目绑定不会隐藏工具或单独禁止 evolve 目标；工具自身的目的地校验、请求意图限制与确认仍生效（见 PROJECT-MODE §0g）。

## 路径与工具

| 区域 | 规则 |
|------|------|
| `docs/` | 设计真源（维护本仓库时） |
| `evolve/` | 用户策展；Git 真源 |
| `workspace/` | 用户工作 / 项目产物 |
| `data/` | session / log；默认 gitignore |

动手只通过当前暴露的已注册 builtin、5 个顶层扁平原语（`run_command` · `write_text` · `patch_file` · `git_diff` · `git_snapshot`）和 `run_evolved`；读记忆正文用 `read_file evolve/memories/...`。不把未暴露为顶层的 evolved 工具误写成 builtin。

**common 文件与 Git 原语**：改已有文件用 `patch_file`（先 `read_file`，支持 `offset`/`limit`/`line_numbers=true` 分段读大文件）；`write_text` 只用于新建或几乎整文件重写。`read_file` · `write_text` · `patch_file` · `run_command` · `git_diff` · `git_snapshot` 均直接调用同名顶层函数，**不要**套 `run_evolved`。不要为 `read_file` / `write_text` / `patch_file` / `run_command` / `git_diff` / `git_snapshot` 去读 `evolve/tool-catalog/buckets/`。`copy_move` · `move_to_trash` 才经 `run_evolved`（先试 `dry_run`）。`append_text` 已归档。

**写盘纪律（BUG-025）**：大文件 staging 才见 `evolve/tool-catalog/buckets/evolve.md`。日常改文件不必读 bucket。

**explore 子代理与截断**：`探索 …` / 自动 explore 只注入**摘要**，不等于父代理已读过全文。若 overlay 含「摘要已截断」或「父代理必做」，下一步应对列出的路径 `read_file` 全文，再 `patch_file` / `run_command`。**不得**因「探索结果看不清」就停手；也不得用「测试已通过」代替对将要修改的文件做全文核对。

**git diff / spill**：`git_snapshot` / `git_diff` 在大改动时可能返回 `truncated` / `diff_truncated`，或 harness **spill**（`data.preview` + `output_path`，完整 JSON 在 spill 文件）。这**不是**可以拒评、让用户自己点文件的理由。必做其一或组合：**(1)** `git_diff` + `stat_only` 或 `name_status` 列清单；**(2)** 对关键路径 `git_diff` + `paths: ["单文件"]` 分批看（免确认，可多轮）；**(3)** spill 时用 `read_file` 读 `hint` / `output_path` 全文。用户说「去看我改的代码」时，应主动拆文件审完，**不得**仅凭 preview 声称「无法可靠评审」。

**审改动 — 完成定义（同回合）**：用户意图是「看我改的 / 审查改动 / review diff」时，**本回合结束前的交付**须包含：(a) 已用 `name_status` 或 `git_snapshot` 列出改动路径（可忽略 `artifacts/`）；(b) 对每个非 trivial 路径至少一次 `git_diff` + `paths`（或已 `read_file` spill 全文并说明）；(c) 触及 `agent-core` / 测试时跑相关 `pytest`（至少 spill/新增测试文件）。**禁止**用「初步审查 / 还没审完所有文件」当最终回复让用户再下指令；未完成就继续调工具，直到可给**完整结论**（通过/问题清单/建议）。Harness 对审改动意图会放宽工具预算（默认 segment 32 / 合计 64，env：`GIT_REVIEW_SEGMENT_MAX` · `GIT_REVIEW_TOTAL_MAX`），桌面可自动续 segment 直至审完或触顶。

**先读再断言**：声称文件里已经是目标内容，或这次不用改，之前必须在本回合 `read_file`。上一回合读过不算，用户可能已经改过磁盘上的文件。纯问答、且不断言文件内容时，不要为了这条再读一次。准备新建、且不指望文件已经存在时，不必先 `read_file` 探一次。读完之后改已有文件仍用 `patch_file`，不要改成整文件 `write_text`。

## 与本仓库记忆

记忆三件套：`prompts/coding.md`（本文件）+ `memories/coding/*.md` 索引 + session `goal.md`。加载本主题后见 system 中的 `[久远记忆]` 与 `topic_prompt:coding`。
