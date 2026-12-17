---
title: Titles and attention
nav: Titles and attention
order: 30
summary: Every pane names its own task, flashes WAIT or READY when it needs you, and one key jumps you there.
commands: next status focus zoom rename unpin refresh
---

Six panes all titled `claude` is how agents rot on a `y/n` prompt for twelve minutes. Panemog's hooks rename every pane with a live 1 to 3 word task title, and an unfocused pane that needs you goes light mode: warm cream with `WAIT` when it is blocked on a permission prompt, cool white with `READY` when it finished.

{{commands}}

## How titles are made

Titles come from hooks, not from scraping the screen. `mog install` registers panemog hooks with Claude Code, Codex CLI, and Antigravity (`agy`). Each hook calls `mog hook <agent> <event>` and updates a small state file per pane under the panemog state dir.

1. **Prompt submitted.** `UserPromptSubmit` (Claude Code, Codex) or `PreInvocation` (`agy`) records the prompt and marks the pane `working`.
2. **Detached worker.** The hook spawns `mog _worker`, a background process, so naming never adds latency to your turn. The worker picks a 1 to 3 word lowercase title (`max_words = 3`, `max_chars = 24`) and writes it to the pane header.
3. **Turn ends.** `Stop` marks the pane `idle` and starts a READY flash. A permission prompt or question (`Notification`) marks it `waiting` and starts a WAIT flash.

The worker only runs when the prompt is worth naming. Prompts shorter than 4 characters never trigger it, pure session commands such as `/clear`, `/compact`, and `/config` are ignored, and once an LLM has titled a pane, a new prompt must be at least 15 characters. After `/clear` the pane resets to `○ new session`.

### Summarizer providers

The `[summarizer]` section of `~/.config/panemog/config.toml` lists `providers`, tried in order until one returns a title. A provider without credentials is skipped, and so is one that errors.

| Provider | Needs |
| --- | --- |
| `openrouter` | `OPENROUTER_API_KEY` |
| `ai_gateway` | `AI_GATEWAY_API_KEY` |
| `openai` | `OPENAI_API_KEY` |
| `anthropic` | `ANTHROPIC_API_KEY` |
| `claude_cli` | the `claude` binary, run as `claude -p --model haiku` |
| `custom` | `custom_base_url` and `custom_model`, plus `custom_api_key_env` if the endpoint needs a key. Add `custom` to `providers` yourself. |
| `heuristic` | nothing |

Titles default to offline keywords (`providers = ["heuristic"]`). Existing provider lists stay in effect. To opt in to model titles, edit the existing `[summarizer]` section, for example `providers = ["openai", "heuristic"]`. Each model you try may receive prompt text, even if it fails to return a title.

The title names the pane's overall task, so a side question or tangent never hides the main job. When a pane already has an LLM title, the model sees the current label, the request that started the task, and recent prompts, and answers `KEEP` or `NEW: <words>`. Tangents, follow-ups, approvals, tweaks, and bug fixes keep the label. It changes only when a prompt starts a separate project, which then becomes the new task. Headless `claude -p` helpers run inside a pane are ignored, so they never rename it.

### Progress in the title

On long tasks agents can post a progress line such as `████████████░░░░░░░░ 60%  ETA ~2m  ·  3m elapsed`. While a Claude Code or Codex pane is working, panemog reads the newest one from the agent's transcript on each tool call and adds a compact copy to the title: `● skills sync ▰▰▰▱▱ 60% ~2m`. The bar clears when the turn ends or you send a new prompt, and hides if no fresh line arrives for 15 minutes. Turn it off with `progress_in_title = false` in `[grid]`.

### Heuristic fallback

The `heuristic` provider needs no network. It lowercases the prompt, drops stopwords such as `please`, `help`, and `the`, and keeps the first three meaningful words. If nothing is left it uses the folder name. It only names a pane that has no title yet, so it never replaces an existing one. Every title records its `title_source` (`llm`, `heuristic`, `db`, `manual`, or `default`). `agy` panes take their title from its own conversation summary database when one exists.

### Title locking

`mog rename "auth refactor"` pins a title. The pane gets `title_locked`, the hooks skip the worker, and an in-flight worker re-checks the lock before it writes, so nothing overwrites a pinned name. `mog unpin` clears the lock and the next prompt is summarized again.

