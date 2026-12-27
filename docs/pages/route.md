---
title: Route
nav: Route
order: 65
summary: Type a task once. A small local model labels it, and your rules send it to the right agent on the right machine.
commands: route
---

Six agents on two machines means deciding where every task goes. `mog route` does that from rules you write once. It can also open agents on other machines over SSH, in the same grid, with the same WAIT and READY flashes.

{{commands}}

## `mog route`

Bound to **Alt+Shift+O** by `mog setup-zellij`. With no task it asks for one. A light runs over your agents while it decides, then stops on the pick, and that agent opens in the same pane with your task:

```
 ●─┬────  codex
   ├━━━━▶ claude  @gpu-box  opus  high
   └────  agy ✕
```

A `✕` marks an agent it had to skip, and a `?` after the pick means it wasn't sure and used your `fallback`. When it needs to ask, or with `--dry-run`, it lists the details:

```
-> claude@gpu-box
   why: gpu work
   labels: kind=gpu, size=large
   * 1. claude@gpu-box
     2. codex@gpu-box
     3. claude
```

Press Enter to send, type a number for another target, or `q` to cancel.

```sh
mog route "fix the CUDA out of memory error in train.py"
mog route --dry-run "center the login button"     # show the pick, send nothing
mog route --to codex@gpu-box "profile the loader" # skip the rules
mog route --check                                 # test the rules, model and machines
```

### How it decides

1. **Rules that need no model go first.** A rule with only `match` or `repo` wins without a model call when it comes before any label rule that could apply.
2. **The model fills in labels.** You define the labels and their values. The model can't answer with anything else, and it never sees or picks a machine.
3. **The first matching rule wins.** Its `to` list is tried in order, then `fallback`.
4. **Live checks drop bad targets.** A machine is skipped when it's offline, its `check` command fails, the agent isn't installed or it has no copy of the repo you're in.

If a target has its own `check`, that runs too, on the target's machine. A rule with `find = true` goes to an earlier chat instead: it hands your words to `mog find`.

The model labels every task twice, the second time with the choices in reverse order. If the two answers lead to different rules, the pick isn't clear. It also isn't clear when no rule matched, when only the fallback was available, or when the other machine wouldn't have your uncommitted or unpushed work.

By default `mog route` always asks. With `auto_send = true` it sends clear picks and asks about the rest. With `auto_send = "always"` it never asks, and a task the model isn't sure about goes to `fallback`. `--yes` sends either way. A script with no terminal gets exit code 3 and nothing is sent unless you pass `--yes`.

### When a plan runs out

`mog route` reads how much of your Claude, Codex and agy plan is used, without spending a model call. A target whose plan is at `plan_limit_percent` or more is skipped, so the next one in your list gets the task. When every target in the list is out, it offers the installed agent with the most left and asks first. `mog route --check` shows the numbers. A target you name with `--to` is always used.

Machines count against the same plans as this computer. If one signs in to its own accounts, set `separate_plans = true` on it and its plans aren't checked.

### Where the task lands

Typed in a terminal, `mog route` turns that pane into the agent. The rest of this section covers the cases that use another pane: the hotkey, `--new-pane`, `-s` and scripts.

An agent that is already open, just started or cleared, in the right folder and on the model and effort the rule asks for gets the task typed in. Otherwise a new pane opens with the task as its first prompt. Set `reuse = "idle"` to also use finished panes, which keep their old conversation, or `"never"` to always open a new one.

### Set it up

```sh
ollama pull qwen3.5:2b
mog route --example > ~/.config/panemog/router.toml
mog route --check
```

`router.toml` sits beside `config.toml` and may hold only `[router]` and `[machines]`. Keeping them there means you can share your main config without your machine names. The same tables work in `config.toml` too, and `router.toml` wins.

Any OpenAI-compatible server works. In a test of 30 one-line tasks sorted into five kinds, `qwen3.5:2b` got 28 right at about a third of a second per task on an Apple silicon Mac. Small models judge size less well (19 of 29), so lean on the kind of work in your rules. With around ten kinds, step up to `qwen3.5:4b`.

