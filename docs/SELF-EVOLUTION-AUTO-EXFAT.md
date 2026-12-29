# F 盘 exFAT：自我改造自动模式

这是稳定开发桌面主动打开的 **sandbox 实验窗口**，默认关闭。在实验窗口的「动手」模式里，明确的自我改造请求不需要逐步确认。「只聊」和附带文件的消息不启动这条流程。稳定区和数据不需要搬走，不需要挂载 NTFS 虚拟盘；可在注册实验区直接编辑预览源码，也可走独立实验仓库的候选验证。明确授权合入时，Worker 才可以把本次通过验证的候选合到稳定区。

## 日常使用：双车道 → 启动自动改造

在 Windows 上用现有方式打开稳定开发桌面，然后点 **双车道 → 启动自动改造**。第一次点击会检查 Git、项目 Python、Docker Desktop Linux 和已配置的 `0x567-flash`；按需创建受控 sandbox、准备独立实验仓库、验证镜像和默认档案。不要另外开终端，也不用手填端口。缺少 Docker Desktop、Python 或模型凭据时，入口会提示补哪一项，不改用其他模型。

成功提示「自动改造窗口已就绪」表示后端已启用自动模式、界面已加载并且新窗口已显示。请在标题带「自动改造实验区」的窗口输入任务，不是在原稳定窗口里输入。实验窗口使用稳定版界面与后端代码、独立的 sandbox 会话；实验 Git 仓库默认在稳定目录的同盘同级（例如 `F:\my-agent-auto-target`）。重复点击会唤起已有窗口；打包版和固定控制入口不提供此按钮。

一键入口使用默认的执行生命周期档案，不覆盖已有策略、目标目录或用户改动。需要扩大授权文件范围、使用不同本地测试镜像或自定义档案，使用下方手动入口。

在「动手」里用自然语言告诉 Worker。桌面一键入口复用普通聊天的上下文构造和工具循环：`0x567-flash` 看到本会话最近几轮原文，再决定直接回复、澄清还是调用工具；不把最后一句单独交给第二个模型分类。会话窗口不同，不会自动拼上稳定区或其他会话的聊天。

- 「看看稳定区和实验区有哪些差异，先不要改」只看两边提交领先数和未提交源码范围。
- 「直接在预览实验区改这个文件，先不提交」允许在注册实验区内查看、新建、编辑或删除源码，不逐文件弹确认；不自动跑测试、提交或合入。
- 「在独立实验仓库修好并验证，先别合入」只生成并验证候选，不写稳定区。
- 「把本窗口刚验证通过的改动合入稳定」只采用本会话在当前 Worker 进程内最近一次成功候选。若窗口已经关闭或没有可核验候选，不会猜测或发布整个分支。
- 「修好，测试通过就合入稳定区」对本次改造和随后的合入一次授权；无需另外找提交、点按钮或逐项确认。
- 「把稳定区刚改的那次修复同步到实验区」会发现受支持并可验证的提交，选定后应用到注册 sandbox；不要求提前填同步 JSON。见[选定同步](./SELECTED-SYNC-WORKER.md)。
- 「以稳定区最新提交为准，直接丢弃实验区源码差异」对齐注册实验区工作文件。前文若已说明来源，本轮可只说「直接丢弃实验区差异」。要包括稳定区未提交的源码，明确说「以稳定区当前磁盘上的源码为准，包含未提交的改动」。重建不移动分支或暂存区，双车道仍可能显示未提交差异。重建不覆盖配置、数据、凭据和依赖，也不会改任何稳定区文件；实际替换前会把受影响的实验源码保存在本机临时恢复快照。

开工前，Worker 只把稳定区**已提交且命中授权文件或验证依赖**的变化带入独立实验基线；不会跟随其他 Agent 的未提交改动。合入时会对照最新稳定提交重建候选，并分别跑稳定基线和候选检查；验证期间稳定区推进时会重新计算，旧验证结果不能用于新提交。没有冲突的既有未提交改动会保留，已暂存的同一文件、无法解决的重叠或回归失败会阻止自动合入。不会推送远端，也不会绕过已有文件范围和固定检查。

## 关闭和排障

