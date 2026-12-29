# Windows 中文命令与本机开发环境感知

## 实现

- Windows `run_command` 使用明确的 UTF-8 PowerShell 控制台编码，并同步设置 `$OutputEncoding`，覆盖 PowerShell 向原生命令 stdin 管道传递 here-string 的路径；Python 进程继承 `PYTHONUTF8=1`。
- `runtime_capabilities.py` 只做轻量本机探测：操作系统与 Agent Python 版本、PowerShell/bash、PATH 上 Python/Node/npm/Git、当前 Python 环境中的 pytest/Playwright，以及 Desktop `node_modules` 是否存在。只报告发现状态，不启动命令、项目或网络请求；主机目录仍按现有读/写/执行授权如实展示。

## 验证

- 在 Windows 临时授权的测试目录中通过真实 `run_command` 执行 `working_dir=host:desktop/斗地主` 的 PowerShell here-string → `python -`，Python stdout 中文往返断言通过。
- 定向命令：
  `python -m pytest agent-core/tests/test_run_command_local_environment_acceptance.py agent-core/tests/test_host_command.py agent-core/tests/test_runtime_capabilities.py agent-core/tests/test_run_command.py -q`
- 结果：**26 passed**。解释器为仓库 `.venv\Scripts\python.exe`；pytest 9.1.1、Playwright Python 包可导入。
- 未运行全量测试、未调用真实模型、未向外部服务发送测试数据。
