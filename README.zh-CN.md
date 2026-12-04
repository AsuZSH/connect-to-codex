# Connect to Codex

**Connect to Codex 让你从常用的桌面 AI 助手调用 ChatGPT 桌面应用里的 Codex 会话。** 如果你用的 Claude 桌面端、Gemini 桌面端或其他 Agent 支持在 Windows 上运行本地命令，就可以把 `scripts/codex_ctl.py` 接入这个助手。之后，直接在当前对话里说“让 Codex 审查我还没提交的改动，把发现的问题发到这里”就可以了。

你可以从自己的软件里列出 Codex 会话、给正在运行的会话追加要求，也可以发起代码审查并取回正文。各软件共用 `scripts/codex_ctl.py` 这个命令行入口，从标准输出读取 JSON。

下载并解压 `connect-to-codex.zip`，进入解压目录。需要 Windows 10/11、Python 3.9 或以上，以及已配置好、能在终端运行的 `codex`。[下载发布包](https://github.com/AsuZSH/connect-to-codex/releases/latest)

| 调用方 | 可以怎么用 |
| --- | --- |
| PowerShell | 运行 `python -I .\scripts\codex_ctl.py threads --limit 5`，拿到会话 ID 后发消息或审查代码。[终端示例](README.md#powershell) |
| Python 程序或其他 Agent | 用 `subprocess.run()` 传入参数列表，再用 `json.loads()` 读取结果。[Python 示例](README.md#python-applications-and-agents) |
| VS Code | 添加一个进程任务，在命令面板选 **Tasks: Run Task → List Codex sessions**。[可复制的任务配置](README.md#vs-code-tasks) |
| Claude Code | 将解压目录复制到 `%USERPROFILE%\.claude\skills\codex-control`，然后输入 `/codex-control 列出最近五个会话`。[技能安装说明](README.md#claude-code) |

## 给已有会话发消息

`send` 的行为取决于会话当前的状态和 `--mode`：

| `--mode` | 会话空闲 | 会话正在运行 | 会话被其他进程持有（例如桌面端正打开的聊天） |
| --- | --- | --- | --- |
| `now`、`direct` | 开始新一轮并等待回复 | 向正在运行的这一轮追加消息，立即返回原来的 `turnId`（`delivery:"accepted"`），原来那一轮继续运行 | 失败，返回 `delivery:"not_sent"`，不会入队 |
| `queue` | 作为单独的后续一轮排队 | 排在当前这一轮之后 | 可以入队 |
| `auto`（默认） | 同 `now` | 排在当前这一轮之后 | 退回为入队（返回 `mode:"queued"`） |

说明：

- 需要立即送达、可以接受失败时用 `now`；可以稍后送达时用 `auto`。
- 排队的消息只会在当前这一轮结束后、并由持有该会话的一方（通常是桌面端）接手时才会运行。会话空闲且无人接手时，结果会显示 `queued_not_started`，消息没有丢失，也没有执行，可以用 `queue-delete` 删除。
- 单独运行的 `codex_ctl.py` 无法接管桌面端持有的会话，桌面端的服务是私有的，没有端口或管道可连。要立即发送，请使用宿主提供的 `send_message_to_thread`（需用户同意），或用 `--owner daemon`、`--owner ws://127.0.0.1:PORT` 连到真正持有该会话的服务；两者都没有时，请在桌面端的聊天里手动发送。使用 `--owner` 需要在运行工具的 Python 环境安装 `websocket-client`。
- 若返回 `delivery:"unknown"`，说明没有收到确认，先查看该会话再决定是否重发，避免重复发送。

## 代码审查

运行 `review THREAD_ID --uncommitted` 后，工具会等审查结束，并在 `finalText` 中返回审查正文。