## WAIT and READY flashes

The same hooks drive the flash. A `Notification` or `Stop` event stamps the pane state with a flash token and spawns `mog _flash`, a detached flasher that owns that pane until the token changes.

- **WAIT** is for `waiting` panes, blocked on a permission prompt or a question. The title alternates between `🔴 WAIT !` plus the task and the normal title. An unfocused pane also flips to warm cream (`#F5F1E6`) with dark ink.
- **READY** is for a turn that just finished. The title alternates with `🟡 READY ·` and the unfocused pane goes cool white (`#EBF2F7`). Focus the pane and it stops at once. Hovering with the mouse does not count as acknowledging it.

The frame flips every `flash_interval` seconds (default 0.7). A WAIT flash keeps going until you answer, which is the next hook event, and the colors snap back when you focus the pane. Any new hook event on the pane, or the pane closing, ends the flasher. Set `flash_max_seconds` to make flashes time out. With `badge_style = "ascii"` the labels become `[!!] WAIT` and `[**] READY`.

Tune it under `[status]`:

| Key | Default | Effect |
| --- | --- | --- |
| `flash_on_waiting` | `true` | flash blocked panes |
| `flash_on_done` | `true` | flash finished panes |
| `flash_interval` | `0.7` | seconds between frames |
| `flash_max_seconds` | `0` | stop after N seconds, 0 means until acknowledged |
| `attention_style` | `"light"` | `light`, `pulse`, `amber`, `title` (title only), or `none` |
| `attention_on_done` | `true` | tint unfocused READY panes |
| `attention_on_focused` | `false` | tint a focused WAIT pane too |
| `attention_clear_on_focus` | `true` | restore colors when you focus |
| `notify_on_waiting_seconds` | `0` | macOS notification after N seconds waiting |

## `mog next`

Jumps focus to the tracked pane that most needs you. Ranking: panes blocked on a prompt (`WAIT`) first, then freshly finished panes still flashing `READY`, then idle panes. Working and fresh panes only join the rotation with `--all`. Ties go to whoever has waited longest. The pane you are already in is skipped, and landing on a pane clears its flash.

Bound to **Alt+Shift+N** by `mog setup-zellij`, so you never type it.

```sh
mog next              # jump to the most urgent pane
mog next --list       # print the ranking instead of jumping
mog next --status waiting
```

{{help next}}

## `mog status`

Prints one row per pane: pane id, agent, status (`working`, `waiting`, `idle`, `fresh`), age in that status, title, git branch, and working directory. `--json` gives the same data for scripts. `-w` or `--watch` turns it into the live dashboard that `mog top` opens, and `--once` renders a single snapshot. Floating panes show up only when an agent runs in them, so a floating shell or popup is not counted.

{{help status}}

## `mog focus`

Fuzzy-jumps to any pane by id, title, agent, or folder. With no query in a terminal it opens an interactive picker: type to filter, Up and Down to move, Enter to focus, Tab or Ctrl+Z to focus and zoom, Esc to cancel. With a query it jumps to the best match without a UI. `--list` prints the ranked matches instead of jumping, and `-z` zooms after focusing.

Bound to **Alt+Shift+F** by `mog setup-zellij`.

{{help focus}}

## `mog zoom`

Same matching as `mog focus`, then toggles fullscreen on the target pane. Run it again, or press Ctrl+P then F in Zellij, to restore the grid. It accepts the same query, `--list`, and `--json` options.

{{help zoom}}

## `mog rename`

Pins a manual title on a pane (`mog pin` is an alias). It targets `-p <pane>`, then `$ZELLIJ_PANE_ID`, then the focused pane. The title is applied at once, logged as a `title_locked` event, and kept through later prompts. `-u` unlocks, the same as `mog unpin`.

{{help rename}}

## `mog unpin`

Clears the manual lock on a pane and lets the summarizer resume. The current title stays until the next prompt that is worth naming replaces it.

{{help unpin}}

## `mog refresh`

Re-applies titles and colors to every pane and prunes state for panes that no longer exist. Use it after editing `config.toml`, or to clear tint left over from an older run. `--tint` forces agent background tints on, `--no-tint` forces native terminal colors. Without a flag it follows `grid.pane_tint`, which is off by default.

{{help refresh}}
