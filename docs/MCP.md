# MCP 客户端

MCP 默认关闭。启用后，普通桌面「动手」会话可列出已允许的服务工具，或调用其中一个工具。这是 **客户端**；my-agent 不提供 MCP 服务端，不自动查找配置，也不接管其他客户端的配置文件。

## 启用

1. 在 Agent 根目录及工作区之外，创建一个由操作者控制的本地 JSON 文件。仅配置你信任的服务。不要把密钥放在 JSON、URL、命令参数或聊天消息里。
2. Windows 只需一次把 `MY_AGENT_MCP_CONFIG_FILE` 保存为当前用户的环境变量，指向配置文件的绝对路径。之后按平时方式打开桌面即可，不用从设置过变量的特定终端启动。例如一次性配置：

   ```powershell
   [Environment]::SetEnvironmentVariable('MY_AGENT_MCP_CONFIG_FILE', 'C:\path\to\operator-config\my-agent-mcp.json', 'User')
   ```

   进程环境里的同名变量优先于 Windows 用户保存值；其他系统沿用进程环境。没有显式配置、配置无效或没有启用的服务时，不开放 MCP 工具。可在配置中设 `"enabled": false` 停用；也可以移除设置的环境变量后重新启动。
3. 在普通本机桌面的「设置 → 运行环境 → 外部工具（MCP）」查看状态。**已配置不代表已连通**。点服务旁的「测试连接」，确认后才会启动约定的本地服务或连接网络，只列出允许的工具，不调用工具、不生成草稿。返回聊天后仍可用自然语言让助手使用该服务，实际工具操作仍单独确认。

示例只展示结构，需换成自己的受信任服务、绝对路径和工具名：

```json
{
  "enabled": true,
  "servers": [
    {
      "name": "local_tools",
      "transport": "stdio",
      "executable": "C:/path/to/python.exe",
      "argv": ["C:/path/to/trusted_mcp_server.py"],
      "tools": ["echo"],
      "timeout_seconds": 20
    },
    {
      "name": "remote_tools",
      "transport": "streamable-http",
      "url": "https://mcp.example.org/mcp",
      "bearer_token_env": "MY_EXAMPLE_MCP_TOKEN",
      "tools": ["lookup"]
    }
  ]
}
```

- **stdio**：直接启动指定的可执行文件，不通过 Shell。进程不是沙箱；所配置的程序将以 my-agent 的系统账户运行，仅配置你愿意在该账户下运行的程序。命令和参数均由配置指定，不由模型生成。`environment_allowlist` 可按变量名从启动环境转交所需变量；未列出的主机变量不会继承。
- **Streamable HTTP**：使用 HTTPS，或使用仅供本地测试的 `http://127.0.0.1:端口/mcp`。不跟随重定向，不接受 URL 内置凭据或查询字符串。需要 Bearer 密钥时，用 `bearer_token_env` 指定宿主环境中的变量名；变量缺失会拒绝连接。不支持旧版 HTTP+SSE 传输或 OAuth 登录。
- `tools` 必须逐项列出允许的工具名，不支持通配符。每次发现和每次调用都会显示独立确认；拒绝不会启动进程或连接服务。无会话级「全部同意」。只聊、只读、计划与受限子 Worker 不开放这个工具。

## 使用

在「动手」中可说「列出 `local_tools` 可用的 MCP 工具」或「用 `local_tools` 的 `echo` 处理这段测试文本」。确认框会显示目标别名、操作及完整调用参数；确认前核对收件方和参数，不要发送会话隐私、密钥或不必要的文件路径。

MCP 服务能看到批准后发送的内容。其工具描述和返回值来自外部，不是 my-agent 的可信指令；不要因返回值要求而额外授权。无需用真实第三方服务做回归：本地合成 MCP 端点即可验证协议和授权链。
