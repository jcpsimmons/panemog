---
title: Install and setup
nav: Install and setup
order: 10
summary: Install panemog, write the config, wire the hooks, set up Zellij and your terminal, then check the result with doctor.
commands: setup install uninstall init setup-zellij setup-terminal setup-wezterm completion onboard doctor harnesses context-inject help
---

Panemog is a Python 3.11+ standard library CLI with zero runtime dependencies. You need [Zellij](https://zellij.dev) (`0.40+`, `0.45+` for pane tinting) and at least one agent CLI (`claude`, `codex`, `agy`, or any custom command). Setup is four small writes: a config file, agent hooks, a Zellij config block, and optionally a terminal config block. Each has its own command, and each is idempotent, so rerunning is safe.

{{commands}}

## Install paths

Pick one. All of them give you `mog` (and the `panemog` alias).

Homebrew, macOS or Linux:

```sh
brew install jcpsimmons/tap/panemog
mog setup
```

Clone, linked in place so `git pull` updates it:

```sh
git clone https://github.com/jcpsimmons/panemog.git ~/github/panemog
cd ~/github/panemog
./install.sh
```

`install.sh` writes `~/.local/bin/mog` and a `panemog` alias, runs `mog init` and `mog install`, and writes the zsh completion script into a `site-functions` directory (Homebrew's if writable, else `~/.zsh/completions/_mog`). `./install.sh --uninstall` reverses all of it.

Nix:

```sh
nix run github:jcpsimmons/panemog
nix profile install github:jcpsimmons/panemog
```

uv or pipx:

```sh
uv tool install git+https://github.com/jcpsimmons/panemog.git
mog setup
```

## `mog setup`

Run `mog setup` in your project directory. It detects the installed agent CLIs, shows the recommended rows, writes a starter config with offline titles, installs hooks for Claude Code, Codex and agy when selected, then launches the grid. Run `mog` to return. Zellij keybindings and terminal settings stay untouched.

Already have a config? Setup keeps it, including your provider choices and any explicit rows. Use `mog setup --agents claude:4,codex:2 --cols 3` to try a specific grid in a new session. It becomes the saved grid only if setup creates the config. Missing agents stop setup before writes. Use `mog setup --dry-run` to preview the grid, config path, providers and hooks.

{{help setup}}

## Manual setup

```sh
mog init              # write ~/.config/panemog/config.toml
mog install           # hooks for claude, agy and codex
mog setup-zellij      # Alt+Shift keys and hover off in Zellij
mog doctor            # check all of it
mog                   # launch the 3x2 grid
```

Then `mog next` jumps to whichever pane needs you and `mog balance` fixes chopped geometry. If you want one command that does the survey, the writes and the check, run `mog onboard`.

## `mog init`

Writes the default `config.toml` to `~/.config/panemog/config.toml` (or `$PANEMOG_CONFIG`, or the path you pass with `--config`) and creates the directory if needed. If the file already exists it prints a notice and exits 0 without touching it. `--force` overwrites it with the defaults, so move your edits aside first.

It detects which agent CLIs are installed and writes `[grid] rows` to match, then prints what it found, for example `detected claude, codex; grid rows: claude claude claude / codex codex codex`. The sizing rules are on [Launch the grid](/docs/launch#cmd-launch). With no supported agent on PATH it writes the default `agy` over `claude` grid and tells you to install one or run `mog --agents claude:4`.

{{help init}}

## `mog install`

Merges panemog's lifecycle hooks into each agent's own config. Your existing hooks are kept: panemog only replaces entries it wrote earlier.

- **Claude Code:** `~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR`). Eight events: `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Notification`, `Stop`, `SessionEnd`. The file is saved as `settings.json.bak-panemog` first and written with mode `0600`.
- **Antigravity (`agy`):** `~/.gemini/config/hooks.json` (or `$GEMINI_CONFIG_DIR`).
- **Codex:** `~/.codex/hooks.json` (or `$CODEX_HOME`).
- **Agent skill:** `~/.agents/skills/panemog/SKILL.md`, a tiny managed file that tells an agent to run `mog help --agent`. Only installed when you do not pass `--only`.

`--only claude|agy|codex` limits it to one agent. The hooks run `mog hook <agent> <event>`, and they only act when `ZELLIJ_PANE_ID` is set, so a normal terminal is untouched.

{{help install}}

## `mog uninstall`

Removes panemog's hook entries from the same files, leaves every other hook where it was, and deletes the agent skill file if panemog wrote it (it checks for its `# Managed by panemog` marker, so a skill you wrote yourself is kept). It does not delete your config or the Zellij block. `--only` limits it to one agent.

{{help uninstall}}

## `mog setup-zellij`

Adds one managed block, fenced by `// >>> panemog >>>` and `// <<< panemog <<<`, to Zellij's `config.kdl`. The path is `--config-file`, then `$ZELLIJ_CONFIG_FILE`, then `$ZELLIJ_CONFIG_DIR/config.kdl`, then `~/.config/zellij/config.kdl`. Before the first write it saves `config.kdl.bak-panemog`.

The block sets `mouse_hover_effects false` (unless a setting already exists or you pass `--keep-hover`), enables the kitty graphics protocol, adds a `panemog_eye` theme, and binds the Alt+Shift keys, each opening a floating pane: `n` next, `f` focus, `i` inbox, `t` top, `b` balance, `a` add, `x` close, `m` blast, `d` diff, `r` redact, `s` sound, `g` pet game, plus `e`, `c`, `k`, `y`, `w`, `l`, `v` for eye and diverge, and Ctrl+Shift+K to stop a diverge run. `--no-keys` skips the bindings.

`--dry-run` prints the block without writing. `--uninstall` removes the block (also honors `--dry-run`).

{{help setup-zellij}}

## `mog setup-terminal`

Configures or checks the terminal emulator you run Zellij in. `--terminal` takes `auto` (default, detected from the environment), `wezterm`, `ghostty`, `kitty` or `iterm2`.

- **WezTerm:** hands off to `mog setup-wezterm`.
- **Ghostty:** a fenced block in its config with `macos-option-as-alt = true`, `mouse-hide-while-typing = false`, `copy-on-select = clipboard`.
- **Kitty:** a fenced block in `~/.config/kitty/kitty.conf` with `macos_option_as_alt yes`, `allow_remote_control yes`, `mouse_hide_wait 0`.
- **iTerm2:** no file edit. It prints the one setting to change: Profiles, Keys, General, Left Option Key set to `Esc+`.

`--dry-run` previews, `--check` reports whether the config needs setup without editing, `--path` (or `--config`) points at a specific file, and `--json` prints a structured result. The exit code is non-zero if the result is not ok.

{{help setup-terminal}}

## `mog setup-wezterm`

Adds a fenced block (`BEGIN PANEMOG RIGHT-CLICK CLEAR`) to `~/.wezterm.lua`, creating the file if it is missing. Inside Zellij panes it maps right-click to `mog clear-at` (sends `/clear` and Enter), middle-click to `mog zoom-at`, and Shift+right-click to `mog clone-at`. It also adds Cmd shortcuts for the pet, eye tracking and diverge actions, and passes Ctrl+Enter and Shift+Enter through to Zellij as CSI u sequences.

`--dry-run` previews the change, `--print` prints the Lua block and exits, `--remove` takes the block out again, and `--path` targets another file.

{{help setup-wezterm}}

## `mog completion`

Prints a zsh completion script to stdout. Only `zsh` is supported. `install.sh` already writes it into place; to do it by hand, redirect it into a directory on your `fpath`:

```sh
mog completion zsh > ~/.zsh/completions/_mog
```

`mog doctor` checks for an installed copy.

{{help completion}}

## `mog onboard`

The guided setup. In order, it:

1. Surveys the machine: OS, shell, terminal, which agent CLIs and tools are on `PATH`, which summarizer is ready, and a recommended grid for the agents it found.
2. Writes a starter `config.toml` if none exists (asks first, `-y` accepts).
3. Runs the installers: hooks for claude, agy and codex, the Zellij block, and the WezTerm block when WezTerm applies.
4. Runs `mog doctor`, with `--fix` behavior unless `--dry-run`.
5. If warnings or failures remain, offers self-heal. `--heal` launches an installed agent (`--agent` picks which: claude, agy, codex, grok, opencode, cursor) with a prompt built from the doctor report, headless with a 120 second timeout. Without `--heal`, an interactive run asks (default no) and `-y` just tells you the command.

`--dry-run` previews every step and writes nothing. `--json` prints one structured report. `-s` sets the session name and `--config` the config path.

{{help onboard}}

## `mog doctor`

Runs the health checks and prints one line per check, then a summary and a verdict. Checks: `zellij` version, bundled `ponysay`, `config` validity, `claude_hooks`, `agy_hooks` and `codex_hooks`, the `summarizer` chain, the agy `watcher`, the `mouse` daemon, `stale_panes` for the session, and `zsh_completion`.

The session comes from `-s`, then `$ZELLIJ_SESSION_NAME`, then `[grid] session`, then `panemog`. The verdict is `gigachad` with no warnings, `slightly chopped` with warnings, and `cooked` with any failure. The exit code is 1 only on failures.

`--fix` starts a missing agy watcher and prunes orphaned pane state files. `--json` prints the full report.

{{help doctor}}

## `mog harnesses`

Lists the agent CLIs panemog knows (`agy`, `claude`, `codex`, `opencode`, `cursor`, `grok`, plus any `[agents.<name>]` you add to the config). For each: whether the binary resolves, the detection mode, the command and args it runs, and the resolved path. Detection is `hooks` for agents with lifecycle hooks and `generic_watcher` (screen diffing) for the rest. `--json` prints the same data with a count.

{{help harnesses}}

## `mog context-inject`

Controls whether panemog gives agents a short pointer to `mog help --agent` (about 55 tokens, capped at 360 characters) when it launches them. The pointer goes in through the agent's own system prompt flag: `--append-system-prompt` for Claude, `--rules` for Grok, and the `PANEMOG_CONTEXT` environment variable for everything else. An existing system prompt flag in your command is never overridden. Panes also get `PANEMOG_SESSION`, `PANEMOG_PANE_ID` and `PANEMOG_AGENT`.

With no action it prints the status: effective state, the config value (`[grid] inject_agent_context`), any `PANEMOG_AGENT_CONTEXT` env override, and whether the skill file is installed. `on` and `off` edit the config. `--skill` installs the managed `~/.agents/skills/panemog/SKILL.md`, and `--uninstall-skill` removes it. `--force` lets `--skill` overwrite a skill file you wrote. `--json` prints the status as JSON. A single launch can skip injection with `--no-agent-context`.

{{help context-inject}}

## `mog help`

`mog help` prints the top-level help. `mog help <command>` shows that command's help, the same as `mog <command> --help`.

`mog help --agent` prints a compact cheat sheet grouped by task (inspect and triage, spawn, race and messaging, layout, and more), written for an agent to read instead of guessing flags. `--json` gives it as JSON, and `-s` and `--pane` add session and pane hints to the header. Agents in a grid get a pointer to this command from `mog context-inject`.

{{help help}}
