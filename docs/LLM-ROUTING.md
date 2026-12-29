# LLM 模型路由（LLM-ROUTING）

> 版本 **0.1.1** · 2026-08-07 · **状态：T-4202 done（Phase 42-J · IT-440/441）**  
> Phase **42 Track J** · 承接 [AGENT-HARNESS.md](./AGENT-HARNESS.md) **P3 defer**（T-4103）  
> 关联：CURSOR-GAP-NEXT.md（历史引用已淘汰） · [llm_models.py](../agent-core/llm_models.py) · [llm_client.py](../agent-core/llm_client.py) · [ORCHESTRATION.md](./ORCHESTRATION.md) · PLAN-SUBAGENT.md（历史引用已淘汰）
> **2026-10-18**：`plan_partner` 与 `bug_fix` 角色已随任务系统一起移除（下文为历史设计）。终端自动规划直接读 `planning_model` / `PLAN_PARTNER_MODEL`（见 `terminal_plan.py`），兜底为 `main_turn`。

---

## 桌面端接入厂商

在「设置 → 模型与权限 → 管理厂商与模型」添加厂商，选择 OpenAI 兼容或 DeepSeek 协议。两者均使用 Chat Completions。只填域名时自动补 `/v1`，自定义路径作为 API 根地址。远程地址要求 HTTPS，本机回环地址可用 HTTP。

1. 填写名称、地址和 API Key，可直接拉取模型，无需先保存厂商。未保存的密钥仅用于本次拉取。更换服务地址时要重新输入密钥。
2. 测试连接或拉取模型会访问 `GET /models`，不会发送聊天内容。列表可用不保证推理成功。不提供列表的网关可手动填写模型 ID。
3. 导入后核对输入与输出上限、工具、图片和推理能力。列表只提供模型 ID，能力初始值需要按服务商说明调整。保存后，从主代理和子代理下拉框选择已启用模型。要停用或删除已选模型，先切换角色选择。

新配置存入本机 `data/llm_providers.json`，密钥单独保存在 `data/llm_secrets.json`。内置模型和旧 `data/llm_models.json` 自动以只读方式列出，可复制为独立配置，密钥不会随之复制。原密钥管理入口继续可用。以下旧版设计文档中的路由说明以当前 `llm_routing.py` 为准。

## 0. 一句话

**同一套工具、不同步骤用不同模型**——主代理默认走 **pro**，explore/checker/review 等子代理默认走 **flash**；由 Harness 路由在调用点选模型。当前模型目录映射为 `0x567-pro` → `gpt-6.1-terra`、`0x567-flash` → `gpt-6-luna`。

**非目标**：为每个 tool 单独配模型；引入第二套 Agent 产品。

---

## 1. 动机

| 现象 | 根因 |
|------|------|
| 同 API 比 Cursor「瞎试」多 | 工具面已对齐（Phase 41 P1）；**执行环仍单模型** |
| `plan_partner` 与主聊同模型 | 子代理有独立 loop，但模型选择未系统化 |
| Sophnet / DeepSeek 混用 | `llm_models.json` 已有 registry，**无路由策略** |

P4/P5 解决「失败饮食」；P3 解决「**哪一步值得用强模型**」。

---

## 2. 已决（J 系列 · 默认提案）

| ID | 决议 |
|----|------|
| **J0** | **不新增 LLM function**；只改 `resolve_*_model` 与 session 元数据 |
| **J1** | 路由表以 **调用角色（role）** 为主，不以 tool 名为单位 |
| **J2** | 默认：**主代理 tool 循环 = pro**；**子代理 = flash**（可配置） |
| **J3** | **explore / checker** 默认 flash；用户可 env 覆盖（现有 `CHECKER_MODEL` 保留） |
| **J4** | **不按 turn_intent 自动升 pro**（M0）；避免费用失控；M1 可选「单轮用户显式 / 设置项」 |
| **J5** | 模型 id 真源 = **`llm_models` registry**；`meta.json` 只存选用 id，不存 endpoint 密钥 |
| **J6** | 路由变更 **不写 core.txt**；桌面设置可选（M1） |

### 非目标

| 非目标 | 说明 |
|--------|------|
| 多厂商自动 failover | 单请求失败仍走现有 `LLMClient` 错误链 |
| 每 segment 换模型 | 同一 user 消息内主循环模型固定 |
| 替代 `plan_partner` 子代理 | 规划仍走子代理；主聊不直写计划域 |

---

## 3. 路由表（M0）

