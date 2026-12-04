# ~/.codex layout (shared by the ChatGPT desktop app and the CLI)

Root: `%USERPROFILE%\.codex` (override with `CODEX_HOME`). Read these files read-only; the desktop app owns and rewrites them.

| Path | What it is |
|---|---|
| `config.toml` | user config (model, provider, sandbox, approval, plugins, projects, desktop prefs). Contains bearer tokens: never print values. A `config.toml.bak-*` may exist |
| `sessions/YYYY/MM/DD/rollout-<timestamp>-<thread-id>.jsonl` | one rollout log per session. Line 1 is `type:session_meta` with `payload.{id,cwd,originator,cli_version,model_provider,source,thread_source,timestamp}`. Later lines are `event_msg` (e.g. `task_started`) and `response_item` records |
| `archived_sessions/` | archived rollouts |
| `session_index.jsonl` | append-only `{id, thread_name, updated_at}`; the same id can appear several times (renames), the last line wins |
| `history.jsonl` | `{session_id, ts, text}` prompt history |
| `thread_history_1.sqlite` | paginated thread history; tables `thread_turns`, `thread_items`, `thread_realtime_items`, `thread_history_projection_state`. Open with `mode=ro` only, and never while writing |
| `automations/<id>/automation.toml` | desktop automations (see below) |
| `.codex-global-state.json` | desktop UI state: project order, pinned threads, queued follow-ups, window bounds. Do not edit |
| `AGENTS.md` | global agent instructions for Codex |
| `attachments/`, `cache/`, `browser/`, `computer-use/`, `plugins/`, `.sandbox*`, `.tmp/` | runtime data; leave alone |
| `app-server-control/app-server-control.sock` | control socket of the managed daemon (only exists if `codex app-server daemon start` was used; the desktop app does not use it) |

Originator values seen: `Codex Desktop`, `codex_work_desktop`, CLI sessions.

## automation.toml

Keys: `version`, `id`, `kind` (`heartbeat`), `name`, `prompt`, `rrule` (iCalendar, e.g. `FREQ=MINUTELY;INTERVAL=15`, `FREQ=HOURLY;INTERVAL=2`), `status` (`ACTIVE` | `PAUSED`), `target_thread_id`, `created_at`, `updated_at`. Use `scripts/automations.py list|show|pause|resume`. The app may only notice a change after a restart.

## Desktop app on disk

- Package: `OpenAI.Codex` (Store/MSIX), install dir under `C:\Program Files\WindowsApps\OpenAI.Codex_<ver>_x64__<publisher>\app\ChatGPT.exe`.
- AUMID: `OpenAI.Codex_2p2nqsd0c76g0!App`, launch with `Start-Process shell:AppsFolder\<AUMID>`.
- Bundled CLI/runtime: `%LOCALAPPDATA%\OpenAI\Codex\bin\<hash>\codex.exe`, plus `runtimes\` (node, computer-use).
- Running processes: several `ChatGPT.exe` (Electron), one `codex.exe app-server` child, `codex-code-mode-host.exe`, `codex-windows-sandbox-service.exe`. No `codex://` or `chatgpt://` protocol handler is registered.
- The UI Automation tree exposes only the window frame and title-bar buttons; page content is not reachable. Use `desktop.ps1 screenshot` for a visual check.

## Finding a session by hand

```bash
grep -h "keyword" ~/.codex/session_index.jsonl | tail -n 5
ls -t ~/.codex/sessions/2026/11/*/ | head
```

Prefer `codex_ctl.py threads --search KEYWORD`, which uses the app-server index.
