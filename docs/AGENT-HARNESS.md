# Agent Harness：当前执行链

> 本文仅给源码导航，不复述历史 Phase 路线。安全判断以当前执行代码和专题安全文档为准。

## 默认执行策略

普通「动手」回合默认使用 Thin。模型根据请求决定直接回答、调用工具或委派。图片和视频工具按需通过 `load_tools` 单独加载，加载不执行操作，也不扩大授权。普通本地查询失败不额外强制恢复；网络故障和写入结果不明仍保留恢复保护。

「只聊」、终端、自我进化及限定写入范围的回合不切换到 Thin。需要回退时，在启动后端前设置 PowerShell 环境变量 `$env:MY_AGENT_HARNESS = "classic"`；移除该变量并重启后端即可恢复默认策略。

## 一轮请求

1. `agent-core/turn_intent.py` 解析本轮用户意图；项目普通工作将意图传给 `project_mode.py`。
2. `agent-core/agent.py` 组装可用工具与本轮上下文。`skill_runtime.py` 为当前任务维护常驻轻量目录和已加载正文；用户显式加载失败时在进入工具循环前阻断。Agent 可用 `load_workflow_skill` 按需加载正文。Skill 不授予工具权限。
3. `agent-core/tools/executor.py` 处理调用：校验参数、项目根路径/目标、工具级风险及需要的用户确认，再调度具体工具。
4. 执行状态由 `agent-core/execution_lifecycle.py` 提供；Goal Runtime 在动手回合接入轻量目标与预算状态，不替代工具权限或验证。
5. 工具结果、失败和实际测试结果回到对话；报告须与实际证据相符。
6. 工作记录可在 WorkRecord revision CAS 下追加事项控制事件（入队、等待确认、停止未运行项、继续准备和优先级/依赖元数据）；这些控制不会自动执行 worker。运行中事项仍须经过当前 host cancel 路径及真实终结回执，未知副作用不允许直接继续。

事项记录的控制目前按当前 Session 作用域运行，优先级仅影响概况呈现；尚不是跨所有工作区的统一队列或调度器。应用重开后恢复未终结运行的安全核验也尚未接入自动启动流程。

## 核心安全原则

- 工具可见性不是执行授权。请求意图、绑定项目与根目录范围、目标路径和操作风险分别判断。
- 用户确认对应具体受保护操作；Skill、提示词、项目文档和模型输出均不能绕过 Executor。
- 路径/宿主范围与敏感操作见 [写入范围](./WRITE-SCOPE.md)、[主机范围](./HOST-SCOPE.md)、[运行时安全守卫](./RUNTIME-GUARDS.md) 和 [自托管安全](./SELF-HOSTING-SECURITY.md)。
- 只读子代理限制见 `agent-core/subagent.py`；模型选择和授权边界不可由子代理自行提升。
- `TASKS.md`、Phase 编号、Progress Gate 和旧 runaway 文档不构成当前普通执行的真源或通用授权条件。旧项目/兼容 schema 仍可能识别相关字段。
- Goal Runtime P0 不意味着旧 runaway 自动执行、跨进程 Run 恢复、自动发布或完整验收。

## 当前代码入口

`agent-core/agent.py` · `agent-core/turn_intent.py` · `agent-core/project_mode.py` · `agent-core/tools/executor.py` · `agent-core/write_policy.py` · `agent-core/host_scope.py` · `agent-core/execution_lifecycle.py` · `agent-core/goal_runtime.py` · `agent-core/subagent.py` · `agent-core/skill_registry.py` · `agent-core/skill_runtime.py` · `agent-core/tools/builtin/load_workflow_skill.py`。
