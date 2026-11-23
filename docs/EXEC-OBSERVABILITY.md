# 执行可观测

桌面/Terminal 的执行态是后端执行生命周期及工具事件的视图，不是独立权限或项目进度真源。

## 实现入口

- `agent-core/execution_lifecycle.py`：一次进程内执行的 run id、状态序列、停止请求和收口结果。
- `agent-core/server.py`：执行桥接与事件发布。
- `desktop/src/shells/chat-state.ts`、`desktop/src/api/ws.ts`：前端事件消费与展示。
- 长驻服务由 `agent-core/services_api.py` 管理，其服务状态与单回合结束状态不可混为一谈。

事件表示可观察到的状态，不自动证明项目测试、发布或功能验收通过。旧的 armed-task/Progress Gate 面板不是当前普通项目执行的必需 UI。

## 模型请求与停止排查

- 在运行实例的 `data/logs/sidecar-YYYYMMDD.log` 查 `event=llm_submission`。`role` 区分主对话、探索、审核、项目 worker、工作记录等来源；`model` 是本地模型档位，`wire_model` 与 `effort` 是实际发送的模型和推理强度（`-` 表示未发送该字段）。
- `correlation` 关联同一个桌面请求，`run` 关联同一个执行，`attempt` 关联一笔 HTTP 尝试。`started` 表示进入 HTTPX，`wire_started` 表示已进入请求报头发送阶段（不代表服务端已收到）。`headers` 记录状态码和服务端提供的 `upstream_request_id`，若没有就用 `-`，不凭模型名或时间猜是哪一笔。
- `event=llm_stop_requested` 记录用户停止的 `run`。在报头发送前取消不会继续发送；已开始的请求可能仍出现在服务商的完成、用量或计费记录里。对账要区分发送、收到报头和上游结束时间。诊断事件不记录消息、请求体、URL 或凭据。

探索有真实活动时，桌面工作动态会在同一条探索记录上标出「正在调用探索模型」或「正在探索读取资料」和轮次。已知少量文件或符号应优先直接读或搜，不默认派分身。
