---
title: Grid control
nav: Grid control
order: 50
summary: Rebalance a chopped grid, add, close, clone and swap agent panes, and give a branch its own worktree pane.
commands: balance add yoink find close clone swap wt
---

A grid stays Chad only while the geometry holds. Close a pane, drag a border, or add a seventh agent and the layout goes chopped. These commands spawn, retire and replace panes, and every one that changes the pane count rebalances the grid afterward unless you pass `--no-balance`.

{{commands}}

Pane IDs are Zellij terminal IDs: `3` and `terminal_3` mean the same pane. Without `-p` or a target, commands act on the focused pane. Titles and status come from the live pane state, so they match what the grid header shows.

## `mog balance`

Re-lays the active tab as an even grid. The default is `isqrt(n)` rows with the smaller rows first: 4 panes make 2 + 2, 5 make 2 + 3, 6 make 3 + 3, 7 make 3 + 4, 9 make 3 + 3 + 3. `--rows N` forces the row count, `--cols N` caps columns per row (pass at most one). `--dry-run` prints the generated KDL layout instead of applying it.

Panes collapsed into a stack come back out as their own cells. It keeps your existing terminal panes and their processes, leaves floating panes alone, and restores focus to the pane you were in. Bound to **Alt+Shift+B** by `mog setup-zellij`.

```sh
mog balance                 # even grid, default shape
mog balance --rows 1        # one row of panes
mog balance --cols 2        # at most two panes per row
mog balance --dry-run       # print the KDL layout
```

{{help balance}}

## `mog add`

Spawns a new agent pane in the active tab and rebalances. With no argument it launches the first agent in `grid.rows` from your config (`agy` when none is set). The pane opens in the current directory, or in `-C DIR`. Bound to **Alt+Shift+A**.

- `-d right|down` picks the split direction. Pass it: without a direction, Zellij 0.46 stacks the new pane onto the focused one, and the grid cannot balance a stack back out.
- `-f` opens a floating pane and skips the balance. `--no-balance` spawns a tiled pane and leaves the layout alone.
- `-w BRANCH` creates or reuses a Git worktree for that branch and launches the pane in it, with `--base REF` as the start point for a new branch. Same as `mog wt`, below.
- `--dry-run` prints the `zellij action new-pane` command.

Zellij will not split a pane while floating panes are visible, so hide floating panes before running `mog add`.

```sh
mog add                     # first configured agent
mog add claude -d right     # claude, split to the right, then balance
mog add codex -w fix/auth   # codex in a worktree for fix/auth
```

{{help add}}

## `mog yoink`

You ran one agent real quick in a plain tab, then five more, and now you're hunting through tabs like an unc. `mog yoink` moves every loose Claude Code, Codex and agy chat into the grid. Run it from any tab.

```sh
mog yoink                   # everything into the usual grid, created if it isn't running
mog yoink -N                # into a new session with these chats
mog yoink codex login       # only chats matching a word: agent, title, tty or folder
mog yoink --min-panes 0     # no fresh panes, just the chats
mog yoink --dry-run         # list what would move
```

A running process can't change terminals, so each chat quits in its old tab and resumes in its pane with its history, folder, model and permission flags. Idle chats move immediately. A chat that is mid-turn or waiting on a permission prompt keeps going in its old tab, and its pane takes over when the turn ends. In that pane, Enter interrupts the turn and moves it now, and Ctrl+C leaves the chat where it is. `--now` interrupts all of them.

The grid opens with at least 6 panes. When you have fewer chats than that, fresh agents fill the rest, using the first agent in `grid.rows`. `--min-panes N` changes the number.

- Dev servers and other background commands started by a chat can stop when it quits its old tab.
- Old tabs stay open at their shell prompt.
- Chats already in Zellij, chats with no messages yet, suspended jobs (`Ctrl+Z`) and headless runs are left alone.
- Codex doesn't record which chat a tab has open. Panemog matches by folder and start time, and leaves the tab alone when more than one chat could fit, such as after `/new`.

{{help yoink}}

## `mog find`

You know you had that chat. You don't know which agent it was in, or which machine. `mog find` searches the titles, prompts and folders of every Claude Code, Codex and agy chat, on this computer and on every machine in `[machines]`.

```sh
mog find cuda oom           # pick from the matches, Enter resumes the first
mog find                    # most recent chats everywhere
mog find login codex -o 1   # resume the best match without asking
mog find tesseract -s work  # resume it in a pane of session "work"
```

```
 1. claude gpu-box      4m  CUDA inference
 2. codex  this one    12d  Fix the data loader
      …dies with CUDA out of memory after the second epoch
```

Inside Zellij the chat resumes in a new pane. In a plain tab it resumes right there, over SSH if it lives on another machine. A chat that is already open in a pane gets focused instead.

