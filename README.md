# Tandem

Tandem is a Linux desktop automation system for live, supervised control of an i3/X11 session by an AI model. A planner model breaks work into sub-tasks, an executor model runs a fast look-act-verify loop through a guarded MCP gateway, and the user keeps visibility and control through an overlay, pause-on-input, approvals, logs, and a kill switch.

## How it was made

Tandem is my idea, and I use it on my own Linux desktop. I wanted an AI model to work in my real i3 session while I can watch it and stop it at any time. I decided what it should do, and AI coding agents wrote the code, tests and documentation.

## What it is

Tandem is built for real desktop work on Linux, not for a headless browser sandbox. It targets i3 on X11 and uses [computer-use-linux](https://github.com/agent-sh/computer-use-linux) (`cul`) as the low-level execution layer for screenshots, AT-SPI inspection, window discovery, and input.

The default design separates roles:

- **Planner:** Claude Opus or GPT Astra. Plans the task, sets done criteria, and handles sensitive decisions.
- **Executor:** GPT Terra through Codex CLI or OpenCode. Runs one sub-task in a single session and calls Tandem tools in a loop.
- **Fallback executor:** Claude Haiku or a local vision model.

Tandem adds the missing safety and observability layer around `cul`: window deny/allow rules, screenshot masking, approval tokens for sensitive actions, run logs with before/after screenshots, replay, and a live overlay.

## Architecture

```text
 user -- writes/speaks --> PLANNER (Claude Opus | GPT Astra, lead in OpenCode / Claude Code)
                               |  sub-task + done criteria + forbidden actions
                               v
                    tandem exec (runner, backend selected by ai-usage)
              +----------------+-------------------+--------------------+
   codex exec -m gpt-6.1-terra  OpenCode agent      claude -p haiku     local: Qwen3-VL /
   -c mcp_servers.tandem=...    "terra" (serve API) --mcp-config ...    AT-SPI + Qwen3.6
              +----------------+---------+---------+--------------------+
                                         | MCP stdio (one server for all backends)
                                         v
           +------------------- tandem gw (MCP gateway) -------------------+
           | guard: denylisted windows (password managers...) -> screenshot |
           |        masked, input into them denied                          |
           | sensitive actions (send, pay, delete, sudo, password, login,   |
           |        social networks) -> returns NEEDS_APPROVAL              |
           | state: run | pause | stop (file), pause on user input          |
           | log: runs/<id>/steps.jsonl + PNG before/after each action      |
           | i3: workspaces, move, layout (i3ipc) · annotations -> overlay  |
           +--------+-----------------------------+-------------------------+
                    | MCP client (subprocess)     |
                    v                             v
      computer-use-linux mcp               tandem live (daemon)
      (AT-SPI, screenshot, xdotool,        - XInput2 watches physical mouse/keyboard
       i3 windows, run_batch)                (XTEST devices ignored) -> pause
                    |                      - overlay: click-through ARGB window (picom),
                    v                        agent cursor, arrows, highlights, status
             X11 :0 + i3                   - i3bar block (state, step, backend)
    (or Xvfb+i3 via                        - i3 bindsym $mod+Escape -> stop (kill
     agent-workspace-linux)                  process group + gateway blocks input)
```

Flow:

1. The planner splits a task and calls the executor. In OpenCode this can be a `terra` subagent; in Claude Code it can go through a Codex runner with the Tandem MCP server configured.
2. Terra runs in one session and calls Tandem MCP tools in a loop: screenshot, act, verify, until the sub-task is done. On repeated failure, `NEEDS_APPROVAL`, or a sensitive window, it returns control to the planner.
3. The user gives consent in the planner chat. The gateway accepts the approved action only with a one-time token for that exact action.
4. Executor fallback order is configurable: Codex Terra, OpenCode Terra, Claude Haiku/Sonnet, then a local model. Selection can follow quota/availability.

See [docs/architecture.md](docs/architecture.md) for the detailed planner -> executor -> gateway -> `cul` flow.

## Safety model

Tandem is designed to keep the user in control.

- **Kill switch:** `$mod+Escape` runs `tandem stop`, which sets the global stop state and terminates the executor process group.
- **Pause/resume:** `$mod+Shift+Escape` resumes a paused run. A stop is final: `tandem resume` does not undo it, `tandem reset` clears it for the next task. Physical mouse/keyboard input can pause an active run; agent-generated XTEST input is ignored.
- **Window denylist:** windows matching configured password-manager or authentication patterns are hidden from model-visible window listings and masked in screenshots. Mutating input into a hidden window is denied.
- **Sensitive action approvals:** actions matching configured categories (`send`, `pay`, `delete`, `auth`, `system`) or password-like targets return `NEEDS_APPROVAL`. The action is released only by `tandem approve <id>` with a matching one-time approval token.
- **Hard blocks:** dangerous `cul` tools such as shell/JS execution are denied by configuration. Social-network title patterns are blocked for mutating actions.
- **Audit trail:** every tool call is logged to `runs/<run_id>/steps.jsonl` with decision, category, duration, result, and masked before/after screenshots.
- **No secrets in logs:** sensitive text/value fields for auth-category actions are redacted.

Tandem reduces risk but does not make desktop automation safe for unattended use. Run it only in a session you can observe and interrupt.

## Requirements

- Linux with X11 and i3
- Python 3.12+
- `uv`
- System GTK3/PyGObject (`gi`) available to the Python environment
- `picom` (or another compositor) for transparent overlay visuals
- `computer-use-linux` binary (installed by the install script)
- Optional executor backends: Codex CLI, OpenCode, Claude Code
- Optional local fallback: an OpenAI-compatible local vision endpoint

The Python package depends on `mcp`, `i3ipc`, `python-xlib`, and `Pillow`. The virtual environment is created with `--system-site-packages` so system `gi` packages are visible.

## Install

```bash
./scripts/install.sh
```

The install script downloads the pinned `computer-use-linux` release, verifies its SHA-256 checksum, creates a `uv` virtual environment with `--system-site-packages`, and installs the package.

It does not copy files into user configuration directories. After installation, add the i3 integration snippet and MCP configuration you need:

- i3 snippet: `integrations/i3/tandem.conf`
- OpenCode agent/config: `integrations/opencode/`
- Claude Code MCP config: `integrations/claude/mcp.json`

## Usage

Run an executor task:

```bash
tandem exec --task "Open the file manager and create a folder named Reports" --json
```

Useful options:

```bash
tandem exec --task "..." --done "A folder named Reports exists" --backend auto|codex|opencode|claude|local --effort low
```

Control a live run:

```bash
tandem stop
tandem pause
tandem resume
tandem reset
tandem status
```

Approve a pending sensitive action:

```bash
tandem approve
tandem approve <id>
```

Replay a recorded run:

```bash
tandem replay
tandem replay <run_id>
tandem replay <run_id> --out replay.html
```

Run benchmarks:

```bash
tandem bench
tandem bench --backend codex
tandem bench --task open-firefox
```

## Integrations

### OpenCode

Tandem provides an OpenCode agent definition for `terra` and an MCP snippet that registers the `tandem` gateway. The planner can delegate a bounded desktop sub-task to the `terra` subagent, which uses only Tandem MCP tools.

Files:

- `integrations/opencode/terra.md`
- `integrations/opencode/mcp.json`
- `integrations/skill/SKILL.md`

### Claude Code

Tandem can be exposed as an MCP server to Claude Code using the provided MCP config. A planner running in Claude Code can launch the executor with the Tandem MCP tools available and use the same approval flow.

File:

- `integrations/claude/mcp.json`

## Status

Alpha. The contracts and safety model are implemented as a working foundation, but end-to-end desktop reliability depends on the selected executor model, AT-SPI availability, X11/i3 environment, and application accessibility quality.

## Credits

- [agent-sh/computer-use-linux](https://github.com/agent-sh/computer-use-linux) (MIT) for the underlying Linux desktop MCP/CLI execution layer.
- Agent-S for the manager/worker/grounding inspiration.

Tandem is released under the MIT License. See [LICENSE](LICENSE).
