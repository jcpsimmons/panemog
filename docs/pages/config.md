---
title: Configuration
nav: Configuration
order: 150
summary: Every section and key of ~/.config/panemog/config.toml, with its default and what it does.
---

panemog reads one TOML file. Every key is optional: your file is merged over the built-in defaults, section by section, so you only write what you want to change. With no file at all, the defaults apply.

```sh
mog init              # write the full commented template
mog init --force      # overwrite an existing file
```

The file lives at `~/.config/panemog/config.toml`. Override the path with `--config PATH` on a command, or with the `PANEMOG_CONFIG` environment variable. A grid launched with `--config` passes that file to its panes, hooks, and titles. To use another file for every `mog` command, set `PANEMOG_CONFIG` in your shell profile.

Edits apply to the next thing that reads the config. Layout keys (`rows`, `frame_style`, `badge_style`) take effect on the next `mog launch`. Title, attention, alert, and sound keys are read by the hooks and watcher as events arrive; run `mog refresh` to re-apply titles and colors to a running grid.

## `[grid]`

The shape and look of the grid. See [Launch the grid](launch) for the flags that override these per launch.

| Key | Default | Meaning |
|---|---|---|
| `session` | `"panemog"` | Zellij session name that `mog` creates or attaches to. |
| `rows` | written by `mog init` from the agents it detects | The grid: each inner list is a row of agent names. Names refer to `[agents.<name>]`. Without this key, every launch sizes the grid from what is installed (see [Launch the grid](/docs/launch#cmd-launch)). |
| `frame_style` | `"full"` | Pane frames: `"full"`, `"titles"`, or `"none"`. |
| `compact_bar` | `true` | Show Zellij's one-line compact bar at the bottom of the tab. |
| `shell_on_exit` | `true` | Drop to an interactive shell when an agent exits, so the pane stays. |
| `pane_tint` | `false` | Tint pane backgrounds per agent. Off keeps your terminal color scheme. |
| `progress_in_title` | `true` | Show the agent's latest progress line in the pane title while it works (`▰▰▰▱▱ 60% ~2m`). |
| `badge_style` | `"emoji"` | Pane title badge: `"emoji"`, `"ascii"` (`[CC]`), or `"none"`. |
| `show_git_branch` | `"worktree"` | Append the git branch to titles: `"off"`, `"worktree"` (only in linked worktrees), or `"always"`. |
| `splash` | `"new_session"` | When the intro splash plays: `"new_session"`, `"first_run"`, `"always"`, or `"off"`. |
| `splash_duration` | `1.6` | Seconds the splash animation runs. |
| `inject_agent_context` | `true` | Give each agent a tiny (about 55 token) pointer to panemog on launch. `mog context-inject off` disables it. |

## `[summarizer]`

How pane titles are written. Providers are tried in order and the first one with valid credentials wins, so `heuristic` last means a title always exists, with no network.

| Key | Default | Meaning |
|---|---|---|
| `providers` | `["heuristic"]` | Offline titles. Explicit provider lists are tried in order. Add `"custom"` to use the custom endpoint below. |
| `max_words` | `3` | Words in a title. |
| `max_chars` | `24` | Character cap on a title. |
| `openrouter_model` | `"google/gemini-2.5-flash-lite"` | Model for the `openrouter` provider. |
| `ai_gateway_model` | `"anthropic/claude-haiku-4.5"` | Model for the `ai_gateway` provider. |
| `openai_model` | `"gpt-4o-mini"` | Model for the `openai` provider. |
| `anthropic_model` | `"claude-haiku-4-5"` | Model for the `anthropic` provider. |
| `custom_base_url` | `""` | Base URL of an OpenAI-compatible local or custom endpoint. |
| `custom_model` | `""` | Model name for the custom endpoint. |
| `custom_api_key_env` | `""` | Name of the environment variable that holds the custom endpoint's API key. |

## `[status]`

Title glyphs, stall detection, and the attention flashes. See [Titles and attention](attention) for how they look.

| Key | Default | Meaning |
|---|---|---|
| `working_glyph` | `"●"` | Glyph for a working pane. |
| `idle_glyph` | `"✓"` | Glyph for an idle or finished pane. |
| `waiting_glyph` | `"!"` | Glyph for a pane waiting on you. |
| `fresh_glyph` | `"○"` | Hollow circle shown after `/clear`. |
| `fresh_title` | `"new session"` | Title shown after `/clear`. |
| `stall_seconds` | `300` | Mark working or waiting panes stalled after this many seconds. `0` disables. |
| `stall_glyph` | `"⏳"` | Glyph for a stalled pane. |
| `notify_on_waiting_seconds` | `0` | Send a macOS notification after waiting this long. `0` disables. |
| `flash_on_waiting` | `true` | Flash the title on permission or question prompts. |
| `flash_on_done` | `true` | Flash an unfocused pane's title when a turn finishes. |
| `flash_interval` | `0.7` | Seconds between flash frames. |
| `flash_max_seconds` | `0` | Stop flashing after this long. `0` flashes until acknowledged. |
| `attention_style` | `"light"` | Pane highlight: `"light"`, `"pulse"`, `"amber"`, or `"none"`. |
| `attention_bg` | `"#F5F1E6"` | Background of a waiting pane in `light` mode (warm paper). |
| `attention_fg` | `"#16181D"` | Text color of a waiting pane in `light` mode. |
| `ready_bg` | `"#EBF2F7"` | Background of an unfocused finished pane (cool paper). |
| `ready_fg` | `"#16181D"` | Text color of an unfocused finished pane. |
| `attention_on_done` | `true` | Highlight unfocused panes when a turn finishes. |
| `attention_on_focused` | `false` | Also highlight the focused pane. Off keeps it native. |
| `attention_clear_on_focus` | `true` | Snap back to normal colors when you focus the pane. |
| `waiting_bg` | `"#241C08"` | Background of a waiting pane when `attention_style = "amber"`. |
| `waiting_fg` | `""` | Text color for the amber style. Empty leaves it unset. |

## `[alerts]`

Focus-aware sounds and speech through macOS system tools.

| Key | Default | Meaning |
|---|---|---|
| `sound_enabled` | `false` | Play a macOS system sound when an agent waits or finishes. |
| `waiting_sound` | `"Glass"` | Sound name in `/System/Library/Sounds`, or a path to an `.aiff`, `.caf`, or `.wav` file. |
| `done_sound` | `"Pop"` | Same, for a finished turn. |
| `speak_enabled` | `false` | Speak a short status phrase with macOS `say`. |
| `speak_voice` | `""` | Voice for `say -v`. Empty uses the system default. |
| `speak_rate` | `200` | Speech rate in words per minute (`say -r`). |
| `cooldown_seconds` | `15` | Minimum seconds between alerts per session and mode. |
| `only_when_unfocused` | `true` | Stay quiet when the pane is already focused. |
| `respect_dnd` | `true` | Stay quiet while macOS Focus or Do Not Disturb is on. |

## `[sound]`

The Atari 2600 sound effects mode (`mog sound on` and `mog sound off` toggle `enabled`).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Turn the SFX mode on. |
| `volume` | `0.65` | Volume multiplier, 0.0 to 2.0. |
| `respect_dnd` | `true` | Stay quiet while macOS Focus or Do Not Disturb is on. |
| `hover_ticks` | `true` | Play a relay click once per pane switch when hover-focus moves you. |

## `[queue]`

| Key | Default | Meaning |
|---|---|---|
| `settle_seconds` | `2.5` | Wait this long after a pane goes done or idle before sending its next queued prompt. |

## `[router]` and `[machines]`

Rules for `mog route` and agents on other machines. They can live here or in a `router.toml` in the same folder. See [Route](/docs/route).

## `[snapshots]`

| Key | Default | Meaning |
|---|---|---|
| `auto_interval_seconds` | `60` | How often the watcher writes an automatic checkpoint. `0` disables. See `mog save`. |

## `[retro]`

Arcade-style extras.

| Key | Default | Meaning |
|---|---|---|
| `crt_clear` | `true` | A 160 ms CRT beam-collapse effect in the header on `/clear`. |
| `glitch_titles` | `true` | Scramble-decode animation when a 1 to 3 word title locks in. |
| `streak_banners` | `true` | Escalating streak toast banners on fast acknowledgements. |
| `pet_enabled` | `false` | Click-through pixel mascot overlay (`mog pet on`). |
| `vibe_volume` | `0.20` | Ambient hum volume multiplier (`mog vibe on`). |
| `vibe_threshold` | `4` | Number of working panes that swells the hum from chill to hyper. |
| `arcade_initials` | `""` | Three-character initials for the `mog scores` leaderboard. Derived when blank. |

## `[mouse]`

Mouse and dictation helpers (macOS with WezTerm).

| Key | Default | Meaning |
|---|---|---|
| `hover_focus` | `false` | Focus the hovered agent pane after the dwell time. Opt-in: set it here for every session, or run `mog mouse on` for one session. |
| `hover_dwell_ms` | `120` | Milliseconds the cursor must rest on a pane before it takes focus. |
| `wispr_auto_enter` | `false` | Press Enter after Wispr Flow pastes dictation into an agent pane. Opt-in, like `hover_focus`. |
| `wispr_enter_delay_ms` | `200` | Settle delay before confirming the pasted text and sending Enter. |
| `wispr_app_bundle` | `"com.github.wez.wezterm"` | App bundle id of the terminal that receives the paste. |
| `wispr_db_path` | `"~/Library/Application Support/Wispr Flow/flow.sqlite"` | Wispr Flow database panemog watches for dictation. |
| `middle_click_zoom` | `true` | Reserved. Middle-click zoom comes from the `mog setup-wezterm` bindings and does not read this key yet. |
| `shift_right_click_clone` | `true` | Reserved. Shift+right-click clone comes from the `mog setup-wezterm` bindings and does not read this key yet. |
| `drag_resize` | `false` | Allow dragging pane borders to resize. Off, a click on a border focuses the pane instead. |

## `[agents.<name>]`

One table per agent. The name is what you write in `rows` and `--agents`. Six are built in (`agy`, `claude`, `codex`, `opencode`, `cursor`, `grok`), and you can add your own: a name with no table runs the command `<name>` with a white badge.

| Key | Default | Meaning |
|---|---|---|
| `command` | `[<name>]` | Program to run, as a list. |
| `args` | `[]` | Extra arguments passed to the command. |
| `label` | the name | Name shown in pane titles. |
| `emoji` | per agent | Badge for `badge_style = "emoji"`. |
| `ascii_badge` | per agent | Badge for `badge_style = "ascii"`, shown as `[CC]`. |
| `idle_bg` | per agent | Tint for an idle pane when `pane_tint = true`. |
| `working_bg` | per agent | Tint for a working pane when `pane_tint = true`. |
| `fg` | `""` | Text color for tinted panes. Empty leaves it unset. |

Built-in defaults:

| Agent | `command` | `emoji` | `ascii_badge` | `idle_bg` | `working_bg` |
|---|---|---|---|---|---|
| `agy` | `["agy"]` | 🔵 | `AGY` | `#0B1117` | `#101A24` |
| `claude` | `["claude"]` | 🟠 | `CC` | `#121018` | `#1B1626` |
| `codex` | `["codex"]` | 🟢 | `CDX` | `#0B1510` | `#102018` |
| `opencode` | `["opencode"]` | 🟣 | `OC` | `#120E1A` | `#1B1528` |
| `cursor` | `["cursor-agent"]` | 🔷 | `CUR` | `#0B131A` | `#101E28` |
| `grok` | `["grok"]` | ⚡ | `GRK` | `#16120B` | `#221C10` |

Overriding one key keeps the others. This changes only how Claude starts:

```toml
[agents.claude]
args = ["--model", "opus"]
```

## `[presets.<name>]`

Empty by default. `mog preset save NAME` writes these tables for you, and you can write them by hand.

| Key | Meaning |
|---|---|
| `rows` | Rows of agent names, same shape as `[grid] rows`. |
| `slot_cwds` | Working directory per slot, in slot order. |
| `session` | Session name to launch into. `-s` overrides it. |
| `pane_tint` | Override `[grid] pane_tint` for this preset. |
| `frame_style` | Override `[grid] frame_style` for this preset. |

See `mog preset` in [Launch the grid](launch).

## Environment variables

| Variable | Effect |
|---|---|
| `PANEMOG_CONFIG` | Path of the config file. `--config` wins over it. |
| `PANEMOG_STATE_DIR` | Where panemog keeps pane state, layouts, and snapshots. |
| `PANEMOG_TEMPLATES_DIR` | Where `mog template` stores its JSON files. Default is `templates/` next to the config file. |
| `PANEMOG_NO_SPLASH` | Set to `1` to skip the intro splash. |