The first search starts a small background process that rereads your other machines every 5 minutes, so searches don't wait on SSH and still show chats from a machine that's asleep. Launching a grid starts it too. `mog find --stop` stops it. To keep it off, set `background = false`:

```toml
[find]
background = true
interval_minutes = 5
```

The other machine needs `python3` and SSH key login, and nothing gets installed there. The index holds the text of your prompts. It stays in panemog's state folder on this computer, readable only by you.

{{help find}}

## `mog close`

Closes panes safely and rebalances what is left. Pick the target one way:

- A pane ID (`3`, `terminal_3`) or a title substring.
- `--current` closes the focused non-plugin pane.
- `--fresh` sweeps every pane still at the fresh status, meaning no session has started in it.
- No selector in a terminal opens a numbered chooser with each pane's status. This is **Alt+Shift+X**.

Panes that are working or waiting are protected: `mog close` refuses them without `--force`, and the chooser asks `Close anyway? [y/N]`. Closing several non-fresh panes in one call also needs `-y`. `--dry-run` previews the match and `--json` prints the result as JSON, which is the only form that works without a terminal selector.

```sh
mog close --fresh --dry-run     # preview the fresh sweep
mog close "stripe"              # by title substring
mog close 3 --force             # even if pane 3 is working
```

{{help close}}

## `mog clone`

Opens a second agent in the same working directory as an existing pane. The source is `-p PANE` or the focused pane. The new pane runs the same agent unless you name another, so `mog clone codex` puts codex next to a claude pane in the same repo. It starts a fresh session: it does not copy the conversation (forks do that, below).

`-f` opens it floating and skips the balance, `--no-balance` leaves the layout alone, and `--dry-run` prints the `zellij action new-pane` command. There is no direction flag: a tiled clone is placed by Zellij and then rebalanced, and in a launched grid that currently comes out as a stacked pane, so prefer `-f` or `mog add -d right` in the same directory.

{{help clone}}

## `mog swap`

Hot-swaps the agent in a pane without moving the pane. The new agent starts in the same slot and working directory, the old pane closes in place, and its saved state is dropped so the title and status start clean. Name the agent, or omit it in a terminal to get a numbered menu of the configured agents.

A pane that is working or waiting is protected, so swapping it needs `--force`. `--dry-run` skips that guard and prints the command.

```sh
mog swap codex                  # swap the focused pane to codex
mog swap -p 4 --force claude    # swap pane 4 even though it is busy
```

{{help swap}}

## `mog wt`

Worktree panes: one branch, one directory, one agent, no stepping on each other. `mog wt <branch> [agent]` creates a Git worktree for the branch, opens an agent pane inside it, and locks the pane title to the branch name so the task title cannot rename it. An existing branch is checked out as is. A new branch starts from `HEAD`, or from `--base REF`.

Worktrees live next to the repo: `~/code/payments` gets `~/code/payments-wt/<branch>`, with unsafe characters in the branch name replaced by `-`. If the worktree already exists it is reused. The repo is found from the current directory or `-C`, and from inside a worktree it resolves back to the main repo.

`mog wt list` prints each worktree with its branch, HEAD and role (`main` or `wt`); `--json` is available. `mog wt clean` removes worktrees that are clean (no uncommitted changes) and have no live pane in the session, never the main checkout. It previews with `--dry-run` and asks before removing unless you pass `-y`. `mog wt new <branch> [agent]` is the long form of `mog wt <branch> [agent]`. `-f` and `--no-balance` behave as in `mog add`, and `mog add -w` is the same operation.

```sh
mog wt fix/webhooks claude      # worktree + claude pane for fix/webhooks
mog wt list
mog wt clean --dry-run
```

{{help wt}}

## Pane forks

Cloning is manual. Forks are the automatic version. When an agent forks its own conversation, panemog opens a second pane so both halves stay visible, splitting the source pane side by side and leaving the rest of the grid alone. Focus returns to where you were afterward.

- **Claude `/fork`** copies the conversation into a background session and keeps the original in the current pane. The new pane attaches to the copy.
- **Claude `/branch`** moves the current pane onto the copy. The new pane resumes the original.
- **agy `/fork`** moves the current pane onto the copy, and the new pane resumes the original conversation.
  Send it bare: agy reads `/fork <text>` as a target project ID and the fork fails. panemog opens no pane then and flashes that reason in the pane title for a few seconds.

The new pane inherits the source directory, resumes the conversation by ID, and takes the source title with a `⑂` suffix (`fork` when the source has no title yet). That is the difference from `mog clone`, which starts a fresh session. Forks are on by default and tuned in `config.toml`:

```toml
[forks]
auto_pane = true           # false turns fork panes off
split_direction = "right"  # right, down, or auto (picks from the pane shape)
rebalance = false          # true runs mog balance after the split
```

Fork panes always pass an explicit split direction, so they never stack. They are not rebalanced unless `rebalance` is on; run `mog balance` when you want the grid back to even.
