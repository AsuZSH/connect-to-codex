# codex CLI cheat sheet (verified against codex-cli 0.167.1)

Every subcommand accepts `-c key=value` (TOML-parsed override of `config.toml`), `--enable/--disable FEATURE`, `-h`.

## Non-interactive run: `codex exec [OPTIONS] [PROMPT]`

Prompt from argument, or `-` / piped stdin (piped stdin plus an argument appends a `<stdin>` block).

| Option | Meaning |
|---|---|
| `-m, --model M` | model |
| `-s, --sandbox read-only\|workspace-write\|danger-full-access` | sandbox for model-run shell commands |
| `--approve-for-me` | route approvals through automatic review (workspace-write) |
| `--dangerously-bypass-approvals-and-sandbox` | no prompts, no sandbox. Only with explicit user request |
| `-C, --cd DIR` | working root |
| `--add-dir DIR` | extra writable dirs |
| `--worktree` | run in a new managed git worktree |
| `--skip-git-repo-check` | allow non-git directory |
| `--ephemeral` | do not persist the session |
| `--ignore-user-config`, `--ignore-rules` | skip config.toml / execpolicy rules |
| `-p, --profile NAME` | layer `$CODEX_HOME/NAME.config.toml` |
| `-i, --image FILE...` | attach images |
| `--output-schema FILE` | JSON Schema for the final response |
| `--json` | JSONL events on stdout |
| `-o, --output-last-message FILE` | write final message to a file |
| `--color always\|never\|auto` | colour |
| `--oss`, `--local-provider lmstudio\|ollama` | local open-source provider |

Headless runs use approval `never`. Example (verified):

```bash
codex exec --skip-git-repo-check --ephemeral -s read-only -o out.txt 'Reply with exactly: pong'
```

Session management inside exec: `codex exec resume [SESSION_ID|--last] [PROMPT]` (`--all` removes cwd filtering), `codex exec fork SESSION_ID [PROMPT]`, `codex exec review ...`.

## Review: `codex review` / `codex exec review`

`--uncommitted` | `--base BRANCH` | `--commit SHA` [`--title T`] [custom instructions as PROMPT or `-`]. `exec review` also takes `--worktree` and the exec model/bypass flags. Needs a git repository.

## Interactive and session commands

- `codex [PROMPT]` TUI; flags: `-a on-request|never`, `-s MODE`, `--search` (live web search), `--no-alt-screen`, `--no-daemon`, `--remote ADDR`, `--remote-auth-token-env VAR`, `--strict-config`.
- `codex resume [ID|NAME|--last] [--all] [--include-non-interactive]`, `codex fork [ID|--last]` (TUI).
- `codex queue --thread ID_OR_NAME --message TEXT [--resume] [--remote ADDR]` is the native CLI command that queues a message to an existing session. It is not the same as `codex_ctl.py queue`. On Windows the npm `.cmd` shim cuts arguments at newlines and mangles `% & | ^`, so prefer `codex_ctl.py queue` or `send --mode queue` (with `--prompt-file` for multi-line text).
- `codex archive|unarchive|delete SESSION` (id or name; delete is permanent).
- `codex apply TASK_ID` apply the latest agent diff to the working tree via `git apply`.

## Desktop and server

- `codex app [PATH]` open the Desktop app at a workspace (offers installer if missing).
- `codex app-server [--listen URL]`, `codex app-server daemon {start|stop|restart|version|bootstrap|enable-remote-control|disable-remote-control|update}`, `codex app-server proxy` (stdio to the daemon's control socket), `generate-json-schema --out DIR`, `generate-ts`.
- `codex remote-control {start|stop|pair} [--json] [--no-daemon]` experimental remote control.
- `codex exec-server`, `codex exec-server forward`: experimental.

## Cloud (experimental)

`codex cloud` (TUI), `codex cloud exec --env ENV_ID [--attempts N] [--branch B] [QUERY]`, `cloud status ID`, `cloud list [--env ENV_ID] [--limit N]`, `cloud diff ID`, `cloud apply ID`. Needs ChatGPT sign-in; costs usage.

## Auth

`codex login status`, `codex login --with-api-key` (key from stdin), `--with-access-token` (token from stdin), `codex logout`. A custom `model_provider` in config.toml can work without ChatGPT login (e.g. `codex login status` may report `Not logged in` while `exec` still works through a custom provider).

## MCP, plugins, features

- `codex mcp list|get|add|remove|login|logout`; `codex mcp add NAME --url URL [--bearer-token-env-var VAR] [--oauth-client-id ID]` or `codex mcp add NAME [--env K=V] -- COMMAND...`.
- `codex plugin add|list|remove|marketplace`.
- `codex features list|enable|disable NAME` (enable/disable write config.toml: ask first).

## Diagnostics

`codex doctor [--json]`, `codex debug models|prompt-input|app-server`, `codex sandbox [COMMAND...]` (Windows restricted-token sandbox), `codex completion powershell|bash|zsh|fish`, `codex update`, `codex --version`.

## Config keys seen in config.toml

`model`, `model_provider`, `model_providers.<name>.{base_url,wire_api,requires_openai_auth,experimental_bearer_token}`, `sandbox_mode`, `approval_policy`, `model_catalog_json`, `notify`, `[windows] sandbox`, `[features]`, `[plugins."name@marketplace"] enabled`, `[projects.'path'] trust_level`, `[shell_environment_policy]`, `[desktop]` UI prefs. Override one-off with `-c key=value`; never print token values.
