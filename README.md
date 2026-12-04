# codex-control

A [Claude Code](https://claude.com/claude-code) skill that lets Claude control the ChatGPT desktop app's Codex agent and the `codex` CLI on Windows.

With it, Claude can list, read, create, continue, steer, interrupt, fork, rename, archive and review Codex sessions, hand tasks to Codex, run `codex exec` / `codex review`, query Codex models, config, MCP servers and skills, manage Codex desktop automations, and launch, focus, screenshot or quit the desktop app.

> **Unofficial.** This project is not affiliated with, endorsed by, or sponsored by OpenAI or Anthropic. "Codex", "ChatGPT" and "Claude" are trademarks of their respective owners.

## Requirements

- Windows 10/11
- Python 3.9+ (automation commands on Python 3.9/3.10 require `tomli`)
- Shared-owner direct messaging requires `websocket-client` in the interpreter running the scripts
- The `codex` CLI on `PATH` (`codex --version` should work)
- The ChatGPT desktop app with Codex (only needed for the desktop features)
- Claude Code for skill installation. Other hosts can invoke the Python CLI and read its JSON output.

## Install

Download `codex-control.zip` from [GitHub Releases](https://github.com/AsuZSH/codex-control/releases). Extract the `codex-control` folder into your Claude Code skills directory. The skill entry point should be at the following path.

```
%USERPROFILE%\.claude\skills\codex-control\SKILL.md
```

Then ask Claude things like "let Codex do X" or run `/codex-control`.

## Direct messages and completed reviews

From the skill's `scripts` directory:

```powershell
python -I codex_ctl.py send THREAD_ID "Additional instructions" --mode now
python -I codex_ctl.py review THREAD_ID --uncommitted --timeout 1800
```

A running turn returns `mode:"steered"` and its original `turnId`. An idle thread starts a new turn. Use `--owner daemon` or `--owner ws://127.0.0.1:PORT` to select the existing server owning that session. The desktop host can also expose its native `send_message_to_thread` tool. A private desktop writer requires access through its host. The review command waits for the terminal event and returns the review in `finalText`.

## Layout

- `SKILL.md` - skill entry point and usage rules read by Claude
- `scripts/` - `codex_ctl.py` (session control over the app-server JSON-RPC), `codex_rpc.py`, `outcome.py`, `automations.py`, `desktop.ps1`, plus unit tests
- `references/` - protocol, CLI, local data layout and troubleshooting notes

Run the tests with:

```
cd scripts
python -I test_outcome.py
python -I test_queue_wait.py
python -I test_repairs.py
```

## Safety

By default the skill uses a read-only sandbox and declines approval requests. The automation commands can edit local schedules under `~/.codex`. Restrict access to session output and prompt files, which can contain private project data. Review `SKILL.md` ("Safety rules") before granting Codex write access.

## License

[MIT](LICENSE)
