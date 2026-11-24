# 自我改造 Worker：改造、合入与选定同步

在已认证的「自动改造实验区」切到「动手」。两种方向都可以用自然语言发起，但它们不是一次无条件的全量双向合并：

| 想做什么 | 可以怎么说 | 成功结果 |
|---|---|---|
| 检查两区状态 | 「看看稳定区和实验区有哪些差异，只检查。」 | 返回提交领先数和有限的未提交源码路径，不读取文件内容、不写入。 |
| 直接改实验预览 | 「在注册实验区直接修改源码，先不提交。」 | 仅修改注册 sandbox 源码；这不是可合入的已验证候选。 |
| 验证刚改过的预览 | 「去测试」或「测一下刚才改的计算器。」 | 按本会话唯一匹配的未合入改动记录，在隔离容器里跑相关回归并报告范围和结果；不改源码、不提交、不合入。 |
| 用稳定区重建实验源码 | 「以稳定最新提交为准，明确丢弃实验区源码差异。」 | 按稳定 HEAD 对齐注册 sandbox 工作文件。显式指定「包括稳定区未提交源码」才按稳定区磁盘内容对齐；Git 分支、索引、本地数据和配置不动。 |
| 改实验候选，不碰稳定区 | 「改进执行生命周期的取消提示，先在实验区验证。」 | 验证后推进独立实验仓库的 `experiment-auto` 引用。 |
| 把本窗口的合格候选合入稳定区 | 「把本会话刚验证通过的改动合入稳定。」也可在提出改动时明确要求「测试通过就合入稳定」。 | 按当前稳定基线重新验证并生成本地稳定提交；不推远端，也不把注册 sandbox 顺便追平。仅引用本会话在当前 Worker 进程中的合格候选。 |
| 把其他 Agent 已提交的稳定修复同步到实验区 | 「把稳定区刚合入的执行生命周期修复同步到实验区，保留实验区原本的改动。」 | 通过验证后只写入注册 `.worktrees/sandbox/` 中授权的文件；不自动提交。 |

桌面一键启动的专属窗口使用普通聊天上下文。前文用于理解本轮指代，不单独构成写入授权；例如先约定「稳定版为来源」，再说「直接丢弃实验区差异」，写入目标仍是实验区。方向或候选不明确时澄清。关闭窗口后，不要把新进程当作还能识别上次可合入候选；先核对实验提交。仅稳定 → sandbox 的选定同步会调用 `sync_selected`。

「去测试」只验证能对应到实验预览记录的当前源码。改动已被别处覆盖、无法唯一定位、没有相关测试或本地隔离环境不可用时，会说明未能验证的原因，不改走其他任务，也不会跑全量测试。隔离测试不启动桌面、不调用真实外部 MCP，不代替用户点验或正式合入前的验证。

## 稳定 → sandbox：不手填策略

从稳定桌面点 **双车道 → 启动自动改造**，在新窗口的「动手」里说明要同步的修复。Worker 只会检查可定位的稳定区提交和本机可运行的固定回归；超出默认授权、被后来改动覆盖或缺少固定验证的候选会被拦下，不猜范围、不追平分支。首次用到同步会从已提交的 Dockerfile 准备本机混合验证镜像，后续复用。只有定向验证通过才写入注册 sandbox。

注意：用于自动改造的独立实验仓库基线会在开工前自动跟随当前任务的稳定变更。这个临时基线更新不等于改写注册 sandbox；要把选定稳定改动实际写入注册 sandbox，请明确说要同步。

## 手动启动：显式策略（兼容入口）

- 使用现有 [自动改造启动入口](./SELF-EVOLUTION-AUTO-EXFAT.md)，策略模型必须是精确注册 ID `0x567-flash`。手动选定同步服务不会收到两区根目录、聊天历史、私有数据文件或未选路径。
- 从安装源码根目录构建可信验证镜像，并取得本机不可变的 `sha256:<64 位>` 镜像 ID：

  ```powershell
  docker --host npipe:////./pipe/dockerDesktopLinuxEngine build -t my-agent-selected-sync:local tools/selected-sync-verifier
  docker --host npipe:////./pipe/dockerDesktopLinuxEngine image inspect my-agent-selected-sync:local --format '{{.Id}}'
  ```

- 在稳定区 `data` 或其他操作者控制的位置配置策略。从同一个 PowerShell 启动现有入口，使子进程继承 `$env:MY_AGENT_SELECTED_SYNC_POLICY = 'F:\my-agent-main\data\selected-sync.policy.json'`。**不能**使用 sandbox 中的文件授予同步权。没有配置时，手动启动不开放同步；一键入口仍使用内建档案。显式配置会覆盖一键入口的内建同步策略，错误配置不会回退到自动授权。策略默认为仅验证候选，显式设 `publish_enabled: true` 后，本策略授权的同步通过检查即可写入，无需逐条确认。

策略示例（需替换完整 Git SHA、镜像 ID 和范围；文件为 JSON）：

```json
{
  "schema": "selected-sync.v1",
  "stable_root": "F:/my-agent-main",
  "source_ref": "refs/heads/codex/self-hosting-e2e",
  "image": "sha256:<本机固定镜像 ID>",
  "publish_enabled": false,
  "profiles": [{
    "commit": "<已授权稳定提交完整 SHA>",
    "selected_paths": ["agent-core/execution_lifecycle.py"],
    "verification_paths": ["agent-core/tests/test_execution_lifecycle.py"],
    "baseline_checks": ["agent-core/tests/test_execution_lifecycle.py"],
    "candidate_checks": ["agent-core/tests/test_execution_lifecycle.py"]
  }]
}
```

可登记最多四个已授权提交；`selected_paths` 只能来自对应单父提交本身的增改。将检查依赖的源码、配置和只读 fixture 列入 `verification_paths`，不含已选路径。测试用例由操作者固定：基线覆盖实验区已有行为，候选还须覆盖新功能；新增的固定回归测试可由该稳定提交提供。混合前后端改动要有两类检查。Docker 只接收构建的快照，不挂载工作盘，不联网、不自动下载依赖。文档、Dockerfile 不会被当成执行指令。

## 选定同步的能力与边界

- 工具只允许查看已选文件中具体冲突块。未冲突内容由 Git 用**本次提交的父版本**做三方合并。LLM 可以合并一个或多个已查看的块，不能指定工作区路径、扩大范围、改验证用例或直接运行 Git。
- 宿主分别验证原实验快照与候选；只有已授权且检查通过后，才重新核对两区 HEAD、实验区暂存及相关文件状态，并写入已选文件。成功不等于 Git 提交、推送、稳定区合入或 UI 热重载。
- 候选保存在稳定区 `data/selected-sync/<id>.json`，其中 `verified` 表示是否已通过固定检查。写入中断若无法安全回退，在 `.worktrees/.selected-sync-journal-*/recovery.json` 留恢复材料并停止后续写入。先对照记录和现场再处理残留锁，不强行覆盖并发编辑。
- `sync_selected` 只支持稳定 → 注册的 `experiment/sandbox` 的选定文本新增与修改，不支持删除、重命名、二进制或追平整个历史。要合入专属 Worker 自己的已验证实验改动，请在同一 Worker 里明确授权「合入稳定」，它走独立的验证与采用流程。
