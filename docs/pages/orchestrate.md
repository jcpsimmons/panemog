---
title: Send, blast, relay, queue
nav: Orchestrate
order: 60
summary: Type into panes from the outside. Send one prompt, blast many, relay one agent's output to another, queue follow-ups, and review every pane's diff.
commands: send blast relay queue diff
---

Six agents in a grid is only useful if you can drive them without clicking into each one. These commands write straight into panes through Zellij, so the agent sees exactly what you would have typed. Every one has `--dry-run` where it sends, and every send prints the pane ids it reached.

{{commands}}

Pane targets work the same way across `send`, `relay` and `queue`: a pane id (`3` or `terminal_3`), or a substring of a pane title.

## `mog send`

Types text into matching panes and presses Enter. The target is a pane id, a title substring, a status (`working`, `idle`, `waiting`, `fresh`), or `all`. You can also select with `--status`, `--idle`, `--agent`, or `--all`.

Sending to `all` or `--all` needs `--yes`, unless you pass `--dry-run`. `--exclude-self` skips the pane you are typing from. `--no-enter` writes the text and leaves the cursor there.

```sh
mog send 1 "add a test for expired tokens"
mog send --agent claude --idle "run the linter"
mog send --status waiting "2"          # answer every blocked pane
mog send all --yes --exclude-self "commit what you have"
mog send --dry-run --agent claude "preview which panes match"
```

{{help send}}

## `mog blast`

Broadcasts one prompt to many panes. Bound to **Alt+Shift+M**, which opens `mog blast` in a floating pane.

With no filter flag in a terminal, it lists the eligible panes and asks which ones: numbers and ranges like `1,3-5`, `a` for all, `q` to cancel. Then it asks for the prompt. With a filter flag (`--all`, `--idle`, `--fresh`, `--agent`, or `--panes`) it skips the picker. If you omit `-p`, the prompt comes from the terminal, or from stdin when piped.

Panes are hit in pane order with a pause between each (`--stagger-ms`, default 100). Floating panes are skipped unless you name them in `--panes`. Each send is logged to `mog history` as a `blast` event.

```sh
mog blast                                   # pick panes, then type the prompt
mog blast --idle -p "pull master and rebase"
mog blast --agent codex --exclude 3 -p "summarize your diff"
echo "run the tests" | mog blast --all
```

{{help blast}}

## `mog relay`

Hands one agent's work to another. It reads the tail of the source pane's scrollback (60 lines by default), wraps it in a short handoff block with the source's agent, title and working directory, and types that into the destination.

- `-n` sets the number of scrollback lines.
- `--diff` adds `git diff HEAD` from the source pane's directory.
- `-p` puts an instruction above the handoff block.
- `--max-chars` caps the payload at 4000 characters. When a payload is too long it keeps the end of the scrollback and the start of the diff.
- `--from-focused` uses the pane you are in as the source, so `mog relay --from-focused 4` needs only the destination.
- Relaying a pane to itself is refused unless you pass `--force`.

`--dry-run` prints the payload without sending it.

```sh
mog relay 2 1                                  # pane 2's tail into pane 1
mog relay --diff -p "Review this change:" 2 1
mog relay --from-focused --dry-run idle
```

> `relay` types multi-line payloads with `zellij write-chars`. Whether each line lands as its own prompt depends on how the receiving agent handles pasted newlines.

{{help relay}}

## `mog queue`

A per-pane queue of follow-up prompts. `mog queue add 1 "open a draft PR"` stores the prompt. When pane 1 is `done`, `idle` or `fresh`, and has stayed that way for the settle time, the watcher types the next prompt into it and flips the pane to working. Prompts fire one at a time, in order, each after the previous one finishes.

Subcommands:

- `add <pane> <prompt...>` appends to the pane's queue.
- `list [pane]` shows queues, with `[active]` or `[paused]` per pane.
- `clear [pane]` drops queued prompts for one pane or the whole session.
- `pause <pane>` and `resume <pane>` hold and release auto-dispatch.
- `next <pane>` sends the head prompt now, regardless of pane status.

The settle time is `[queue] settle_seconds` in `config.toml` and defaults to 2.5. The watcher runs with the grid, so queues drain without a separate process. Every dispatch is recorded in `mog history` as `queue_dispatch`.

```sh
mog queue add 1 "run the full suite"
mog queue add 1 "open a draft PR"
mog queue list
mog queue pause 1
mog queue next 1
```

{{help queue}}

## `mog diff`

A floating overlay of every pane's repository: branch, changed files, status codes, and line counts. Bound to **Alt+Shift+D**. One card per pane, with `clean` for panes whose repo has no changes.

If two agents share a checkout, both cards list the other pane ID. They see the same Git diff, so you can't tell which agent wrote a given line from these cards. `--json` lists the other pane IDs in `shared_with`, even when `-p` hides those panes. To give one agent its own worktree, select it in `mog top` and press `w`.

List keys: `j`/`k` or `1` to `9` to move, `d` or Enter to open the patch, `a` to toggle dirty-only, `c` to send a ship prompt to that pane ("Review changes, run tests, commit cleanly, and push if appropriate."), `f` to focus the pane, `w` to remove a merged worktree, `r` to refresh, `q` to quit. In the patch view, `j`/`k` scroll, Space and `b` page, `g` and `G` jump, and Esc goes back. Patches cut off at 400 lines.

Outside a terminal, or with `--plain` or `--once`, it prints one snapshot instead. `--json` prints the same data as JSON. `-p` filters by pane id, title or branch.

```sh
mog diff                      # overlay (Alt+Shift+D)
mog diff --dirty-only --plain
mog diff -p fix/webhook --once
```

{{help diff}}
