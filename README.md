# Connect to Codex

[中文使用指南](README.zh-CN.md)

**Connect to Codex lets you work with Codex sessions in the ChatGPT desktop app from the desktop AI assistant you already use.** If your Claude or Gemini desktop client (or another agent) can run local commands on Windows, configure it to call `scripts/codex_ctl.py`. Then you can ask in that same chat, “Have Codex review my uncommitted changes and show me the findings here.”

A terminal, script, editor task or coding agent can run `scripts/codex_ctl.py` and read its JSON output. You can list sessions, read replies, send a follow-up to a running turn and get the text of a finished code review.

## Get started

Download `connect-to-codex.zip` and extract it anywhere. The examples below use the extracted folder as the working directory. [Download the release](https://github.com/AsuZSH/connect-to-codex/releases/latest)

Use Windows 10/11, Python 3.9+ and a configured `codex` CLI on `PATH`. For a shared app-server connection, install `websocket-client` in the Python environment that runs the tool. Automation commands on Python 3.9/3.10 also need `tomli`. Desktop window controls require the desktop app.

## PowerShell

List five recent sessions and show their names and IDs.

```powershell
python -I .\scripts\codex_ctl.py threads --limit 5 | ConvertFrom-Json | Format-Table name,id
```

To send a follow-up now, select the intended session ID from that list. To review its uncommitted changes, run the review command and read `finalText`.

```powershell
$threadId = Read-Host 'Target session ID'
python -I .\scripts\codex_ctl.py send $threadId 'Please also check the empty-input case.' --mode now
python -I .\scripts\codex_ctl.py review $threadId --uncommitted --timeout 1800
```

An idle session starts a new turn. For a running turn, connect to its owning server with `--owner daemon` or `--owner ws://127.0.0.1:PORT`. A successful steer returns the original `turnId`. A private desktop session may require a follow-up in its own chat. If the command reports `delivery:"unknown"`, inspect the turn before sending again.

## Python applications and agents

Run the CLI as a subprocess. On success, `threads` returns a JSON array, including an empty array when there are no sessions. On failure, the CLI can return diagnostic JSON on stdout and a nonzero exit code.

```python
import json
import subprocess
import sys
from pathlib import Path

cli = Path("scripts/codex_ctl.py").resolve()
result = subprocess.run([sys.executable, "-I", str(cli), "threads", "--limit", "5"],
                        capture_output=True, encoding="utf-8")
if result.returncode:
    raise RuntimeError(result.stdout.strip() or result.stderr.strip())
for session in json.loads(result.stdout):
    print(session["id"], session.get("name") or "(untitled)")
```

## VS Code tasks

Open the extracted folder in VS Code. Add this task to `.vscode/tasks.json`, then choose **Tasks: Run Task → List Codex sessions**. If your workspace already has a tasks file, append the task to its `tasks` array.

```json
{
  "version": "2.0.0",
  "tasks": [{
    "label": "List Codex sessions",
    "type": "process",
    "command": "python",
    "args": ["-I", "${workspaceFolder}/scripts/codex_ctl.py", "threads", "--limit", "5"],
    "problemMatcher": []
  }]
}
```

## Claude Code

To use the optional skill, copy the extracted folder to `%USERPROFILE%\.claude\skills\codex-control` so that `SKILL.md` is directly inside it. In Claude Code, enter `/codex-control` with a request such as “List my five most recent Codex sessions.” The skill keeps its original invocation name for existing users.

## More commands

Run `python -I scripts/codex_ctl.py --help` for the full command list, including fork, rename, archive and interrupt. The `scripts` folder also contains `automations.py` for local schedules and `desktop.ps1` for desktop window controls. See the [usage guide](SKILL.md) and [troubleshooting notes](references/troubleshooting.md).

To run the unit tests from the extracted folder, use `python -I -B -m unittest discover -s scripts`.

## Safety and license

New sessions default to a read-only sandbox and the CLI declines approval requests by default. Session output and prompt files may contain private project data. See the [safety rules](SKILL.md#safety-rules).

This independent project is distributed under the [MIT License](LICENSE). Codex, ChatGPT and Claude are trademarks of their respective owners.
