---
title: Launch the grid
nav: Launch the grid
order: 20
summary: One command builds a Zellij grid of agents, names every pane, and re-attaches later. Presets, templates, and checkpoints bring a layout back.
commands: launch preset template save restore splash
---

`mog` with no arguments is the whole launch flow: read the grid from `~/.config/panemog/config.toml`, generate a Zellij layout, and start (or re-attach to) the session. Everything else on this page changes what goes into that layout, or saves it so you can get it back.

{{commands}}

## `mog launch`

`mog launch` is the default command, so bare `mog` and `mog launch` are the same thing. The grid comes from `[grid] rows` when your config sets it, otherwise from the agents you have installed. Every pane is an agent started through `mog _pane`, which wires up the live title and the hooks.

How many of each agent you get depends on what is installed. `mog init` and the first launch look for `agy`, `claude`, `codex`, `grok`, `opencode` and `cursor-agent` on your PATH (an `[agents.<name>] command` you set counts too) and size the grid to match:

| Agents found | Grid |
| --- | --- |
| 1 | 2 over 2 of that agent |
| 2 | 3 of the first over 3 of the second |
| 3 | all three over all three |
| 4 | 2 over 2 |
| 5 | 2 over 3 |
| 6 or more | the first six, 3 over 3 |
| none | `mog` stops with a short message and exit code 1 (`--dry-run` still prints the layout) |

Order follows the list above. Once your config sets `[grid] rows`, or you pass `--agents`, `--preset` or `--template`, that grid is used as written, and a missing agent gets a one-line note on stderr naming it and how to fix it.

If a session with the configured name (default `panemog`) is already running, `mog` attaches to it instead of building a second one. Global flags go before the subcommand or after it: `mog --agents claude:3 launch` and `mog launch --agents claude:3` both work.

### Grid flags

| Flag | Effect |
|---|---|
| `--agents SPEC` | Replace `[grid] rows` with a spec like `agy:3,claude:3`. A bare name counts as one pane (`agy,claude`). |
| `--cols N` | Panes per row. With `--agents` it sets the row width. Alone, it re-flows the configured agents into rows of N. |
| `-C, --cwd DIR` | Working directory for every pane. Default is the directory you ran `mog` from. |
| `--slot-cwd DIR` | Working directory for one slot. Repeat it, one per pane, in slot order (left to right, top to bottom). |
| `--tint` / `--no-tint` | Force `[grid] pane_tint` on or off for this launch. |
| `--config PATH` | Use another config file for this grid. Its panes, hooks, and titles read the same file. Re-attaching to a running grid keeps the config it started with; add `--fresh` to rebuild it. |

Without `--cols`, `--agents` picks the row width itself: up to 3 panes make one row, 4 panes make 2 by 2, and 5 or more use 3 per row. `claude:1,codex:2` with `--cols 2` gives a row of 2 over a row of 1.

Panes are numbered by slot starting at 1, and `--slot-cwd` consumes values in that order. Give fewer values than panes and the remaining slots fall back to `--cwd` or your current directory.

### Preview the layout

`--dry-run` prints the generated KDL layout and exits. Nothing is launched and no session is touched, so it is the safe way to check what a flag combination does.

### Sessions

The session name defaults to `[grid] session` (`panemog`). Use `-s NAME` to pick another.

| Flag | Effect |
|---|---|
| `-s, --session NAME` | Launch or attach to this session name. |
| `-N, --new` | Start a new independent session next to the existing one: `panemog`, then `panemog-2`, `panemog-3`, and so on. |
| `--fresh` | Kill the existing session of that name and build a new grid in its place. |

Running `mog` from inside the session it would attach to is refused with a hint to use `--new` or `-s`. An exited session of the same name is cleaned up and replaced.

### Other flags

| Flag | Effect |
|---|---|
| `--preset NAME` | Launch a saved preset (see `mog preset`). |
| `--template NAME` | Launch a saved multi-repo template (see `mog template`). |
| `--no-splash` | Skip the intro splash (see `mog splash`). Setting `PANEMOG_NO_SPLASH=1` does the same. |
| `--stream`, `--redact` | Launch in livestream privacy mode: pane titles and live terminal PII are redacted. |
| `--no-agent-context` | Do not inject the small panemog pointer into the agents on launch. |

{{help launch}}

## `mog preset`

A preset is a named grid shape: the rows of agents, the working directory of each slot, and optionally the session name, `pane_tint`, and `frame_style`. Presets live in `[presets.<name>]` tables in `config.toml`, so they are plain TOML you can also write by hand. Names match `[A-Za-z0-9_-]+`.

