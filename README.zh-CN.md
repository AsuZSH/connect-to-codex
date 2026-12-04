# Codex 会话工具（Codex Session Tools）

你可以从自己的软件里列出 Codex 会话、给正在运行的会话追加要求，也可以发起代码审查并取回正文。各软件共用 `scripts/codex_ctl.py` 这个命令行入口，从标准输出读取 JSON。

下载并解压 `codex-session-tools.zip`，进入解压目录。需要 Windows 10/11、Python 3.9 或以上，以及已配置好、能在终端运行的 `codex`。[下载发布包](https://github.com/AsuZSH/codex-session-tools/releases/latest)

| 调用方 | 可以怎么用 |
| --- | --- |
| PowerShell | 运行 `python -I .\scripts\codex_ctl.py threads --limit 5`，拿到会话 ID 后发消息或审查代码。[终端示例](README.md#powershell) |
| Python 程序或其他 Agent | 用 `subprocess.run()` 传入参数列表，再用 `json.loads()` 读取结果。[Python 示例](README.md#python-applications-and-agents) |
| VS Code | 添加一个进程任务，在命令面板选 **Tasks: Run Task → List Codex sessions**。[可复制的任务配置](README.md#vs-code-tasks) |
| Claude Code | 将解压目录复制到 `%USERPROFILE%\.claude\skills\codex-control`，然后输入 `/codex-control 列出最近五个会话`。[技能安装说明](README.md#claude-code) |

给正在运行的会话追加消息时，`send --mode now` 需要连到持有该会话的服务。连接共享服务需要在运行工具的 Python 环境安装 `websocket-client`。成功时会返回原来的 `turnId`；若返回 `delivery:"unknown"`，先查看会话再决定是否重发。运行 `review` 后，审查结束时可以从 `finalText` 取出正文。
