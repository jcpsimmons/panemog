---
title: Divergence
nav: Divergence
order: 80
summary: Experimental. Fork an agent's reasoning into A and B branches, explore the tree in a Teletext 3D hologram, prune, merge, and crown a winner.
commands: diverge
---

Divergence turns one agent conversation into a tree. At the end of each turn the agent proposes two distinct next directions, Path A and Path B. Panemog forks them into parallel panes (Path A continues in place, Path B gets a sibling pane) and tracks every branch in a run you can fly around in a 3D view.

{{commands}}

## `mog diverge`

`mog diverge <action>`. Without an action it runs `start`.

```sh
mog diverge start claude "pick a storage layer"   # new isolated session
mog diverge 3d --demo                             # try the tree, no agents needed
mog diverge status
mog diverge crown
```

### The tree

The tree has three views, switched with `1`, `2` and `3`: cards, an indented tree, and the 3D hologram. The 3D view draws branches as labelled nodes in space, colored by status: active, waiting to split (`»`), paused (`■`), split (`♦`), pruned (`x`) and crowned (`*`). Dead ends carry a red flag, and the winner carries a crown.

`mog diverge 3d --demo` opens a built-in sample run with 31 nodes (`--nodes` goes up to 128). It runs anywhere and never touches a session. Without `--demo`, `mog diverge 3d` and `mog diverge zoom` open the tree for the active run in the current Zellij session. `--level` picks the starting view for `zoom`, and `--renderer hd` draws with the native rasterizer on terminals that support inline images.

In the 3D view: arrow keys or `a` `d` `e` `c` orbit, `+` and `-` zoom, `o` toggles auto-orbit, `f` frames the selected node, `r` resets the camera, `i` toggles the inspector, `t` cycles tangents (visible, dimmed, hidden), `m` changes the color mode, `p` shows or hides pruned branches, `/` filters, `g` renders a PNG of the tree and opens it, and `u` audits the run. Mouse wheel zooms, dragging orbits, and clicking a node opens its pane.

### Select, prune, crown and merge

Tab or `n` selects the next branch, Shift+Tab or `N` the previous. With a branch selected:

- `x` prunes it and closes its pane. `X` prunes its whole subtree.
- `w` crowns it as the winner, closes the losing panes, and renders the traversal graph.
- `b` marks a merge anchor. Select a second branch and press `b` again to spawn a synthesis branch that combines both.
- `l` toggles the auto-fork lock on the branch.
- `Enter` jumps to the branch's pane.

### Steer and split

A branch that is waiting to split (`»`) holds the agent's proposed A and B prompts. `y` forks them. Press `s` first to rewrite them: type Path A and press Enter, then type Path B and press Enter. The new prompts replace the agent's, and `y` forks.

Splits are gated by default, so nothing forks until you press `y`. `--auto` on `start` forks as soon as an agent proposes a split, within `--max-depth` (default 3), `--max-live` live panes (default 6) and `--max-branches` (default 128).

> The demo run is a preview. It supports selecting, pruning, crowning, merging, steering and auditing, but `y` (split) and `l` (lock) do nothing, and `K` only shows a banner. Forking needs a live run with real agents, so there is no recording of it here.

### Hotkeys inside a run

`mog setup-zellij` binds the branch actions in Zellij. They act on the focused branch pane of the active run.

| Key | Command |
| --- | --- |
| Alt+Shift+Y | `mog diverge split` |
| Alt+Shift+K | `mog diverge prune` |
| Alt+Shift+W | `mog diverge crown` |
| Alt+Shift+L | `mog diverge pause` |
| Alt+Shift+V | `mog diverge zoom-out` |
| Ctrl+Shift+K | `mog diverge stop` |

### Other actions

- `start [agent] [prompt...]` opens a new isolated Zellij session with a live tab and a tree tab. `--mode code` or `--code` gives each branch its own Git worktree. `--dry-run` prints the layout and exits.
- `steer`, `split`, `prune`, `crown` and `pause` are the command forms of the keys above. They act on the focused pane's branch, or on `-n <node>`. `merge <node_a> <node_b>` takes the two branch ids explicitly.
- `status` and `list` show the current run and all saved runs. `--json` is available.
- `graph` renders the traversal tree as ANSI, SVG and PNG. `audit` classifies branches as main train or tangent and groups them by topic.
- `stop` is the killswitch: it ends the run, kills the session, and stops every branch agent. `clean` removes worktrees or archived runs.

{{help diverge}}
