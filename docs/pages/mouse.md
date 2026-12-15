---
title: Mouse and dictation
nav: Mouse and dictation
order: 90
summary: Hover focus, Wispr Flow auto-Enter, and right-click, middle-click and Shift+right-click shortcuts that act on the pane under the cursor.
commands: mouse clear-at zoom-at clone-at
---

Hover over a pane and it takes focus. Dictate with Wispr Flow and Enter is pressed for you. Right-click clears a pane, middle-click zooms it, Shift+right-click clones it. Two pieces make that work: a small daemon (`mog mouse`) for hover and dictation, and a set of WezTerm mouse bindings (`mog setup-wezterm`) that call `mog clear-at`, `mog zoom-at` and `mog clone-at` with the terminal cell you clicked.

Both pieces are macOS and WezTerm features. The daemon reads the cursor position and window bounds through macOS and needs accessibility access.

Hover focus and Wispr auto-Enter are **off by default**. Turn both on for the current session with `mog mouse on` (saved per session name), or for every session with `hover_focus = true` and `wispr_auto_enter = true` under `[mouse]` in `config.toml`. The click bindings from `mog setup-wezterm` work either way.

{{commands}}

## `mog mouse`

Controls the hover-focus and Wispr Flow auto-Enter daemon for a session. The daemon is one background process per session with a lock file, so starting it twice is harmless.

Actions: `status` (the default), `start`, `stop`, `on`, `off`, `hover-on`, `hover-off`, `wispr-on`, `wispr-off`. `on` and `off` toggle both features, the `hover-` and `wispr-` forms toggle one, and any action that enables a feature starts the daemon. The flags are saved per session and override `config.toml` until changed again. `start` refuses when both are off. `--json` prints the status as JSON.

**Hover focus.** When the cursor rests on an agent pane for `hover_dwell_ms` (120 ms), that pane takes focus. It only fires when the frontmost window is WezTerm showing this session, only on agent panes (not shells or plugin panes), not while a floating pane is visible, and not while eye tracking is driving focus. A pane that was hover-focused keeps its `READY` flash until you click it.

**Wispr Flow auto-Enter.** The daemon watches Wispr Flow's local `flow.sqlite` for new dictation rows from the app in `wispr_app_bundle` (WezTerm by default). After `wispr_enter_delay_ms` (200 ms) it waits up to 900 ms for the pasted text to show on the focused agent pane's screen, then sends Enter. A dictated prompt lands and submits without touching the keyboard. It only acts on an agent pane, and `mog mouse` status reports `db missing` when `flow.sqlite` is not at `wispr_db_path`.

```toml
[mouse]
hover_focus = true         # default false; true turns it on for every session
hover_dwell_ms = 120
wispr_auto_enter = true    # default false
wispr_enter_delay_ms = 200
wispr_app_bundle = "com.github.wez.wezterm"
wispr_db_path = "~/Library/Application Support/Wispr Flow/flow.sqlite"
drag_resize = false     # false: clicking a pane border focuses it instead of resizing
```

{{help mouse}}

## The click shortcuts

`mog setup-wezterm` writes a managed block into `~/.wezterm.lua` (re-run it to update, `--remove` to take it out). The block binds three mouse buttons inside Zellij:

| Click | Runs | Does |
|---|---|---|
| Right-click | `mog clear-at` | Sends `/clear` to the pane under the cursor |
| Middle-click | `mog zoom-at` | Focuses the pane and toggles fullscreen |
| Shift+right-click | `mog clone-at` | Clones the pane, same directory and agent |

Each binding converts the cursor position to a terminal cell and passes `--col` and `--row` along with the window size. You can call the same commands by hand with explicit cell coordinates. Cells are 0-based, measured from the top-left of the terminal viewport. The commands match the cell against the live Zellij pane geometry of the active tab: a visible floating pane wins over the tiled panes under it, and when a pane is zoomed only that pane can match.

`--from-cursor` resolves the cell from the live macOS cursor instead. It needs `--cols`, `--rows`, `--pane-px WxH` and `--win-px WxH`, and cannot be combined with `--col` or `--row`. `--title` supplies the window title so the session can be inferred (`panemog | ...`), `-s` names it outright, `--dry-run` resolves the pane without acting, and `--json` prints the result as JSON.

## `mog clear-at`

Sends `/clear` and Enter to the agent pane at a cell. It first sends Ctrl+U to wipe anything half typed on the prompt line (`--no-clear-line` skips that), and `--command TEXT` sends something other than `/clear`. A target that is not an agent pane is refused unless you pass `--any`.

```sh
mog clear-at --col 75 --row 3
mog clear-at --col 75 --row 3 --dry-run --json
```

{{help clear-at}}

## `mog zoom-at`

Focuses the pane at a cell, clears its `READY` flash, and toggles Zellij fullscreen. Run it again on the same cell to zoom back out.

```sh
mog zoom-at --col 75 --row 3
```

{{help zoom-at}}

## `mog clone-at`

Clones the agent pane at a cell into a new pane in the same directory, then rebalances the grid. `--agent NAME` launches a different agent, `-f` makes the clone float and skips the balance, and `--no-balance` leaves the layout alone. Like `mog clone`, a tiled clone has no direction flag, so in a launched grid use `-f`.

```sh
mog clone-at --col 75 --row 3 -f
mog clone-at --col 75 --row 3 --agent codex --dry-run
```

{{help clone-at}}
