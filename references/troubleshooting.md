# Troubleshooting

First checks: `codex --version`, `codex login status`, `codex doctor`, `python -I scripts/codex_ctl.py models`, `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/desktop.ps1 status`.

| Symptom | Cause | Fix |
|---|---|---|
| `codex: command not found` | npm shim not on PATH | `%APPDATA%\npm` must be on PATH; `npm i -g @openai/codex` if missing |
| `codex login status` says `Not logged in` but runs work | config.toml uses a custom `model_provider` with its own token | normal; only run `codex login` if the provider needs ChatGPT auth |
| `Reading additional input from stdin...` and a hang in `codex exec` | stdin is open and no prompt argument | pass the prompt as an argument, or pipe `< /dev/null`, or use `-` deliberately |
| `Not inside a trusted directory` / git error | cwd is not a git repo | add `--skip-git-repo-check` (exec) or pick a git directory |
| stderr: `ignoring N unrecognized configuration settings` | stale keys in config.toml for this version | harmless; `--strict-config` would turn it into an error |
| `daemon version` fails with os error 10050 on `app-server-control.sock` | no managed daemon running (the desktop app's server is a private stdio child) | not needed; `codex_ctl.py` spawns its own app-server. `codex app-server daemon start` only if a daemon is really wanted |
| Garbled Chinese in thread names | Python reading a child pipe with the console code page | scripts decode as UTF-8; in your own code read bytes and decode `utf-8` |
| PowerShell error mentioning `unsetenv.Name` | Git Bash expanded `$_` inside double quotes | put the PowerShell in a `.ps1` file and run it with `-File` |
| `ExecutionPolicy` error | script execution disabled | add `-ExecutionPolicy Bypass` to the powershell call |
| Turn never finishes, no output | a server request (approval, user input) was not answered | use `--approval never`, or `--approve-commands/--approve-edits`; check `interrupt` |
| No `item/agentMessage/delta` events | provider does not stream agent deltas | read `turn/completed` items; the scripts already do |
| `thread/start` ok but `turn/start` says thread not loaded | resumed/older thread | call `thread/resume` first (`send` does this) |
| New thread not visible in the desktop sidebar | `--ephemeral` used, or the sidebar has not refreshed | omit `--ephemeral`; reopen the project or restart the desktop app |
| `screenshot` is black or blank | window minimized or on another virtual desktop | run `focus` first, then screenshot; secure/protected surfaces may stay black |
| `launch` returns `launched:false` | package missing or first start slow | check `status.installed`; wait and retry; `codex app` offers the installer |
| Windows sandbox errors | sandbox setup not finished | `codex doctor`; `[windows] sandbox = "elevated"` needs the sandbox service (`codex-windows-sandbox-service`) |
| `Error: failed to connect ... remote` | `--remote` address wrong or server down | drop `--remote`, or start the server and check the token env var |

## Busy threads and queued messages

- For immediate delivery use `--mode now` and the owning server. `mode:"steered"` identifies the live turn that acknowledged the message. On a private desktop thread use the native host tool where available.
- `thread/queue/add` returns a submission receipt. Check `queuedId` before moving or deleting it. An idle thread may leave submissions pending until its owner resumes it.
- Busy detection combines the rollout log with the newest turn. The log value `stale` (30 min of silence after `task_started`) is only a hint: if the newest turn is finished the thread is `idle`; if it is unfinished the state is `busy`, or `stalled` when there is evidence it stopped (see "Handling outcomes" in `SKILL.md`). Choose the route explicitly with `--mode now` (send immediately, may fail) or `--mode queue` (run after the current turn).
- The Windows sandbox may refuse to start processes in read-only threads (a test `ping` was blocked); that is a sandbox limit, not a queue problem.

## Active writer, lagging state, big output

| Symptom | Cause | Fix |
|---|---|---|
| `send` says "already has an active writer" while `state` is idle | another server holds the writer | `auto` can queue. For `now`/`direct`, follow the owner guidance in `SKILL.md` and inspect `delivery` before retrying |
| `state` shows stale/idle while a queued message runs | log and turn status lag; turn shows `interrupted` without `completedAt` first | `state` now checks the newest turn; use `wait` instead of polling by hand |
| `read --turns` floods the context (7 MB) | full item history | `read --last N`, `read --summary`, or `--out FILE` |
| Chinese shows as garbage in Git Bash | console code page, not the data | output is UTF-8 bytes; use `--out FILE` and read it as UTF-8 |
| `SetNamedSecurityInfoW failed: 5` from `wsl -d <distro>` in a forked thread | sandbox of a Windows-side cwd cannot write into WSL | send the task to the original thread; no fork/new |
| Codex only received the first paragraph of a multi-line prompt | `codex` npm shim is a `.cmd`; cmd.exe truncates args at a newline and mangles `% & \| ^` | queue and direct sends now use JSON-RPC. use `--prompt-file`; check `promptTruncated` in the result |
| `status:"failed"` with `errorKind` `httpConnectionFailed` 502 and `commandsRun` 0 | upstream proxy/provider outage; nothing ran | `outcome:"failed_not_started"`, `retrySafe:true`: re-send later (see Handling outcomes) |
| `status:"failed"`, `errorKind:"cyberPolicy"` | content policy block, may come after much work | `outcome:"blocked_policy"`: rephrase or split, do not re-send unchanged |
| turn stays `interrupted` without `completedAt`, `wait` never returns | stopped in the desktop app or app closed | `outcome:"stalled"` only with evidence (no item running and 15 min silent, or desktop app gone); ask the user |
| `interrupt`/`steer` said `thread not found` on a running thread | the desktop app holds the thread; a second app-server cannot see it | connect with `--owner` or use the native desktop control |
| Need a queued message to run before others, or to drop one | queue order is per thread and desktop-owned | `queue --front`, `queue-front`, `queue-delete` (experimental queue RPCs; they never make a message run now) |
| `queue-list` text is 300 characters | it is a preview | `textChars` is the real length; `queue-list --full` for all text |
| `outcome:"queued_not_started"` | thread idle, so the desktop app did not start the queued message | open the thread in the desktop app, or `queue-delete` it (see SKILL.md) |
| background `send` left an empty `--out` file | process died before queueing (or caller session ended) | after queueing the file holds a `final:false` line; check `queue-list` |
| `/mnt/...` argument turned into `C:/Program Files/Git/mnt/...` | Git Bash path conversion | prefix `MSYS_NO_PATHCONV=1` |

## When a call hangs

The scripts time out (60 s per RPC, 1800 s per turn by default; `--timeout` on `new`/`send`/`review`) and `run_turn` sends `turn/interrupt` before raising. If a stray app-server process remains: `Get-Process codex` and stop only the one started by the script (not the desktop app's, whose parent is `ChatGPT.exe`).

## Version drift

Methods and parameters were verified on codex-cli 0.167.1 (desktop sessions report 0.171.0-alpha). If a call returns an unknown-method or invalid-params error, regenerate the schema (`codex app-server generate-json-schema --out DIR`) and compare with `references/protocol.md`.
