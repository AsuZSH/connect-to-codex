# app-server protocol (JSON-RPC over stdio, one JSON object per line)

Start: `codex app-server --listen stdio://` (other transports: `unix://PATH`, `ws://IP:PORT` with `--ws-auth capability-token|signed-bearer-token`). `scripts/codex_rpc.py` wraps all of this.

Handshake: send `initialize` with `{clientInfo:{name,version,title?}, capabilities?}`, then the notification `{"method":"initialized"}`. Set `capabilities.experimentalApi=true` only if an experimental method is needed. Schema for any version can be regenerated: `codex app-server generate-json-schema --out DIR [--experimental]`.

The schema in this install has 106 client methods, 86 server notifications and 10 server requests. Verify against the generated schema if the CLI version differs from 0.167.x.

## Client methods (grouped)

- Threads: `thread/start`, `thread/resume`, `thread/fork`, `thread/list`, `thread/loaded/list`, `thread/read`, `thread/turns/list`, `thread/items/list`, `thread/name/set`, `thread/metadata/update`, `thread/archive`, `thread/unarchive`, `thread/delete`, `thread/revert`, `thread/compact/start`, `thread/shellCommand`, `thread/inject_items`, `thread/unsubscribe`, `thread/section/move`, `thread/goal/{get,set,clear}`, `thread/attachment/{add,list,remove}`, `thread/attachmentOwner/list`, `thread/approveGuardianDeniedAction`
- Sections: `threadSection/{create,list,update,delete}`
- Turns: `turn/start`, `turn/steer`, `turn/interrupt`; review: `review/start`
- Config: `config/read`, `config/value/write`, `config/batchWrite`, `config/mcpServer/reload`, `configRequirements/read`, `permissionProfile/list`
- Models/features: `model/list`, `modelProvider/capabilities/read`, `experimentalFeature/{list,enablement/set}`
- MCP: `mcpServerStatus/list`, `mcpServer/tool/call`, `mcpServer/resource/read`, `mcpServer/oauth/login`
- Skills/plugins: `skills/{list,config/write,extraRoots/set}`, `plugin/{list,installed,read,install,uninstall,reconcile,skill/read,share/*}`, `marketplace/{add,remove,upgrade}`, `hooks/list`, `app/{list,installed,read}`
- Files/commands: `fs/{readFile,writeFile,readDirectory,createDirectory,getMetadata,copy,remove,watch,unwatch}`, `fuzzyFileSearch`, `command/exec` (+ `/write`, `/resize`, `/terminate`)
- Account: `account/{read,login/start,login/cancel,logout,rateLimits/read,usage/read,...}`
- Other: `externalAgentConfig/*`, `feedback/*`, `windowsSandbox/{readiness,setupStart}`

Prefer read-only methods. Treat `account/*`, `config/*write`, `fs/writeFile`, `fs/remove`, `command/exec`, `plugin/install|uninstall`, `thread/delete` as state-changing: ask the user first.

## Key params (from the generated schema)

`thread/start` (all optional): `cwd`, `model`, `modelProvider`, `sandbox` (`read-only|workspace-write|danger-full-access`), `approvalPolicy` (`untrusted|on-request|never` or `{granular:{...}}`), `approvalsReviewer` (`user|auto_review`), `baseInstructions`, `developerInstructions`, `config` (object of overrides), `ephemeral`, `serviceName`, `serviceTier`, `personality`, `threadSource`. Result: `{thread:{id,...}}`.

`thread/resume` requires `threadId`; same optional overrides as start plus `excludeTurns`. Call it before `turn/start` on a thread that is `notLoaded`.

`thread/fork` requires `threadId`; optional `lastTurnId`, `ephemeral`, `excludeTurns` and the start overrides.

`thread/list`: `limit`, `cursor`, `searchTerm`, `cwd`, `archived`, `sortKey` (`created_at|updated_at|recency_at|section_position`), `sortDirection`, `sourceKinds`, `originators`, `modelProviders`, `sectionId`, `useStateDbOnly`.

`thread/read`: `threadId`, `includeTurns`. `thread/turns/list`: `threadId`, `limit`, `cursor`, `sortDirection`, `itemsView` (`notLoaded|summary|full`).

`turn/start` requires `threadId` and `input` (array). Input items: `{type:"text",text}`, image items (`{type:"image", url}` or `fileId`), and others listed in the `UserInput` schema. Optional: `cwd`, `model`, `effort` (value from `model/list`), `summary` (`auto|concise|detailed|none`), `approvalPolicy`, `sandboxPolicy` (`{type:"readOnly"}`, `{type:"dangerFullAccess"}`, workspace-write variants), `outputSchema` (JSON Schema for the final message), `personality`, `serviceTier`, `disabledPluginIds`. Result: `{turn:{id,status:"inProgress"}}`.

`turn/steer`: `threadId`, `expectedTurnId`, `input`. `turn/interrupt`: `threadId`, `turnId`.

`review/start`: `threadId`, `target` (`{type:"uncommittedChanges"}`, `{type:"baseBranch",branch}`, `{type:"commit",sha,title?}`), optional `delivery:"inline"`.

`thread/shellCommand`: `threadId`, `command`, `timeoutMs?`. `thread/goal/set`: `threadId`, `objective?`, `status?`, `tokenBudget?`.

## Server notifications to watch

`thread/started`, `thread/status/changed`, `turn/started`, `item/started`, `item/completed`, `turn/completed` (carries the full turn with `items`), `turn/plan/updated`, `turn/diff/updated`, `thread/tokenUsage/updated`, `account/rateLimits/updated`, `thread/name/updated`, `error`, `warning`, `configWarning`. Streaming deltas (`item/agentMessage/delta`, `item/commandExecution/outputDelta`, `item/reasoning/*`) are emitted for some setups only; in a verified run on a custom provider no agent deltas arrived, so read the final answer from `turn/completed` -> `items[type=agentMessage].text` (`phase:"final_answer"`).

## Server requests (client must answer or the turn stalls)

- `item/commandExecution/requestApproval` -> `{decision}` with `accept | acceptForSession | decline | cancel` (also an `acceptWithExecpolicyAmendment` object form)
- `item/fileChange/requestApproval` -> `{decision}` with `accept | acceptForSession | decline | cancel`
- `item/permissions/requestApproval` -> permissions grant object (see `PermissionsRequestApprovalResponse.json`)
- `execCommandApproval`, `applyPatchApproval` (legacy) -> `{decision: approved|denied|...}`
- `item/tool/requestUserInput`, `item/tool/call`, `mcpServer/elicitation/request`, `account/chatgptAuthTokens/refresh`, `attestation/generate` -> need a client-specific answer; `codex_rpc.py` replies `{}` by default, so use `approvalPolicy: never` and avoid flows that need them.

`cancel` on a command or file approval also interrupts the turn; `decline` lets the agent continue.

## Thread object fields (list/read)

`id, name, preview, cwd, model, reasoningEffort, modelProvider, createdAt, updatedAt (unix seconds), status.type (notLoaded|idle|active...), path (rollout jsonl), originator, source, gitInfo{branch,sha,originUrl}, forkedFromId, parentThreadId, ephemeral, turns`.
