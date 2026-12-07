# 个人工作流

## 整理类 evolved 工具

以下工具经 `run_evolved` 调用（`status=active` 即可，**不**要求先确认 workflow 主题）。只读扫描无需等待额外的人工预览确认，但仍须遵循工具自身及 Executor 的确认策略；移动、重命名等修改先用 `dry_run: true` 检查预览，再按 Executor 的风险和确认策略执行，不能自行绕过授权。`path` 均相对 **workspace**。
细节也可：`read_file evolve/tool-catalog/buckets/organize.md`。

| 工具 | 作用 |
|------|------|
| `sort_by_extension` | 顶层文件按扩展名移入 `pdf/`、`txt/`、`_no_ext/` 等子文件夹 |
| `rename_batch` | 顶层文件批量重命名：`prefix` / `suffix` / `replace` / `number` |
| `flatten_dir` | 把子目录中的文件提升到指定目录顶层 |
| `dedupe_by_name` | 按文件名扫描重复项（**只报告**，不删除） |
| `archive_by_date` | 顶层文件按修改日期移入 `YYYY-MM/` 子文件夹 |

典型顺序：`dedupe_by_name` 查重 → `sort_by_extension` 或 `archive_by_date` 分类 → `rename_batch` 统一命名 → `flatten_dir` 收拢深层文件。

## common 文件工具

改已有文件用 `patch_file`（读过再用唯一 find）；`write_text` 只用于新建或几乎整文件重写。二者直接调用同名函数，不要套 `run_evolved`。`copy_move` 复制/移动 · `move_to_trash` 软删除到 `_trash/` 才经 `run_evolved`。`append_text` 已归档。
