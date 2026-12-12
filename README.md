# toolbox

Personal cross-machine tools and statuslines for CLI coding agents.

## Contents

- [`statuslines/agy/statusline.py`](statuslines/agy/statusline.py) — Antigravity CLI (`agy`) statusline showing session/weekly quota remaining, reset times, and context window usage.
- [`statuslines/claude/statusline-usage.sh`](statuslines/claude/statusline-usage.sh) — Claude Code statusline showing 5h/7d plan usage, reset time, and context window usage (and caching rate limits to `~/.claude/usage-rate-limits.json`).
- [`statuslines/codex/statusline.py`](statuslines/codex/statusline.py) — Codex CLI MCP statusline provider modeled after the Agy statusline, showing model/cwd plus session/weekly quota remaining, reset times, and context window usage.
- [`statuslines/grok/statusline.py`](statuslines/grok/statusline.py) — Grok CLI statusline modeled after the Agy statusline, showing cached plan quota remaining (via `grok usage --json`) and live context window usage.
- [`pi-watch/`](pi-watch/) — Pi extension package for session-scoped background checks, notifications, and passive Codex usage in the Pi footer.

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

### Claude Code

Requires `jq`. In `~/.claude/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "/ABSOLUTE/PATH/TO/toolbox/statuslines/claude/statusline-usage.sh"
}
```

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
