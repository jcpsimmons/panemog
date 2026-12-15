---
title: Race
nav: Race
order: 70
summary: Give the same prompt to several agents, each in its own Git worktree, run your tests against all of them, and merge the winner.
commands: race
---

A best-of-N arena. `mog race` cuts one worktree per contestant off the same commit, opens an agent pane in each, and sends all of them the same prompt. When they finish you judge by running a test command in every worktree, pick a winner, and merge it. Losers get their pane, worktree and branch cleaned up in the same step.

{{commands}}

## `mog race`

One command with five actions: start a race with a prompt, then `status`, `judge`, `pick` and `clean`. There is one active race record per session.

```sh
mog race "add exponential backoff to webhook retries"
mog race -a claude,codex,agy -t "pytest -q" "add exponential backoff to webhook retries"
mog race status
mog race judge
mog race pick 1 --clean-losers
mog race clean
```

### Start a race

`mog race <prompt>` needs to run inside a Git repository, or point at one with `-C`. For each contestant it:

1. Creates a branch `mog/race-<id>-<n>-<agent>` and a worktree at `<repo>.worktrees/race-<id>-<n>-<agent>`, from `--base` (default `HEAD`).
2. Opens a new pane in the current session running that agent in the worktree.
3. Waits for the pane to settle, types the prompt, and presses Enter, `--stagger-ms` apart (default 150).

Contestants come from `-a`: a comma list like `claude,codex,agy`, with repeats as `claude:2,codex`. With no `-a` it uses the first two distinct agents in your configured grid, or `claude,codex`. `-t` stores the test command that `judge` will run. `--dry-run` prints the planned branches, worktrees and panes without creating anything.

### Judge

`mog race judge` runs the test command in every contestant's worktree through a login shell, with a per-contestant timeout (`--timeout`, default 120 seconds). `--test` overrides the command stored at start.

Ranking, in order:

1. Passing before failing.
2. No timeout before timeout.
3. Fewer failures. The count is read from output like `3 failed`, `failures=3`, Cargo's `test result: FAILED`, or Go's `--- FAIL:` lines.
4. Faster run.
5. Lower slot number.

The top contestant is recommended only if it passed. Results are saved on the race record, so `mog race status` shows them afterward.

### Status

`mog race status` prints one row per contestant: agent, pane id, pane status, files changed with insertions and deletions against the base commit, the last judge result, and the branch. `--json` gives the same data.

### Pick

`mog race pick <winner>` merges the winner's branch into the repo with `git merge --no-ff`. The winner is a slot number, a pane id, a branch name, or an agent name when only one contestant used it. It merges into whatever branch the main checkout has open, and it refuses if that checkout has uncommitted changes. Only committed work merges, so it warns when the winner's worktree is still dirty.

`--clean-losers` also closes each losing pane and removes its worktree and branch, forcing past dirty files. `--dry-run` shows the merge and the cleanup without doing either.

### Clean

`mog race clean` closes every contestant pane, removes the worktrees, deletes the branches, and drops the race record. Branches with unmerged commits are kept unless you pass `-f`. Use it to abandon a race, or after a pick without `--clean-losers`.

`--race-id` targets a specific race for `status`, `judge`, `pick` and `clean`.

{{help race}}
