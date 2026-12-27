# Changelog

All notable changes to panemog. Versions follow [SemVer](https://semver.org); tags are `vX.Y.Z`.

## [Unreleased]

### Added
- `mog route` sends a task to the right agent on the right machine. A small local model labels the task, your rules pick the target, and live checks skip machines that are offline, busy or missing the repo. It asks before sending unless you set `auto_send`. Start with `mog route --example`, test with `mog route --check`, open it with **Alt+Shift+O** after running `mog setup-zellij`.
- Routing rules can set a model and effort level per target, give one target its own `check`, start Hermes with a task, and send "where were we" tasks to `mog find`.
- `mog route` draws your agents as branches, runs a light over them while it decides, and then becomes the agent it picked, in the same pane. `--new-pane` opens a new one. `auto_send = "always"` sends every task without asking.
- Agents on other machines: `claude@gpu-box` works in `mog add`, `--agents` and `grid.rows` once `[machines.gpu-box]` is in your config. Claude Code's WAIT and READY flashes come back over SSH with nothing installed on the other machine.
- `router.toml` beside `config.toml` holds `[router]` and `[machines]`, so private rules stay out of a config you share.
- `mog yoink` moves Claude Code, Codex and agy chats from loose terminal tabs into the grid, or into a new session with `-N`. Idle chats move right away. Chats that are mid-turn move when the turn ends. Each one resumes with its history, folder, model and permission flags. The grid opens with at least 6 panes, with fresh agents filling the gaps; `--min-panes N` changes that.
- `mog find` searches every Claude Code, Codex and agy chat on this computer and your other machines, then resumes the one you pick. A background index keeps it fast and remembers machines that are asleep.
- `mog route` skips an agent whose plan is nearly used up and picks the next one. When the whole list is out, it offers the agent with the most left.

### Fixed
- `mog balance`, and every command that rebalances, works again on Zellij 0.46.1 in sessions with one tab.
- Rebalancing on Zellij 0.46.1 no longer opens and closes a duplicate of every agent pane, which left holes and uneven cells. Panes collapsed into a stack count too, and come back out as their own cells.
- Rebalancing recognizes panes that run on another machine.
- A Claude pane that resumes its own chat keeps its title instead of resetting to `claude · folder`.

## [0.9.1] - 2026-12-17

### Fixed
- Claude Code `/fork <text>` opens its pane again. Newer Claude Code versions rewrite every session ID in the fork's transcript copy, so panemog couldn't find the source pane and opened nothing. It now finds the parent through the other places its ID still appears.

## [0.9.0] - 2026-12-17

### Added
- Pane titles show the agent's own progress while it works. When a Claude Code or Codex agent posts a line like `████████████░░░░░░░░ 60%  ETA ~2m  ·  3m elapsed`, panemog copies a short version into the title on the next tool call, so the header reads `● skills sync ▰▰▰▱▱ 60% ~2m`. The bar clears when the turn ends or you send a new prompt, and disappears after 15 minutes without a fresh line. Set `progress_in_title = false` in `[grid]` to turn it off.
- `mog setup` detects installed agents, recommends a grid, installs supported hooks and launches. Preview with `--dry-run`.
- `mog share` prints a playable layout link with sample tasks. Try the blocked-agent challenge in the browser and copy the setup command.

### Changed
- Pane titles use offline keywords when no providers are specified. Explicit provider lists still apply.
- Titles stick to the pane's overall task. The title model now sees the request that started the task, so side questions, tweaks and follow-ups keep the label. It changes only when a prompt starts a separate project.

### Fixed
- A headless `claude -p` run inside a pane, like a helper script, no longer takes over that pane's title and state.

## [0.8.3] - 2026-12-15

### Fixed
- agy `/fork <text>` no longer fails without a word. agy reads the text as a target project ID and the fork fails, so panemog opens no pane and now flashes `agy reads /fork <text> as a project ID: send /fork alone` in that pane's title for about eight seconds, then restores the title.

## [0.8.2] - 2026-12-15

### Fixed
- Stream privacy mode (`mog redact on`, `mog --stream`) now covers panemog's own views, not just pane headers. `mog top`, `mog status`, `mog inbox`, `mog focus`, `mog zoom`, `mog next`, `mog diff` and the `mog close` picker show `slot N · agent` instead of the task title and hide folders, branches, prompts and screen previews. Agent, status and age stay visible, and every action still reaches the real pane. Turning the mode on takes effect on the next redraw of an open view.
- `mog diff` in stream mode shows only per-pane counts and a note to run `mog redact off`, never file names, branches or patches.
- Typing a real title as a `mog focus`, `mog zoom`, `mog close` or `mog peek` query still finds the pane in stream mode, but the query is never echoed back.
- `mog peek`, `mog digest` and the web cockpit now use the same slot label as pane headers, and their output filter also masks your `[redact] terms`.
- `--json` output follows the same masking in stream mode and adds `"redacted": true`. With the mode off, JSON is unchanged.

## [0.8.1] - 2026-12-15

### Fixed
- `mog --config PATH` now reaches the whole grid. Panes, hooks, titles and flashes read the same file, including grids started with `--template` or `mog restore`. Before, only the layout used it. Relative paths work from any pane folder.
- Floating shells and popups no longer count as grid panes in `mog status`, `mog top`, `mog refresh`, `mog context`, `mog serve` and `mog cart`, and `mog refresh` leaves their colors alone. Floating agent panes still count.

## [0.8.0] - 2026-12-15

### Upgrade note
- **Hover focus and Wispr auto-Enter are now off by default.** If you relied on them and your config has no `[mouse]` section, run `mog mouse on` (saved per session name) or set `hover_focus = true` and `wispr_auto_enter = true` under `[mouse]` in `~/.config/panemog/config.toml`. Configs that already set either key are unchanged. `middle_click_zoom` and `shift_right_click_clone` are WezTerm bindings from `mog setup-wezterm` and do not depend on these flags.

### Changed
- **Opt-in mouse automation:** `mouse.hover_focus` and `mouse.wispr_auto_enter` default to `false` (in the built-in defaults, the `mog init` template and the daemon fallbacks). `mog mouse on` turns both on for the current session and starts the daemon; `mog doctor` reports the off default as fine.
- **First launch matches what you have installed:** With no `grid.rows` in your config and no `--agents`, `--preset` or `--template`, `mog` builds the grid from the agents on your PATH (honoring custom `[agents.X].command`) instead of always using 3 agy + 3 claude. `mog init` writes a config tailored the same way and prints what it detected. Explicit rows are launched as written, with a short stderr note naming any missing agent and how to fix it.
- **Eye gaze now runs on UniGaze (`mog eye`):** The L2CS-Net (Gaze360) model and the Apple Vision fallback are replaced by UniGaze-B, a MAE-pretrained ViT (WACV 2026). It runs on ETH-XGaze-normalized face crops, maps the 3D gaze ray onto the physical screen plane, and starts on CPU (~25 ms/frame) before switching to a cached CoreML GPU session. `--model unigaze_l16|unigaze_h14` selects the larger variants.
- **Download on first use:** Nothing ships in the package. The first `mog eye on|focus` (or `mog eye setup`) shows the size and the non-commercial MG-NC-RAI-2.0 licence for the weights, asks before downloading, and installs with a progress bar and ETA. Weights come from Hugging Face pinned to a commit and SHA-256, are resumable, and are converted to ONNX locally. Non-interactive callers get a clear error instead of a silent download.
- **Calibrate first:** Turning eye gaze on while uncalibrated opens the smooth-pursuit calibration automatically (`--no-calibrate` skips it). Calibration now opens with an explanation screen and a 3-2-1 countdown before the dot moves.
- **Lower gaze latency:** Pane targeting uses a fixation/saccade-aware filter: heavy smoothing while you hold your gaze on a pane, and a switch within two samples of a real eye jump (single-frame outliers ignored). The tracker's own smoothing is lighter, focus mode runs at 30 fps, and the reticle snaps to the center of the pane you are looking at.
- **Eye tracking is its own feature (`mog eye`):** It no longer needs CyberPet. A separate `mog _eye` daemon owns the camera, calibration, pane focus, reticle, top bar and voice, starts when you turn a mode on, and exits a few seconds after `mog eye off`. `mog pet eye ...` still works as an alias. The pet's `eyes`/`follow` modes read the shared gaze sample instead of running their own tracker. Status messages show as an amber notice in the eye top bar instead of a pet speech bubble. Saved calibration carries over.
- Brief app switches no longer restart the eye tracker; it stops only after two minutes in the background.

### Fixed
- Stream privacy mode (`mog redact on`, `mog --stream`) no longer shows the real task title or branch in pane headers during WAIT/READY flashes, after a click or zoom clears a flash, in the macOS waiting notification, or on new worktree, fork, restored and template panes. The pickers and dashboards (`mog top`, `inbox`, `focus`, `next`, `diff`, `close`) still show real titles.
- `mog` with no supported agent installed now stops with a short message and exit code 1 instead of opening six dead panes (`--dry-run` still prints the layout).
- A missing Zellij now prints a two-line install hint (`brew install zellij` on macOS, https://zellij.dev elsewhere) and exits 1 instead of a Python traceback.
- Hooks run faster: about 31 ms per agent event instead of 41 ms, from skipping argparse and loading rarely used modules only when needed.
- The startup splash keeps "welcome to panemog. i love you." on screen when a randomly picked pony is taller than the terminal.
- agy `/fork` no longer opens a duplicate pane when the fork fails. agy reads any text after `/fork` as a target project ID, so `/fork <prompt>` fails and the pane stays on the original conversation. panemog now checks agy's own log for the fork result before opening a pane.

### Added
- **Docs site:** [panemog.pdl.wtf/docs](https://panemog.pdl.wtf/docs/) has one page per feature, generated from `docs/pages/*.md` and the live argparse tree, plus a full CLI reference. `scripts/build_docs.py --check` runs in CI and pytest, so a command without docs or a stale page fails the build.
- Forking opens a second pane so both conversations stay visible: Claude `/fork` (the new pane attaches to the background copy), Claude `/branch` and agy `/fork` (the new pane resumes the original). The grid rebalances, focus stays where you typed, and eye tracking picks up the new layout. Turn off with `forks.auto_pane = false`.
- Voice follows gaze: saying "send it" now works. panemog watches the default mic's loudness (never the audio itself) and, on a pause, commits the dictation so the words land, sends if they end in "send it", otherwise keeps dictating.
- Eye gaze starts tracking instantly on CPU; the GPU (same accuracy, ~4x faster frames) loads in the background with an amber progress bar in the eye top bar.
- **Voice follows gaze (`mog eye voice on|off|toggle`, `Cmd+Shift+M`):** In eye focus mode, the idle Claude Code or Antigravity pane you look at gets its own dictation turned on (Antigravity via `F5`, Claude Code via an emulated hold-to-talk `Space`, panemog switches Claude voice on in its settings automatically); looking away turns it off with the words left unsent. Close your eyes for ~0.6 s or end with "send it" to submit, with an audible arm and sent cue. Codex and Pi have no terminal dictation and are skipped.

### Fixed
- **`mog --agents ... launch` keeps your flags:** Top-level launch flags (`--agents`, `--slot-cwd`, `--cols`, `-C`, `-s`, `--fresh`, `--tint`, `--config`, `--dry-run`) were reset by the `launch` subcommand's own defaults when you also typed `launch`, so the grid ignored them. They now carry through.
- Finishing calibration no longer switches eye gaze off. It now saves only the calibration fields.

### Removed
- Native Swift/Apple Vision eye tracker (`pet_eye_tracker.swift`) and the `vision` engine; legacy `engine` values map to UniGaze.

## [0.7.0] - 2026-12-12

### Changed
- **Renamed project to `panemog`:** Package, Python module (`panemog`), CLI alias (`panemog`, keeping `mog`), Homebrew formula (`jcpsimmons/tap/panemog`), Nix flake, config/cache/data directories (`~/.config/panemog`, `~/.cache/panemog`, `~/.local/share/panemog`), environment variables (`PANEMOG_*`), site (`panemog.pdl.wtf`), and Zellij/WezTerm integration markers all now use `panemog`.

### Added
- **Eye tracking & gaze focus (`mog pet eye`):** 3D L2CS-Net + MediaPipe CoreML/AVFoundation eye tracker, zero-flicker smooth-pursuit calibration TUI, `panemog_eye` pink border theme, and mouse-focus yielding while eye focus is active.

## [0.6.0] - 2026-12-10

### Added
- **Divergence 3D Teletext BBS UI (Style #5):** Saturated EGA card headers, color-matched halftone `░` shadows, `▀▄█` mosaic HUD/breadcrumb ribbons, Fastext keycap footer, and optional HD Kitty Graphics Protocol native rasterizer (`v` / `--renderer hd`).
- **Lite-model tree auditor (`mog diverge audit`):** Classifies branches into main-train vs. tangents vs. dead ends and up to 4 topic clusters; press `[t]` to dim/hide tangents and `[m]` to switch lane vs. status palettes.
- **Interactive prompt steering (`[s]` / `mog diverge steer`) & synthesis merge (`[b]` / `mog diverge merge`):** Tweak Path A/B prompts inline before forking and combine two branches into a new live synthesis pane.
- **Safety brakes & emergency killswitch (`mog diverge stop` / `Ctrl+Shift+K` / `[K]`):** Gated-by-default branching (`--auto` opt-in), low-burn defaults (`--max-depth 3`, `--max-live 6`), and one-key run/session/agent teardown.

### Fixed
- **Real `agy` & `claude` Divergence auto-branching:** Injects the `mog-diverge` directive in `agy` `PreInvocation` (`invocationNum == 0`), parses `PLANNER_RESPONSE` transcripts and camelCase `transcriptPath`, and resolves executable `mog` argv inside background `_on-stop` / `_audit` workers.
- **Zero-shift hover & clean terminal resize:** Pre-blocks card/inspector geometry across hover, replaces wide/fallback symbols with native single-cell glyphs, disables DECAWM auto-wrap, and clears/positions rows cleanly on `SIGWINCH`.
- **`mog zoom-at` arg validation:** Validates CLI arguments before suppressing during active Divergence 3D sessions (`test_mouse_actions` deterministic even while 3D view is open).

## [0.5.0] - 2026-12-10

### Added
- Waves 3-5 since 0.4.0: `mog blast`, `relay`, `queue`, `diff`, `context`, `template`, `save`/`restore`, `redact`, Atari Sound-On mode (`mog sound`), mouse `zoom-at`/`clone-at`, multi-session `mog --new`.
- Universal harness registry (`mog harnesses`), race arena (`mog race`), onboarding (`mog onboard`), terminal setup (`mog setup-terminal`), web cockpit (`mog serve`), agent context (`mog help --agent`, `mog context-inject`).
- CyberPet 2.0: cursor physics, toys, skins, Missile Command, marquee bubbles and 572 Atari quips (`mog fun pet`).
- `mog fun`: one home for the toys (`pet`, `vibe`, `scores`, `konami`, `cart`). Each still works as `mog <toy>`.
- The ponysay splash is bundled: pure-Python renderer plus the pony art (GPL-3.0, under `src/panemog/ponysay/assets/`). No external `ponysay-rust` install needed.
- GitHub Actions CI: pytest and pyflakes-level lint on Ubuntu and macOS, Python 3.11 and 3.13.
- "First 5 Minutes" section in the README.

### Changed
- Agent hooks are about 2.5x faster (~80ms to ~30ms per event): `mog hook`, `_worker`, `_flash` and `_watch` dispatch from a slim `panemog.entry` module without loading the full CLI.
- `cli.py` split: the argument parser lives in `panemog.cli_parser`, and command modules load on first use instead of at startup.
- `mog --help` hides internal (`_pane`, `_worker`, ...) and toy commands, showing `<command>` instead of a 60-name list.

### Fixed
- Pressing `i` (inbox) in `mog top` crashed with `NameError: cfg`.
- Tests now always import the checkout under test (`tests/conftest.py`), not an editable install from another worktree.

## [0.4.0] - 2026-12-09

UX mega-PR: attention cues, floating mission control, worktree flow, Wispr Flow auto-Enter, presets and doctor.
