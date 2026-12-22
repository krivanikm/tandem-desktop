# Tandem Architecture

This document describes the runtime flow of Tandem: planner -> executor -> gateway -> `computer-use-linux` (`cul`).

## Components

### Planner

The planner is a high-capability model (Claude Opus or GPT Astra) used by the human operator in OpenCode or Claude Code. It owns task decomposition and risk decisions.

The planner provides:

- a bounded sub-task
- done criteria
- forbidden actions or constraints
- context needed to evaluate the result

The planner does not directly click the desktop. It delegates execution to a fast executor.

### Executor

The executor is a fast model (default: GPT Terra via Codex CLI or OpenCode) configured to use the Tandem MCP server. It receives one sub-task and runs a local loop inside one session:

1. observe the desktop
2. choose the next action
3. call a Tandem tool
4. verify the result
5. continue until done, stuck, stopped, or approval is required

The executor returns a compact result:

```json
{"status":"done|stuck|needs_approval|stopped|error","summary":"...","approval":null}
```

`tandem exec` selects a backend (`codex`, `opencode`, `claude`, `local`, or `auto`) and passes the run ID through `TANDEM_RUN_ID`.

### Gateway

`tandem gw` is the Tandem MCP server. It is the control point between the model and the desktop.

Responsibilities:

- expose Tandem MCP tools to executors
- start and proxy `computer-use-linux mcp` as a subprocess MCP client
- enforce guard decisions before every tool call
- manage run/pause/stop state
- request and consume one-time approvals
- mask sensitive windows in screenshots
- hide/show the overlay around screenshots
- send pointer/status updates to the overlay
- record every step to the run log

The gateway exposes `cul` tools except denied tools from config, adds `intent` and `approval_id` to mutating tool schemas, and adds i3/annotation helpers (`i3_workspaces`, `i3_move_to_workspace`, `i3_layout`, `annotate`).

### computer-use-linux (`cul`)

`cul` is the low-level desktop automation dependency. Tandem does not replace it; it constrains and observes it.

`cul` provides:

- screenshots
- window and application discovery
- AT-SPI tree access
- pointer/keyboard actions
- batched actions

The gateway treats `cul` as an untrusted execution primitive: tool calls are checked before dispatch, and results are filtered/masked before returning to the model.

## Detailed flow

```text
Planner
  |
  |  task + done criteria + constraints
  v
tandem exec
  |
  |  starts backend session with TANDEM_RUN_ID
  v
Executor (Terra / Haiku / local)
  |
  |  MCP tool call (screenshot/click/type/...)
  v
tandem gw
  |
  |  1. load state
  |  2. build context (windows, elements, pending text)
  |  3. guard.check(tool, args, context)
  |  4. approval consume/request when needed
  |  5. overlay hide/pointer/show
  |  6. dispatch to cul or i3tools
  |  7. mask screenshot/result
  |  8. write run log step
  v
computer-use-linux mcp  <->  X11 / i3 / AT-SPI
```

### 1. Planner delegates

The planner chooses a backend or asks `tandem exec` to choose one. The executor prompt instructs the model to use only Tandem tools, prefer stable selectors and keyboard shortcuts when possible, include an `intent` for mutating actions, and stop on repeated failures or approval gates.

### 2. Gateway checks state

Before each call, the gateway loads state from `state.json`.

- `stop`: reject with `STOPPED: <reason>`
- `pause`: wait up to `live.pause_wait_s`; if still paused, reject with `PAUSED: <reason>`
- `run`/`idle`: continue

This gives every tool call a common kill-switch/pause checkpoint.

### 3. Gateway builds context

The gateway constructs a guard context:

- visible windows from `tandem.i3tools.visible_windows()`
- the latest AT-SPI element map from previous tree results
- pending text per window for Enter/submit detection

The context lets the guard reason about target window, hidden windows, password fields, and pending form submissions.

### 4. Guard decides

The guard evaluates tool calls in a fixed order:

1. deny unknown or explicitly denied tools
2. evaluate `run_batch` steps
3. resolve the target window
4. deny hidden-window mutating access
5. deny blocked social/title targets
6. mask hidden windows in read-only screenshots/window listings
7. require approval for sensitive categories or password-like input

Possible decisions:

- `allow`: call proceeds
- `deny`: gateway returns a structured MCP error
- `approve`: gateway requires a valid one-time `approval_id`

For approval-required actions, the gateway creates a pending approval record and returns:

```text
NEEDS_APPROVAL id=<id> category=<category>: <reason>
```

### 5. Approval flow

Approvals are stored under the Tandem state directory.

- `tandem approve` lists pending approvals.
- `tandem approve <id>` marks one request approved.
- The executor retries the same action with `approval_id=<id>`.
- The gateway consumes the approval only once and only when the action hash matches.

The action hash covers the tool and relevant arguments; transient fields such as `intent`, `approval_id`, and screenshot options are excluded.

### 6. Desktop action

For allowed actions, the gateway:

- hides the overlay before screenshots
- sends a pointer hint to the overlay for mutating actions
- calls `cul` or local i3 handlers
- restores the overlay
- masks screenshot pixels that intersect hidden windows
- optionally captures a post-action screenshot

For `type_text`, it records pending text for the target window. For an Enter key press, it clears pending text so submit detection can use the text that was typed before submission.

### 7. Logging and replay

Each call is appended to `runs/<run_id>/steps.jsonl`. The run log stores:

- tool name and arguments
- decision and category
- result summary
- duration
- before/after screenshot file names

Sensitive auth text values are redacted before writing logs. `tandem replay` renders a static HTML view over the run directory.

## Live control

The live subsystem makes execution observable and interruptible.

- `tandem live` monitors XInput2 raw events and pauses on physical user input during an active run.
- `tandem overlay` draws a click-through status/pointer layer over the desktop.
- `tandem bar` renders i3bar/i3status-friendly status.
- i3 keybindings provide a fast kill switch and resume action.

The stop path is intentionally simple: set state to stop, then terminate the executor process group.