| 调用角色 | 代码落点 | 默认 tier | 覆盖 env / meta |
|----------|----------|-----------|-----------------|
| **main_turn** | `Agent.run_turn` → `llm_client.chat` | pro | 显式全局主角色选择 → 当前 session 显式 `execution_model` / `llm_model` → `OX567_MODEL_PRO` 配置的 registry 默认 |
| **explore** | `run_explore` | flash | 显式全局子代理选择 → `SUBAGENT_EXPLORE_MODEL` → registry 默认 flash |
| **checker** | `run_checker` | flash | 显式全局子代理选择 → `CHECKER_MODEL` → registry 默认 flash |
| **deliverable_review / topic_routing** | review / `propose_topics_with_llm` | flash | 显式全局子代理选择；topic routing 也可 `PLAN_SPAWN_MODEL` 覆盖 |
| **topic_routing** | `propose_topics_with_llm` | flash | 保持现状 |
| **evolve_checkpoint** | `evolve.py` proposal LLM | flash | 保持现状 |
| **audit** | `governance/audit.py` | pro | 保持现状（治理低频） |

**解析顺序**（每个角色）：

```text
显式 env 覆盖 → session.meta.<role>_model（若设）→ registry.default_{tier}_id → LLM_MODEL
```

---

## 4. 数据模型

### 4.1 `session.meta.json`（可选扩展字段）

| 字段 | 类型 | 说明 |
|------|------|------|
| `llm_model` | string | **已有**；主聊默认模型 id |
| `execution_model` | string? | **新增可选**；空 = 跟 `llm_model` |
| `planning_model` | string? | **新增可选**；`plan_partner` 专用；空 = registry `default_pro_id` |

**不新增** `explore_model` 等到 meta（用 env 即可，低频改）。

### 4.2 API / 桌面（M1 可选）

| 面 | 内容 |
|----|------|
| WS `session.models` | **已有** `llm_models_api` |
| 设置 | 「执行模型」「规划模型」下拉；写入 meta 上述字段 |
| 顶栏 | 可选显示 `flash · 规划 pro` 短标签 |

---

## 5. 实现落点

| 层 | 文件 | M0 改动 |
|----|------|---------|
| **H · 路由** | `llm_routing.py`（新） | `resolve_model_for(role, session, registry) -> ModelEntry` |
| | `llm_client.py` | `chat(..., model_id=)` 已支持；调用方传入 resolved id |
| | `agent.py` | main_turn 用 `execution_model` 解析 |
| | `subagent.py` / `plan_agent.py` | plan_partner 用 `planning_model` |
| **E · 工具目录** | — | **不动** |
| **F · core.txt** | — | **不动** |

### 5.1 与 Phase 41 关系

| Phase 41 档 | 关系 |
|-------------|------|
| P1 proxy | 无关 |
| P2 segment max | 无关 |
| **P3** | **本文即 P3 真源**；T-4103 改指向本文 |
| P4/P5 | 互补；强模型减少规划类胡试，截断/预算减少执行类胡试 |

---

## 6. DOC-04

| 面 | 影响 | 档位 |
|----|------|------|
| LLM 调用 / session meta | 每角色 resolve | P1 |
| plan_partner / subagent | 默认 pro | P1 |
| 桌面设置 | 可选 M1 | P2 |
| 工具 schema / confirm | 无 | — |

**回归预留**：**IT-440**（角色→模型解析）· **IT-441**（plan_partner 用 pro 的 mock）· **S-440**（设置切换后下轮生效）

---

## 7. 开放问题（签字前）

| # | 问题 | 默认倾向 |
|---|------|----------|
| J-Q1 | 主聊用户手动选了 flash，plan_partner 是否仍强制 pro？ | **是**（规划与执行分拆） |
| J-Q2 | `execution_model` 默认是否跟 `llm_model` 同步写入？ | **是**；仅规划单独 pro |
| J-Q3 | M0 是否做桌面双下拉？ | **否**；先 env + meta 字段，桌面 M1 |
| J-Q4 | explore 失败升 pro 重试？ | **否**（defer）；与 TOOL-RETRY 正交 |

---

## 8. 里程碑

| ID | 内容 | 验收 | 状态 |
|----|------|------|------|
| T-4201 | 本文 + TASKS/MAP 挂钩 | DOC-04 可读 | **doc** |
| T-4202 | M0：`llm_routing.py` + agent/plan 接线 | IT-440/441 | **done** |
| T-4203 | M1：桌面双模型设置（可选） | S-440 | defer |

---

## 9. 修订记录

| 版本 | 日期 | 说明 |
|------|------|------|
| 0.1.0 | 2026-08-04 | 初稿：自 AGENT-HARNESS P3 拆出；J0～J6 + 路由表 + IT-440 |
| 0.1.1 | 2026-08-07 | T-4202 标 **done**；§8 里程碑表补状态列 |
