# AI Tools

Collection of tools and utilities for AI coding agents and IDEs.

## Tools

| Tool | Agent/IDE | Description |
|------|-----------|-------------|
| [claude-statusline](claude-statusline/) | Claude Code | Custom two-line status line with session info, token usage, and quota monitoring. Multi-account aware via `CLAUDE_CONFIG_DIR` |
| [claude-usage](claude-statusline/README.md#multi-account-dashboard-claude-usage) | Claude Code | Terminal dashboard for every account: 5h/weekly quota, reset times and open sessions (forgotten ones highlighted). Lives in `claude-statusline/` and shares its quota cache |
| [claude-loop](claude-loop/) | Claude Code | Headless *Ralph loop* runner that survives subscription quota limits — sleeps until the window resets (fixed delay or target time) and resumes the same session. Multi-account aware |
| [prompts](prompts/) | Any | Reusable prompt templates and system instructions (personas, rules, response styles) |

## Installation

Each tool has its own installation instructions. Navigate to the tool's directory and follow the `README.md`.

Some tools include an `install.sh` script for automated setup:

```bash
cd claude-statusline
./install.sh
```

## Configuration

Settings shared by every tool in this repository live in one file, `~/.config/ai-tools/config` (or `$XDG_CONFIG_HOME/ai-tools/config`). Each line is `key = value`; lines starting with `#` and blank lines are ignored. Tool-specific files go in `~/.config/ai-tools/<tool>/` (e.g. `claude-loop/accounts`).

| Key | Values | Default | Used by |
|-----|--------|---------|---------|
| `lang` | `en`, `pt-BR` | system locale, then `en` | claude-statusline (status line and `claude-usage`) |

```bash
mkdir -p ~/.config/ai-tools && echo 'lang = pt-BR' > ~/.config/ai-tools/config
```

The language is resolved in this order: `AI_TOOLS_LANG` environment variable, `lang` in the config file, the system locale (`LANGUAGE`, `LC_ALL`, `LC_MESSAGES`, `LANG`), then `en`. Any value starting with `pt` selects `pt-BR`; anything else selects `en`. Values may be quoted (`lang = "pt-BR"`). `AI_TOOLS_CONFIG` points to another config file. Prefer the file over the variable for the status line: Claude Code does not always inherit your shell environment.

## Requirements

Vary per tool — check each tool's `README.md`. Common ones:

- Python 3.10+ (claude-statusline)
- Bash + GNU coreutils (claude-loop)
- Git

## License

MIT
