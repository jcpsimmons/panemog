---
title: Triage and peek
nav: Triage and peek
order: 40
summary: Answer prompts, skim scrollback, and check context fill across every pane without leaving the one you are in.
commands: inbox top digest peek context history
---

Six agents means six places something can be stuck. These commands read the panes for you: a ranked inbox you can answer from, a live deck, a one-screen digest, a scrollback peek, a context meter, and an activity log. None of them steals focus unless you ask.

{{commands}}

## `mog inbox`

An interactive queue of the panes that need you: `WAIT` first, then `READY`, then idle. Each row shows the pane's title, how long it has waited, its folder, and a short preview of its screen with box borders stripped. It refreshes every `--interval` seconds (default 1.5).

| Key | Action |
| --- | --- |
| `j` / `k` or arrows | move the selection |
| `Enter` or `1` to `9` | focus that pane and close the inbox |
| `z` | focus the pane and toggle fullscreen |
| `y` / `n` | type `y` or `n` and Enter into the selected pane |
| `c` | send `/clear` to the selected pane |
| `r` | refresh now |
| `q` or `Esc` | close |

When rows move, the selection follows the pane by ID. If that pane leaves the inbox, use `j`, `k` or the arrow keys to pick another pane. Until then, `y`, `n` and `c` send nothing.

Replies land in the pane without moving your focus, so you can clear a whole stack of permission prompts in a few keystrokes. `--waiting-only` hides plain idle panes. `--once` prints one snapshot and exits, and `--json` prints the items with counts for scripts.

Bound to **Alt+Shift+I** by `mog setup-zellij`.

{{help inbox}}

## `mog top`

A live command deck over all panes: status glyph, agent, age, title, folder, branch, and the last prompt. It is the same view as `mog status --watch`. Pick a row with `j` and `k` or `1` to `9`, then act on it with one key.

| Key | Action |
| --- | --- |
| `Enter` | focus the pane and close the deck |
| `z` | focus and zoom |
| `w` | start a fresh agent in a separate worktree after confirmation |
| `p` | peek at the last lines of the pane in the footer |
| `c` | send `/clear` |
| `x` | close the pane, refused while it is working or waiting |
| `b` | balance the grid |
| `r` | refresh titles and colors |
| `i` | open the inbox |
| `s` / `v` | toggle Atari sound or privacy redaction |
| `q` or `Esc` | close |

A `!` beside the row number means another agent has the same Git checkout open. Select the row to see who shares it. Two agents can work in different subfolders and still edit the same files.

To give one agent its own checkout, wait until it finishes, press `w`, then `y`. Panemog creates a branch at that checkout's `HEAD` and starts a fresh session with the same agent in the same slot. Your conversation and uncommitted edits stay in the original pane. Close the new pane to get back to it. The worktree stays on disk. Run `mog wt list` to find it.

Panemog skips panes with queued prompts and disables this shortcut in stream mode.

`--keep-open` stays in the deck after you focus a pane, `--interval` sets the refresh rate (default 1.0), and `--once` prints one snapshot.

Bound to **Alt+Shift+T** by `mog setup-zellij`.

{{help top}}

## `mog digest`

Prints the last few lines of every pane that is waiting, ready, or idle, most urgent first, so one screen tells you what each agent last said. `-n` sets lines per pane (default 4). `--all` adds working, fresh, and untracked panes. `--summarize` adds a one-line summary beside each tail, and `--json` outputs everything.

{{help digest}}

## `mog peek`

Shows the trimmed tail of one pane without switching focus. The target is a pane id such as `3` or `terminal_3`, or a substring of its title. With no target in a terminal it opens a picker. `-n` sets the line count (default 15), `--full` reads the whole scrollback instead of the viewport, `--ansi` keeps colors, and `--json` outputs the text. `--wait` holds a floating popup open until you press `q` or Enter.

{{help peek}}

## `mog context`

Shows how full each pane's context window is, read from the agent's own transcript, along with token counts and idle heat. Windows are matched by model, with 200k as the default. The context badge warns at 80 percent. Heat ages an idle pane by time since its last status change: `warm` after 5 minutes, `stale` after 15, `cold` after 30, so you can spot the agents you forgot. Filter with `-p <pane>` or `--agent <name>`, and use `--json` for scripts.


{{help context}}

## `mog history`

An activity log of pane events: titles set, turns finished, waits resolved, `/clear` resets, and pinned titles. Each row carries the time, pane, agent, event, duration, title, and repo. `--today` or `--since 2h` (also `30m`, `1d`, `yesterday`) bounds the window, `-p` and `--agent` filter, `--limit` caps the rows (default 40), and `--summary` appends a sprint summary: turns, waits resolved, active and waiting time per agent, repos touched, and titles. `--json` outputs the report.

{{help history}}