| 情况 | 应对 |
|---|---|
| 只想退出自动改造 | 等本轮结束，关闭「自动改造实验区」窗口；稳定窗口保持运行。 |
| 想退出两边，或重启以加载新代码 | 等任务结束，从 Windows 托盘右键 **my-agent → 退出**。稳定版会通知它启动的实验窗口退出，等待专属后端收尾；仅关闭稳定主窗口或点「回到对话」不是退出。退出后重新打开稳定版，直接点「启动自动改造」。 |
| 提示实验会话被占用 | 等真正占用的普通实验运行时、其他窗口或终端结束；不会抢占，也不要手动删锁。若刚退出，稍等后重试。刷新会话历史不会为了读列表启动普通实验运行时。 |
| 窗口没显示或加载失败 | 查看按钮下的具体提示；确认稳定开发桌面仍运行，修正依赖或运行时问题后再点。失败不等于已进入可用的 Worker。 |
| 历史刷新后出现疑似重复消息 | 先核对是否只是显示重复，不要重复提交操作或清理历史。当前版本会核对保存回执与历史身份；自动工作记录的提示不等于聊天写入失败。见[会话回放](./DESKTOP.md#会话回放与保存状态)。 |

退出有超时兜底；若日志标记退出状态未知或强制终止，不把它当作已确认释锁。应先核对占用者再重开。

## 手动启动和自定义档案

下面以 `F:\my-agent-main\.worktrees\sandbox` 为启动检出。先确认开发环境的 `.venv`、`desktop/node_modules` 和 Docker Desktop 的 Linux engine 已可用。下面的镜像仅安装 Python 和 pytest；不要把项目或聊天数据放进镜像。若要测试更多模块，在可信镜像中提前安装它们依赖的包，再固定新的本地镜像 ID。实际改造时不会下载镜像、依赖或联网测试。

如果本机已有 `my-agent-auto-verifier:pytest-8.3.5`，可一次初始化并启动。真人试用和自动化验收的真实模型统一用 `0x567-flash`：

```powershell
Set-Location 'F:\my-agent-main\.worktrees\sandbox'
.\scripts\start-self-evolution-auto.ps1 -Initialize -ModelId 0x567-flash
```

默认档案仅允许改 `execution_lifecycle.py` 并验证对应测试，适合先体验。其他模块请调整策略的源码与测试列表。若需从零准备镜像或自定义档案，可手动执行下面步骤（不要在已经初始化后再次 clone）：

```powershell
Set-Location 'F:\my-agent-main\.worktrees\sandbox'
$root = (Get-Location).Path
$target = 'F:\my-agent-auto-target'
if (Test-Path -LiteralPath $target) { throw '目标已存在：请核对仓库，不要覆盖它。' }
git clone --no-local --single-branch --branch experiment/sandbox $root $target
if ($LASTEXITCODE) { throw '实验仓库创建失败' }
git -C $target branch -m experiment-base
if ($LASTEXITCODE) { throw '实验基线分支准备失败' }
# 自改进只使用本地 Git 对象；无需留下推送入口。
git -C $target remote remove origin
if ($LASTEXITCODE) { throw '不能移除实验仓库的来源远端' }

# 如本机还没有该验证镜像，先由操作者构建一次。这一步可能联网下载依赖。
docker --context desktop-linux build --tag my-agent-auto-verifier:pytest-8.3.5 '.\tools\self-evolution-verifier'
if ($LASTEXITCODE) { throw '构建验证镜像失败' }
$image = docker --context desktop-linux image inspect my-agent-auto-verifier:pytest-8.3.5 --format '{{.Id}}'
if ($LASTEXITCODE) { throw '找不到本地验证镜像' }
$policy = Join-Path $root 'data\self-evolution-auto.policy.json'
if (Test-Path -LiteralPath $policy) { throw '已存在启动策略：请直接编辑，不覆盖。' }
[ordered]@{
  schema = 'self-evolution-auto.v1'
  target_root = $target
  model_id = '0x567-flash'
  test_image = $image
  editable_files = @('agent-core/execution_lifecycle.py')
  verification_files = @('agent-core/execution_lifecycle.py', 'agent-core/tests/test_execution_lifecycle.py')
  tests = @('agent-core/tests/test_execution_lifecycle.py')
  max_attempts = 3
  test_timeout_sec = 90
} | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $policy -Encoding utf8
```

确认 sandbox 已配置 `0x567-flash` 的凭据，不在策略文件中写 API key。如果以前已初始化，直接把现有策略的 `model_id` 改为 `0x567-flash` 并重启，不要重新 clone，也不要用 `0x567` 别名代替精确的注册 ID。此兼容入口仍使用单条意图路由；走受控自改造时，只向改造服务发送 `editable_files` 指定的 Git 基线源码。它不提供桌面一键入口的原生重建和直接源码编辑工具。配置文件是启动方的长期授权，不由 LLM 生成或修改。

```powershell
Set-Location 'F:\my-agent-main\.worktrees\sandbox'
.\scripts\start-self-evolution-auto.ps1
```

策略文件会被保留；以后只运行这个启动器。它为本次启动随机生成连接令牌并使用独立的本地端口；端口占用时改用参数 `-Port 5176`，不要连到稳定实例。关闭自动模式时改用普通启动入口。不设置系统环境变量。

## 运行、验收和回退

在「动手」输入带明确范围与验收点的请求，例如「在本应用实验区调整执行生命周期的某个具体行为，保留原有停止语义」。LLM 判断意图、提出改动并审阅，程序自动运行基线与候选两套相同的定向测试；失败可有限返工。把模型改动约束为指定的**已跟踪 Python 源文件**，不能修改测试文件、任意运行宿主命令或推送。仅 Python/pytest 档案，暂不支持依赖插件的测试、前端运行验收或修改未授权文件。基线测试失败、镜像不可用、无测试通过或审阅未通过，都不会发布提交。

成功只推进独立仓库的 `experiment-auto` 分支引用；不覆盖 `experiment-base` 工作树，不把多个文件逐个写进稳定区。下一轮沿 `experiment-auto` 继续。跑以前或运行中不要签出/改动这个引用。查看：

```powershell
git -C 'F:\my-agent-auto-target' log --oneline experiment-base..experiment-auto
git -C 'F:\my-agent-auto-target' diff experiment-base...experiment-auto
```

回退时停止自动模式，在**另一个审阅分支**从 `experiment-auto` 创建回退提交再复核；不要强制重置用户工作树。需要采用到稳定区时，从一键专属窗口对本次合格候选明确授权合入；手动模式不提供这一自动合入能力。若改为人工合入，先审查候选、冲突和固定验证。合入稳定也不是生产发布。

验证容器使用预配置的本地 Linux 镜像，候选只经管道送入容器临时目录，不挂载 F 盘、宿主凭据或 Docker socket，不允许容器联网。现有 Docker 自身的镜像/虚拟机存储位置不由项目控制。exFAT 并不提供本地多用户文件隔离：这个模式只用于可信单机开发环境，不适用于多个不互信账户共同写目标盘的场景。

## 验收约定：真实模型只用 0x567

- 专属对话、生成、失败返工、审阅，统一使用同一条 `0x567-flash` 配置；不走默认 Flash/Pro，也不切换其他供应商。凭据缺失、接口不可达或模型输出不合规，记录具体失败阶段，不用其他模型补过。
- 本地 Python、Docker、Git 与 WebSocket 的定向测试，以及固定响应的模型回放，不调用外部模型。分别记录真实模型验收与本地定向测试，不能用后者代替前者。日常无需跑全量测试。
- 真实验收只把合成测试请求或试用档案批准的 Git 源码发给 0x567，不发送稳定区脏改动、附件、聊天记录或密钥。

### 最短验收路径

1. 通过「双车道 → 启动自动改造」，以 `0x567-flash` 启动专属实验窗口。关掉本轮无关的自动识别等后台模型功能，再在「动手」发「聊聊执行生命周期为什么要区分取消与失败，先不改代码」，预期是正常回复、没有新实验提交。不要把该消息当成自我改造授权。另在合成 checkout 里复测两轮重建对话，避免拿真实实验区的未提交改动试丢弃。
2. 再发「请现在改造本应用的实验仓库：在 `execution_lifecycle.py` 里给 `ExecutionLifecycle` 的说明补一句中文，明确这个类只维护执行状态，取消模型和关闭工具由调用方负责；不要改运行逻辑或测试。」预期：基线和候选的定向测试跑完，无逐步确认，返回 `experiment-auto` 的提交号。若测试或审阅失败，应报告原因且不推进分支。
3. 查 `experiment-base...experiment-auto` 的差异，确认只改了指定文件；`experiment-base` 的检出、暂存区和稳定区保持原样。记录模型注册 ID、是否弹确认、测试结果和提交号。真实 0x567 请求成功且产出符合目标，才记为通过。

## 本机验证记录

此前在 F 盘 exFAT 临时仓库验证了真实 Docker、Git 和已认证 WebSocket 的路径：匿名连接拒绝，模型给出修改和审阅后自动提交，零次逐步确认；独立测试验证候选行为，原工作树、HEAD 和索引未改动。固定模型响应的回放也验证了候选测试失败后的返工。那次真实模型是 DeepSeek Flash，仅作历史记录，**不计为本次 0x567 验收**。随后在合入候选上用 `0x567-flash` 做了单独实测：普通讨论语义判为聊天；明确的合成需求由同一模型生成并审阅修改，合入候选的已认证 WebSocket 中零次确认，真实 Docker 跑定向测试后自动提交到 F 盘临时实验分支。独立验收用例在改前失败、改后通过，检出、HEAD 和索引未变。这不是正式 Electron 窗口的验收。后续窗口显示、历史回放及退出释锁另有定向回归。隔离 Windows 进程验证覆盖正常退出、IPC 断开、实验窗口进程结束与再次启动；这不是正式托盘界面验收，也没有为这些修复重新调用真实模型。维护者可定向运行 `agent-core/tests/test_sidecar_stdin_shutdown.py`、`desktop/tests/self-evolution-one-click.test.ts`、`desktop/tests/self-evolution-sidecar-shutdown.test.ts` 和 `desktop/tests/user-message-persistence.test.mjs`。