`mog preset save NAME` reads the active tab of the running session, groups its tiled panes into rows by position, and writes the agent and cwd of each pane. Floating panes are left out. `mog preset save --dry-run NAME` prints the TOML without writing it.

```sh
mog preset save duo           # capture the live tab into config.toml
mog preset list               # NAME, SESSION, SHAPE (3+3), PANES, AGENTS
mog preset show duo           # print the [presets.duo] table (--json for JSON)
mog preset run duo            # launch it
mog --preset duo              # same as preset run, with launch flags
mog preset delete duo         # remove the table, other config text is kept
```

`preset run` accepts `--fresh`, `--dry-run`, and `-s`. For the rest of the launch flags (`--agents`, `--tint`, `--slot-cwd`), use `mog --preset NAME launch ...`. A preset's session name is used unless you pass `-s`.

{{help preset}}

{{help preset save}}

{{help preset run}}

## `mog template`

A template is a multi-repo blueprint: a preset plus the repo, branch, worktree flag, and last title of each pane. Use one when a day of work spans several checkouts and you want all of them back in one command. Templates are JSON files in `~/.config/panemog/templates/` (next to the config file, or `$PANEMOG_TEMPLATES_DIR`).

`mog template save NAME` captures the active tab the same way `preset save` does, then adds each pane's git hints. `template show` prints one pane per line with its agent, working directory, and branch (a worktree is marked `(wt)`).

```sh
mog template save payments-day
mog template list
mog template show payments-day
mog template load payments-day --new      # alias: template run
mog --template payments-day               # same, via launch
mog template delete payments-day
```

`template load` takes `--fresh`, `-N/--new`, `--no-splash`, `-s`, and `--dry-run` (it prints the KDL and the Zellij command it would run; with `--json` it returns both). The template's `pane_tint`, `frame_style`, and `compact_bar` override your config for that launch.

Presets and templates overlap on purpose. Pick a preset when the shape and cwds are all you need, and a template when you also want the branches and titles recorded.

{{help template}}

{{help template save}}

{{help template load}}

## `mog save`

`mog save` writes a checkpoint of the running session: the rows and agents, every pane's working directory, its title, and the Claude or Codex session id when the hooks have seen one. The summary line counts how many panes are resumable.

You rarely need to run it. While the watcher is running it checkpoints automatically every `[snapshots] auto_interval_seconds` (default 60, `0` disables). Checkpoints are stored per session under the panemog state directory, and only the newest 10 are kept.

```sh
mog save                 # checkpoint the current session
mog save --list          # list checkpoints, newest first
mog save --dry-run       # show what would be saved
mog save --json          # machine-readable output
```

The session defaults to the one you are inside (`$ZELLIJ_SESSION_NAME`), then `[grid] session`. Pass `-s NAME` for another.

{{help save}}

## `mog restore`

`mog restore` rebuilds a grid from a checkpoint after a crash, reboot, or accidental quit. The default is the latest snapshot, or pass a snapshot id from `--list`. Panes reopen in their saved working directories with the same agents in the same rows.

By default `restore` resumes the agent conversations it can: Claude panes start with `--resume <session id>` and Codex panes with `resume <session id>`. Other agents, and panes with no recorded id, open fresh. Use `--no-resume` to open every pane fresh.

```sh
mog restore --list            # checkpoints for the session
mog restore                   # latest snapshot, resuming sessions
mog restore 20261215T171032-385208-0000
mog restore --no-resume       # saved cwds, fresh agents
mog restore --fresh           # replace a running session of that name
mog restore --dry-run         # print the restore KDL only
```

If the session is still running, `restore` refuses and points at `--fresh` or `-s NAME`. An exited session is replaced without a flag.

{{help restore}}

## `mog splash`

The intro splash is a fullscreen animation: a random bundled pony says "welcome to panemog. i love you." and any key skips it. The renderer is pure Python and ships inside the package, so there is nothing to install. `mog splash` previews it on its own.

```sh
mog splash                    # animated, uses [grid] splash_duration
mog splash --duration 4       # seconds
mog splash --static           # print the final frame once and exit
mog splash --no-color         # plain text, no ANSI colors
```

During a launch, `[grid] splash` decides when it plays:

| Value | Plays |
|---|---|
| `"new_session"` | When the launch creates a session (the default). Attaching to a running grid skips it. |
| `"first_run"` | Once, then never again (a marker file in the state directory). |
| `"always"` | On every launch and attach. |
| `"off"` | Never. |

The splash only plays on a real terminal, and `--no-splash` or `PANEMOG_NO_SPLASH=1` beats the config.

{{help splash}}
