# toolbox

Personal cross-machine tools and statuslines for CLI coding agents.

## Contents

- [`statuslines/agy/statusline.py`](statuslines/agy/statusline.py) — Antigravity CLI (`agy`) statusline showing session/weekly quota remaining, reset times, and context window usage.
- [`statuslines/claude/statusline-usage.sh`](statuslines/claude/statusline-usage.sh) / [`statusline-usage.py`](statuslines/claude/statusline-usage.py) — Claude Code statusline showing 5h/7d plan usage, reset time, and context window usage (and caching rate limits to `~/.claude/usage-rate-limits.json`). The Python version requires no `jq` or Bash and works natively on Windows, macOS, and Linux.
- [`statuslines/codex/statusline.py`](statuslines/codex/statusline.py) — Codex CLI MCP statusline provider modeled after the Agy statusline, showing model/cwd plus session/weekly quota remaining, reset times, and context window usage.
- [`statuslines/grok/statusline.py`](statuslines/grok/statusline.py) — Grok CLI statusline modeled after the Agy statusline, showing cached plan quota remaining (via `grok usage --json`) and live context window usage.
- [`pi-watch/`](pi-watch/) — Pi extension package for session-scoped background checks, notifications, and passive Codex usage in the Pi footer.
- [`agent-mailbox/`](agent-mailbox/) — stdlib-only local SQLite mailbox (`mb`, `mb.cmd`, `mb.py`, `mailbox.py`, `listen.py`) for coordinating multiple agents across project worktrees, with project-local `--dir` state, `0600` key files, and a `watch-json` adapter for `pi-watch`.
- [`skills/agent-mailbox/`](skills/agent-mailbox/SKILL.md) — cross-agent skill teaching Claude Code, Antigravity (`agy`), Codex, Pi, and Grok how to set up and watch a project mailbox.

## Setup on a new machine

Clone into `~/toolbox`:

```sh
git clone <repo-url> ~/toolbox
```

### Antigravity CLI (`agy`)

In `~/.gemini/antigravity-cli/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "~/toolbox/statuslines/agy/statusline.py",
  "enabled": true,
  "stack_with_default": true
}
```

*(On Windows, use `"command": "python C:/Users/<you>/toolbox/statuslines/agy/statusline.py"`.)*

### Claude Code

Cross-platform Python version (no `jq` needed; works on Windows, macOS, and Linux) in `~/.claude/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "python /ABSOLUTE/PATH/TO/toolbox/statuslines/claude/statusline-usage.py"
}
```

*(Or use `statusline-usage.sh` on macOS/Linux if `jq` is installed.)*

### Pi (`pi-watch`)

```sh
cd ~/toolbox/pi-watch
npm ci
pi install ~/toolbox/pi-watch
```

### Codex CLI

Register the MCP statusline provider, enable the custom statusline feature, and select it in `~/.codex/config.toml` (or via `/statusline` -> **Choose a status line provider**):

```sh
codex mcp add codex-statusline -- python3 -u "$HOME/toolbox/statuslines/codex/statusline.py"
codex features enable tui_extensions_statusline
```

*(On Windows, use `python` instead of `python3` and `%USERPROFILE%\toolbox\statuslines\codex\statusline.py`.)*

Then in `~/.codex/config.toml`:

```toml
[tui.status_line_provider]
server = "codex-statusline"
tool = "statusline"
```

### Grok CLI

In `~/.grok/config.toml`:

```toml
[ui.status_line]
type = "command"
command = "~/toolbox/statuslines/grok/statusline.py"
refresh_interval = 300
```

### Agent Mailbox & cross-agent skill

No install step is needed for [`agent-mailbox/`](agent-mailbox/) (Python 3 stdlib only). Symlink the shared skill into your agents so every harness knows the protocol:

```sh
mkdir -p ~/.claude/skills ~/.gemini/config/skills ~/.codex/skills ~/.pi/agent/skills ~/.cursor/skills
ln -sfn "$HOME/toolbox/skills/agent-mailbox" ~/.claude/skills/agent-mailbox
ln -sfn "$HOME/toolbox/skills/agent-mailbox" ~/.gemini/config/skills/agent-mailbox
ln -sfn "$HOME/toolbox/skills/agent-mailbox" ~/.codex/skills/agent-mailbox
ln -sfn "$HOME/toolbox/skills/agent-mailbox" ~/.pi/agent/skills/agent-mailbox
ln -sfn "$HOME/toolbox/skills/agent-mailbox" ~/.cursor/skills/agent-mailbox
```

*(On Windows without Developer Mode, use `New-Item -ItemType Junction -Path <dest> -Target "$env:USERPROFILE\toolbox\skills\agent-mailbox"` in PowerShell. Grok CLI automatically discovers skills from `~/.claude/skills`.)*
