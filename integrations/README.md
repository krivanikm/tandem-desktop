# Integrations

Tandem exposes the desktop through one MCP server, `tandem gw`. A planner model (for example Opus or Astra) splits the job into small steps and hands each step to the executor agent `terra`, which can only call `tandem_*` tools.

Install first:

```sh
scripts/install.sh
```

The script downloads the pinned `computer-use-linux` release listed in `vendor.lock`, verifies its sha256, creates the virtual environment and installs `tandem`. Make sure `tandem` is on your `PATH`. Local settings go to `~/.config/tandem/config.toml`.

## OpenCode

1. Merge `opencode/mcp.json` into `~/.config/opencode/opencode.json` (the `mcp.servers.tandem` entry, OpenCode V2 format), or run `opencode mcp add tandem --global -- tandem gw`. Keep `codemode: false` so `terra` sees the `tandem_*` tools directly.
2. Copy `opencode/terra.md` to `~/.config/opencode/agents/terra.md`. The agent runs `openai/gpt-6.1-terra#low` and its permissions deny every tool except `tandem_*`.
3. Copy `skill/` to `~/.config/opencode/skills/tandem/` so the planner knows how to delegate to `terra` and how to handle approvals.

## Claude Code

1. Add the `tandem` server from `claude/mcp.json` to your MCP configuration, for example with `claude mcp add tandem -- tandem gw` or by merging the file into `.mcp.json`.
2. Copy `skill/` to `~/.claude/skills/tandem/`.

## Codex and other clients

Any MCP client can start `tandem gw` over stdio. For non-interactive runs use `tandem exec --json --task "..." --done "..."`, which picks a backend from `~/.config/tandem/config.toml`.

## Safety

Payments, sending messages, deleting data, `sudo`, package changes, logins and passwords always return `needs_approval`. The planner must ask the user and run `tandem approve <id>` only after explicit consent. Password manager windows are hidden from the agent, social media automation is refused, the agent pauses while you use the keyboard or mouse, and `$mod+Escape` stops it immediately (see `i3/`).
