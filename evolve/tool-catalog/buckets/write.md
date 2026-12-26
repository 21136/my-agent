# 写文件（write）

> 托管区用 `run_evolved`：`create_directory` 建目录（可选 parents=true），`create_file` 新建空文件或文本，`append_file` 追加 UTF-8 文本，`rename_entry` 同目录改名，`file_info` 查属性。示例：`run_evolved({"tool_name":"create_file","arguments":{"path":"host:desktop/测试/README.md","content":"说明"}})`。用实际托管 ID，父目录须存在；追加必传 content，改名传 new_name（单个名称）。不覆盖，不用纯文本冒充 Office 或 PDF。dry_run 仅预览。

> L1 · Phase 23 M4 · Phase 30 收敛。  
> **调用**：日常改 agent root 内已有文件用 `patch_file`；`write_text` 用于 agent root 内新建或几乎整文件重写。host 原位文本编辑使用 `read_file` + `run_evolved(tool_name="patch_file")`，遵循 host scope 与逐次确认。

| 工具 | 作用 |
|------|------|
| `write_text` | **新建/覆盖** agent root 内文本文件（见 WRITE-SCOPE）；不接受 host 路径 |
| `patch_file` | active 单文件文本修补；host 仅可修改已存在、通过 host scope 校验的普通文本文件，且必须提供 `base_hash` 并逐次确认 |
| `copy_move` | 复制或移动文件/目录（agent 树内；`host:` 路径见 builtin + 托管区 overlay） |
| `move_to_trash` | 可恢复暂存：agent root 移到 `_trash/`；Windows `host:<id>/` 移到托管根目录 `.my-agent-trash/`，不是系统回收站。支持 `dry_run`；其他系统的 host 路径暂不支持 |
| `design_document` | 按四种软件设计文档类型生成结构化 Markdown 或 DOCX；项目内优先写入 `workspace/<id>/docs/` |

## 已归档

| 工具 | 替代 |
|------|------|
| `append_text` | 新建用 `write_text`；改已有用 `patch_file` |
| `host_copy_move` | `copy_move` + `host:` 路径，或受控 host 写（见 HOST-SCOPE） |
| `host_read` / `host_list` / `host_grep` | 已归档；当前由 builtin `read_file` 支持 host 文本读取，编辑见下节 |


## Host 文本读写

先用 `read_file` 读取目标，再以该次读取返回的 `base_hash` 调用 `run_evolved(tool_name="patch_file")`。host 模式只修改已存在文件；没有 host `write_text` 新建或整文件覆盖入口。

- `read_file` 必填 `path`；支持 `offset`、`limit`（默认最多 500 行，硬上限 2000）、`line_numbers`、`encoding`。host 文本上限 512 KiB；普通文本结果含 `content`、`encoding`、原始字节 SHA-256 `base_hash` 及路径/大小/行切片信息。PDF 提取不提供文本编辑所需的 hash/编码。
- 优先使用 `host:<id>/相对路径`。经标准 executor 调用也可传绝对路径，但必须唯一映射到具备相应 read/write 权限的登记 root；重叠 root、symlink/reparse 路径拒绝。host 目标必须是普通文件，拒绝多硬链接。
- 自动支持严格 UTF-8、UTF-8 BOM、带 BOM 的 UTF-16 LE/BE；其它编码需显式传 `gb18030`、`gbk`、`utf-16-le` 或 `utf-16-be`。将读取回执中的 `encoding` 传给编辑。无效文本、NUL/替代字符或不允许的控制字符拒绝。行号前缀仅用于展示，不是原文锚点。
- `patch_file` 参数支持 `path`、`find` + `replacement` 或 `hunks`（兼容别名 `replacements`）、`base_hash`、可选 `encoding`、`dry_run`、`patch_id`；host 模式强制使用刚读取的 hash。锚点须唯一匹配；支持 `start_line` + `end_line` + `replacement` 行范围。
- `dry_run=true` 不写入、不触发写确认。实际写入复核 hash 与目标身份；过期 hash、授权变化或确认期间文件变化都会拒绝。普通 host 写入逐次确认且不允许 `a` 免确认。保留 BOM/编码和未修改文本换行；新增/替换内容按相邻原文换行编码。
- 单文件操作，不是 unified diff 应用器，也无跨文件事务。采用同目录临时文件替换并回读核对，但不是文件系统 compare-and-swap，外部编辑仍有竞态窗口。异常可能返回 `write_state=unknown`，ledger 失败也可能返回 `applied_unledgered`；遇到失败或不确定回执先重读核实，勿盲目重试。`ask` 模式不执行 host 写入。

## 注意

- 除明确支持 `host:` 的工具外，路径相对 agent root；项目内优先 `workspace/<id>/…`。
- 大段正文优先 staging + 短路径，避免超长 JSON。
- **换行（BUG-025 · fixed）**：`write_text` / `patch_file` 落盘前规范化 LF，避免 Windows CRLF 上 `\r` 增殖；已污染文件可一次 `write_text` 覆盖清理。
- **Vue / 多行源文件 >6KB**：禁止 inline `content`；用 `workspace/_staging/<name>` + `content_workspace_path`。
- **多行块插入**（empty slot、skeleton）：勿用 `start_line`+`end_line` 单行替多行；用 **find 唯一锚点** 或 staging 整文件。
- **patch_file v2（experimental）**：可用 `hunks=[{find,replacement}, …]`、`base_hash`、`patch_id`、`dry_run`；仅对单个文件原子校验/落盘，不是 unified diff 解析器，也没有跨文件事务。所有 hunk 先在内存中校验，任一失败都不落盘；相同 `patch_id` 会查 `data/patch-ledger.jsonl` 并幂等跳过。返回 `write_state`：`not_applied` / `applied` / `applied_unledgered`；后者表示文件已写入但 ledger 记录失败，先复读核 hash，**勿盲目重试**。
- **不要**为「追加一行」再造分域工具；用 `patch_file`。
- **项目绑定**下：`patch_file` 与覆盖已有文件的 `write_text` 由执行器 `write_policy` 根据意图、绑定、路径、风险及确认策略判定；仍受写入范围和其他安全约束。旧计划门不是普通项目的通用授权前提。见 [CONFIRM-PIPELINE.md](../../../docs/CONFIRM-PIPELINE.md)。