If `base_url` points at a hosted service, your task text goes to that service.

{{help route}}

## `[router]`

| Key | Default | Meaning |
|---|---|---|
| `base_url` | `"http://127.0.0.1:11434/v1"` | OpenAI-compatible server. The default is Ollama. |
| `model` | `""` | Model name. |
| `api_key_env` | `""` | Environment variable holding an API key, if the server needs one. |
| `timeout_seconds` | `20` | Limit for each model call. |
| `disable_thinking` | `true` | Ask reasoning models to answer right away. Turn it off if your server rejects the extra fields. |
| `start_command` | `[]` | Command to run when nothing answers at `base_url`, such as `["ollama", "serve"]`. It keeps running afterward. |
| `start_timeout_seconds` | `20` | How long to wait for it. |
| `fallback` | `[]` | Targets to use when no rule works out. |
| `plan_limit_percent` | `95` | Skip an agent once this much of its plan is used. `0` turns the check off. |
| `auto_send` | `false` | `true` sends clear picks without asking. `"always"` never asks. |
| `reuse` | `"fresh"` | Which open panes can take a task: `"fresh"`, `"idle"` or `"never"`. |

`[router.labels]` holds one entry per label: a list of values, or a table of values with a short description each.

Each `[[router.rules]]` takes:

| Key | Meaning |
|---|---|
| `name` | Shown as the reason. |
| `to` | Targets in order: `"claude"`, `"claude@gpu-box"` or a table, described below. |
| `find` | `true` searches your earlier chats instead of starting one. Use it in place of `to`. |
| `when` | Labels that have to match, such as `{ kind = "gpu", size = ["small", "large"] }`. |
| `match` | Regular expression searched for in the task, ignoring case. |
| `repo` | Repo folder name or pattern, such as `"infra-*"`. |
| `needs_repo` | Default `true`. Set `false` to allow a machine without a copy of the repo; the agent starts in the home folder. |

A target can be a table when it needs more than a name:

```toml
to = [
    { agent = "codex", model = "gpt-6.3-astra", effort = "high" },
    { agent = "claude", model = "opus", check = "test ! -e ~/.busy" },
]
```

| Key | Meaning |
|---|---|
| `agent` | `"claude"` or `"claude@gpu-box"`. |
| `model` | Model name, passed to the agent as you write it. |
| `effort` | Effort level, passed the same way. |
| `check` | Shell command run on that target's machine. Any exit code but 0 skips this target only. |

`model` and `effort` work for Claude Code, Codex, agy and Hermes. For other agents, set them in the agent's `command`.

## `[machines.<name>]`

| Key | Default | Meaning |
|---|---|---|
| `ssh` | the name | Anything `ssh` accepts as a host. Key login has to work without a password prompt. |
| `agents` | all | List of agents installed there, or a table with the exact command for each. |
| `repos` | none | Folder that holds your repos. `~/code` maps a repo named `api` to `~/code/api`. |
| `dirs` | none | Exact folders for repos that live somewhere else. |
| `check` | none | Shell command run on that machine. Any exit code but 0 means busy. |
| `separate_plans` | `false` | This machine signs in to its own agent accounts, so don't apply this computer's plan limits. |

`[machines.local]` is this computer and takes only `check`.

## Agents on other machines

A target works anywhere an agent name does: `mog add claude@gpu-box`, `mog --agents claude:3,claude@gpu-box:3`, or in `grid.rows`. Local extra arguments for an agent are not carried over. Give the machine its own command if you want flags there.

Nothing is installed on the other machine. For Claude Code, panemog passes its hooks on the command line and gets events back through the same SSH connection. That needs `python3` there. Codex, agy and other agents, and any machine where that channel is blocked, use the screen watcher, which is slower to notice changes.

Limits: `mog diff` skips remote panes, progress bars don't appear in their titles, `/fork` doesn't open a pane, and `mog restore` opens a new session instead of resuming. If SSH drops, the agent stops with it.
