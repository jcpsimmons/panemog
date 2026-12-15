# panemog

Live site and browser simulator: [panemog.pdl.wtf](https://panemog.pdl.wtf)

A configurable 6-up Zellij grid for running Claude Code, Codex, `agy`, or custom CLIs at the same time. Stop larping as a 10x multi-agent operator while five unnamed "claude" tabs sit cooked on a `y/n` prompt. Panemog names every pane after its real task, flashes the exact agent that needs you, and snaps chopped grids back into clean geometry with one command.

[![Watch the walkthrough on YouTube](https://img.youtube.com/vi/EMe1j1Km58E/maxresdefault.jpg)](https://youtu.be/EMe1j1Km58E)

```text
+-----------------------+-----------------------+-----------------------+
| 🔵 ● wezterm tab ui   | 🔵 ✓ stripe webhook   | 🔵 ✓ auth refactor    |
+-----------------------+-----------------------+-----------------------+
| 🟠 ✓ pharmacist mvp   | 🔴 WAIT ! approve sh  | 🟡 READY · zellij kdl |
+-----------------------+-----------------------+-----------------------+
```

## First 5 minutes

```sh
./install.sh            # or: brew install jcpsimmons/tap/panemog && mog init && mog install
mog                     # gigachad 3x2 grid of agents (re-attach any time with `mog`)
mog next                # jump straight to whichever pane is holding up the show
mog balance             # fix chopped pane geometry after opening or closing panes
mog doctor --fix        # heal hooks, config, or stale state when something looks cooked
```

That is the high IQ loop. Everything below is optional panemaxxing. The aura-farming extras live under `mog fun`.

## Why your current setup is mid

Running one agent per window and Alt-Tabbing between six tabs titled "claude" is unc behavior. You lose frame the second two agents finish at once, you get blackpilled hunting for the one stuck on a permission prompt, and moving into some cringe Electron wrapper just to see your panes means waiting a week every time Claude Code or Codex ships a feature.

Panemog keeps you on the stock CLIs you already run, arranges them into a real 6-up Zellij grid, and lets your terminal hold frame while six agents ship in parallel. Zero cloud accounts, zero glowie telemetry, zero third-party Python dependencies.

## Features

- **Gigachad 3x2 grid and `mog balance`.** Launch 3 `agy` panes on top and 3 `claude` panes on bottom, or any NxM layout you want. Run `mog balance` any time to fix chopped layouts and snap open panes into clean rows (`4 -> 2+2`, `5 -> 2+3`, `6 -> 3+3`) without killing running agents.
- **Terminal looksmaxxing with native colors.** Keeps your regular terminal color scheme untouched by default (`pane_tint = false`) so your chat stays readable, using clean header badges (`🔵` AGY, `🟠` Claude, `🟢` Codex, or ASCII `[AGY]`/`[CC]`/`[CDX]`). Subtle opt-in background tinting is still there via `pane_tint = true` or `mog --tint`.
- **Light-mode attention flashes so nothing goes cooked.** Unfocused `waiting` panes flip to warm light mode (`#F5F1E6` / `#16181D`) and flash `🔴 WAIT !`. Unfocused `done` panes flip to cool light mode (`#EBF2F7`) and flash `🟡 READY ·`. The instant you focus or reply, the pane snaps straight back to dark mode. No more realizing an agent sat blocked for ten minutes while you were coping in another tab.
- **Floating mission control without losing frame.** `Alt+Shift` Zellij shortcuts launch floating popups straight over running agents: `mog focus` / `mog zoom` (fuzzy jump plus fullscreen toggle), `mog inbox` (attention queue with `[y]`/`[n]`/`[c]` quick replies), `mog top` (single-key command deck: `z` zoom, `p` peek, `c` clear, `x` close, `i` inbox, `b` balance), `mog peek` / `mog digest` (clean scrollback tail), and `mog close` (safe cleanup plus auto-balance).
- **Per-pane Git worktrees and hot-swaps.** Automatic `[branch*]` title badges for worktree panes (`show_git_branch = "worktree"`), one-command isolated Git worktrees (`mog wt <branch>` / `mog add -w <branch>` and `mog wt clean`), `mog clone` / `mog swap` (swap a mid agent out in-place while keeping `cwd`), and `mog history` activity sprint replay.
- **Focus-aware audio alerts, hover-focus, Wispr Flow auto-Enter, and right-click `/clear`.** Cooldown-gated macOS sound and spoken alerts (`[alerts]`, DND-aware via `mog alert`), hover-to-focus plus Wispr Flow dictation auto-Enter (`mog mouse`, `[mouse]`), and WezTerm right-click `/clear` (`mog setup-wezterm` maps right-clicking any agent pane straight to `/clear` + Enter via `mog clear-at`).
- **Full `agy` / `claude` / `codex` parity plus `Ctrl+Z` job control.** Lifecycle hooks for all three CLIs, interactive `zsh` job control (`Ctrl+Z`, `jobs`, `fg`), workspace presets (`mog preset`), `mog setup-zellij`, and `mog doctor --fix`.
- **Clean `/clear` resets.** Running `/clear` (or `/new` in `agy`/`codex`) resets the pane title to `○ new session` with a hollow circle instead of the colored agent dot, so you know immediately which slots are free.
- **Live 1-3 word pane titles.** Summarized in a detached background worker without adding turn latency. Every pane tells you what it is working on instead of six NPC tabs all named "claude".
- **Eye-gaze focus that actually mogs (`mog eye focus`).** Look at a pane and it takes focus. Runs UniGaze, a ViT gaze model from WACV 2026, entirely on your Mac at ~13 ms a frame. Opt-in, downloaded on first use, and your camera feed never leaves the machine. Numbers below.
- **Zero glowie deps.** Pure Python 3.11+ standard library only. Nothing phones home.
- **Flexible summarizer fallback chain.** OpenRouter, Vercel AI Gateway, OpenAI, Anthropic, `claude -p --model haiku`, custom OpenAI-compatible local or hosted endpoints, or an offline keyword heuristic if you want full sigma air-gapped mode.

## Requirements

- [Zellij](https://zellij.dev) (`0.40+`; pane color tinting uses `zellij action set-pane-color` introduced in newer Zellij releases such as `0.45+`, while pane titles work on any version with `rename-pane`)
- Python 3.11+
- At least one agent CLI (`agy`, `claude`, `codex`, etc.)

## Install

```sh
git clone https://github.com/jcpsimmons/panemog.git ~/github/panemog
cd ~/github/panemog
./install.sh
```

`install.sh` installs `~/.local/bin/mog` (plus a `panemog` alias) linked straight to your clone so `git pull` updates it in place, writes `~/.config/panemog/config.toml` if missing, and installs global hooks for Antigravity CLI (`~/.gemini/config/hooks.json`), Claude Code (`~/.claude/settings.json`), and Codex CLI (`~/.codex/hooks.json`) while preserving all existing hooks.

Or install through **Homebrew**, **Nix**, or `uv`:

```sh
# Homebrew (macOS / Linux)
brew install jcpsimmons/tap/panemog
mog init && mog install

# Nix flake
nix run github:jcpsimmons/panemog
nix profile install github:jcpsimmons/panemog

# uv / pipx
uv tool install git+https://github.com/jcpsimmons/panemog.git
mog init
mog install
```

## Usage

```sh
# Launch (or re-attach to) the default 3x2 grid, or spin up an extra parallel grid
mog
mog --new                # launch an independent session (panemog-2, panemog-3, ...) alongside the current one
mog -s work --agents claude:4

# Custom grid composition and columns (agentmaxxing)
mog --agents agy:2,claude:2 --cols 2
mog --agents claude:4,codex:2 --cols 3

# Launch in a specific directory, or nuke and rebuild an existing session
mog -C ~/code/my-app --fresh

# Inspect live pane titles, states, and elapsed age (or open the live TUI command deck)
mog status
mog top                  # or: mog status -w

# Jump straight to the next pane waiting/ready for you, or open floating mission control
mog next
mog focus                # interactive fuzzy pane jump (--zoom / mog zoom for fullscreen)
mog inbox                # waiting/ready triage queue with [y]/[n]/[c] quick replies
mog peek 3 -n 20         # inspect last 20 clean lines without losing focus
mog digest               # compact tail summary across waiting/ready/idle panes

# Spawn panes, isolated Git worktrees, clone, hot-swap, and clean close
mog add claude -C ~/code/my-app
mog wt feat-auth agy     # create/reuse Git worktree + spawn locked pane (mog wt clean removes idle ones)
mog clone                # duplicate focused pane cwd into a new pane
mog swap codex           # swap out a mid agent in-place while keeping cwd
mog close --fresh        # close all fresh (○ new session) panes and rebalance the grid

# Pin a manual pane title (prevent auto-retitle) or unpin it
mog rename "auth refactor"
mog unpin

# Batch commands, fan-out prompts, relay context, queue follow-ups, and sprint history
mog blast -p "/compact" --idle        # broadcast to all idle panes with 100ms stagger
mog relay 1 4 --diff                  # send pane 1 scrollback + git diff to pane 4 for review
mog queue add 2 "run pytest and push" # auto-dispatch next prompt once pane 2 finishes
mog send --idle "/clear"
mog diff                              # floating worktree diff & ship overlay ([d] diff [c] commit)
mog context                           # per-pane context-window fill % + idle heat aging
mog history --today                   # timestamped agent activity log & sprint replay
mog alert status                      # check sound/TTS alert settings, DND state, and cooldown

# Maximalist Atari 2600 Sound-On mode (24 synthesized TIA cues from real Atari SF2 samples)
mog sound on                          # flip on all Atari cues (hover pentatonic, combos, boot, 6-up overdrive)
mog sound off                         # mute all Atari cues
mog sound test overdrive_6up          # preview any cue

# Livestream privacy mode, templates, and crash recovery checkpoints
mog redact on                         # mask sensitive repo/branch/secrets across headers, peek, & TTS
mog template save dev                 # snapshot multi-repo grid blueprint (launch via `mog --template dev`)
mog save                              # save rolling session checkpoint
mog restore                           # rebuild grid & resume Claude/Codex sessions

# Save and launch named multi-repo workspace presets
mog preset save work
mog --preset work

# Universal harness matrix (agy, claude, codex, opencode, cursor, grok + custom),
# parallel race arena, interactive onboard, terminal parity, context injection, and web cockpit
mog harnesses                           # list detected CLIs + hook vs screen-diff mode
mog race "fix flaky auth" --agents claude,codex --test "pytest -q"
mog race judge && mog race pick 1       # pit models head-to-head and merge whichever one ratios the other
mog serve --tailscale                   # localhost / Tailscale token-authed companion web UI
mog onboard --heal                      # 30s guided setup + self-heal via preferred agent
mog setup-terminal                      # auto-configure WezTerm, Ghostty, Kitty, or iTerm2
mog context-inject status|on|off        # zero-bloat (~55 tok) `mog help --agent` pointer
mog help --agent                        # token-efficient subcommand cheat sheet for LLMs

# Aura-farming extras (Synthworld edition): `mog fun` lists them; each also works as `mog <toy>`
mog fun pet on                          # click-through pixel mascot dashing to cooked panes (plus eye-gaze focus)
mog fun vibe on                         # ambient Synthworld hum (swells when 4+ panes are locked in)
mog fun scores                          # retro 3-initial arcade high-score cabinet
mog fun cart                            # export shareable Atari cartridge PNG / ANSI flex card for max terminal SMV
mog fun konami                          # Synthworld neon wireframe tunnel (or ↑↑↓↓←→←→BA in mog top)

# Fix chopped grids in the active tab (e.g. 5 -> 2 + 3)
mog balance
mog balance --rows 1   # equal-width columns
mog balance --cols 1   # equal-height rows

# Re-apply titles and color settings to all open panes (resets tint when pane_tint = false)
mog refresh

# Diagnostics, stale-pane GC, Zellij Alt+Shift shortcuts, and mouse automation
mog doctor --fix
mog setup-zellij       # sets mouse_hover_effects false + Alt+Shift (n/f/i/t/b/a/x/m/d/r/s) shortcuts
mog setup-wezterm      # right-click /clear, middle-click zoom, Shift+right-click clone inside Zellij panes
mog mouse status       # inspect/toggle hover-to-focus and Wispr Flow dictation auto-Enter

# Preview the fullscreen animated PANEMOG intro splash (plays on new sessions by default)
mog splash
mog --no-splash        # skip intro splash on launch

# Print zsh autocompletion script (installed automatically by ./install.sh)
mog completion zsh

# Preview the generated Zellij KDL layout without launching
mog --dry-run
```

### Divergence (3D branch explorer)

Experimental A/B branching cockpit for testing parallel agent ideas or git-worktree code paths inside a Teletext BBS 3D tree. Let two approaches race until one mogs the other, prune dead ends, or merge the winning lines:

```bash
mog diverge agy "Compare SQLite vs DuckDB"   # gated by default (--auto opt-in, depth=3, max-live=6)
mog diverge 3d --demo                         # preview 31-node Style #5 Teletext 3D tree
mog diverge steer -n root --a "..." --b "..." # edit proposed A/B prompts before splitting
mog diverge merge A B                         # synthesize two branches into one merged pane
mog diverge audit                             # tag main-train vs tangent lanes & topic clusters
mog diverge stop [--all]                      # emergency killswitch (also Ctrl+Shift+K in Zellij / K in 3D)
```

In the 3D view: drag to orbit, scroll to zoom, MMB/Shift+drag to pan, click any node card to jump straight to its pane, `[y]` fork, `[s]` steer prompts inline, `[b]` two-step merge, `[t]` dim/hide tangents, `[K]` stop run.

### Eye gaze (look at a pane, it takes focus)

`mog eye focus` turns your webcam into a pane selector. Look at an agent, it gets focus. Press `Cmd+R` for a ~30 second calibration and `Cmd+E` to stop. It runs as its own background daemon and doesn't need CyberPet.

```bash
mog eye setup                    # one-time install, asks first, progress bar + ETA
mog eye focus                    # look-to-focus (offers setup the first time)
mog eye voice on                 # the pane you look at gets dictation (Cmd+Shift+M)
mog eye model unigaze_h14        # swap in the biggest model if you want the last 0.2 degrees
mog eye off
```

`mog pet eye ...` is kept as an alias. The pet's own `mog eye eyes` / `mog eye follow` modes still work: the pet's eyes, or the whole pet, follow your gaze.

Most webcam eye tracking is a mid CNN squinting at your pupils. This is the current research heavyweight, ported to run locally and checked number for number against the reference code.

- **UniGaze-B by default.** It's a ViT from Qin, Zhang and Sugano (WACV 2026), pretrained on a huge pile of unlabeled faces with MAE and then trained for gaze. The L and H variants are one command away.
- **Under 5 degrees before you calibrate.** Mean error is 4.73 degrees on MPIIFaceGaze, 5.86 on GazeCapture and 6.31 on EYEDIAP, each tested leave-one-dataset-out, so the model never saw those people or cameras in training. At 60 cm from the screen, 4.73 degrees is about 5 cm. Calibration then fits the rest to your face and your monitor.
- **2.25e-6 radians off the reference.** Our ONNX build matches the official PyTorch model to within 2.25e-6 radians on every output. That's about 0.0001 degrees, so the port gives up nothing.
- **0.000 mm geometry error.** Each face crop gets the same ETH-XGaze normalization the model trained on. Panemog then intersects the 3D gaze ray with your actual screen, using the physical size macOS reports. Over 200 random head poses the round trip lands within 0.000 mm on screen and 1e-14 on rotation. No flipped axes, no fudge factors.
- **~13 ms a frame.** That's on the Apple GPU through CoreML. The first launch runs on CPU at ~25 ms while the GPU version compiles in the background. The video never leaves your machine.

The weights are not bundled. The first time you turn eye gaze on, panemog shows the size (346 MB for B, 1.2 GB for L, 2.5 GB for H), where it comes from, and the license, then asks. Each download is pinned to a Hugging Face commit, checked by SHA-256, and resumes if interrupted. Panemog converts the weights to ONNX on your machine inside their own venv, so the core app stays dependency free. The UniGaze weights are licensed for non-commercial use only ([MG-NC-RAI-2.0](https://huggingface.co/UniGaze/UniGaze-models/blob/main/LICENSE.txt)). macOS only for now.

`panemog` also works as an alias for `mog`.

## Credits

The startup splash bundles a pure-Python port of [ponysay](https://github.com/jcpsimmons/ponysay-rust) with its pony art. The art and balloons are GPL-3.0-or-later and ship in `src/panemog/ponysay/assets/` with their own `COPYING`, `LICENSE`, and `CREDITS`. The rest of panemog is MIT.

## Configuration (`~/.config/panemog/config.toml`)

Run `mog init` to generate `~/.config/panemog/config.toml`. Highlights:

- **`[grid]`**: customize `session`, `rows` (any 2D array of agent names), `frame_style` (`"full"`, `"titles"`, `"none"`), `badge_style` (`"emoji"`, `"ascii"`, `"none"`), `show_git_branch` (`"worktree"`, `"always"`, `"off"`), `pane_tint` (`false` by default to keep your terminal theme), `splash` (`"new_session"`, `"first_run"`, `"always"`, or `"off"`), `splash_duration`, and `shell_on_exit`.
- **`[status]`**: configure `working_glyph`, `idle_glyph`, `waiting_glyph`, `fresh_glyph` (`○`), `fresh_title` (`new session`), `stall_seconds` (`300`), `stall_glyph` (`⏳`), `notify_on_waiting_seconds`, `attention_style` (`"light"`, `"pulse"`, `"amber"`, or `"none"`), `attention_bg` / `attention_fg`, `ready_bg` / `ready_fg`, `flash_on_waiting`, `flash_on_done`, `flash_interval`, and `flash_max_seconds`.
- **`[alerts]`**: configure `sound_enabled`, `waiting_sound` (`"Glass"`), `done_sound` (`"Pop"`), `speak_enabled`, `speak_voice`, `speak_rate`, `cooldown_seconds` (`15`), `only_when_unfocused`, and `respect_dnd`.
- **`[sound]`**: maximalist Atari 2600 SFX bank (`enabled = false`, `volume = 0.65`, `respect_dnd = true`; toggle cleanly with `mog sound on|off` or `Alt+Shift+s`).
- **`[queue]`**: `settle_seconds` (`2.5`) settle wait before auto-dispatching queued prompts.
- **`[snapshots]`**: `auto_interval_seconds` (`60`) periodic checkpoint interval for `mog restore`.
- **`[mouse]`**: configure `hover_focus` (`true`), `hover_dwell_ms` (`120`), `wispr_auto_enter` (`true`), `wispr_enter_delay_ms` (`200`), `middle_click_zoom` (`true`), `shift_right_click_clone` (`true`), `wispr_app_bundle`, and `wispr_db_path`.
- **`[presets.<name>]`**: saved via `mog preset save <name>` (`session`, `rows`, `slot_cwds`) and launched via `mog --preset <name>`.
- **`[summarizer]`**: reorder `providers` (`openrouter`, `ai_gateway`, `openai`, `anthropic`, `claude_cli`, `custom`, `heuristic`), tune `max_words` / `max_chars`, or point `custom_base_url` + `custom_model` at a local vLLM, Ollama, or LM Studio server.
- **`[agents.<name>]`**: override `command`, `args` (for example `args = ["--dangerously-skip-permissions"]`), `emoji`, `ascii_badge`, `idle_bg`, `working_bg`, and `fg`, or add your own custom agent sections.

## How it works

1. `mog` generates a Zellij KDL layout and starts a named session where each pane runs `mog _pane`.
2. `_pane` sets the initial title and tint, launches your agent CLI as a real foreground `zsh` job (supporting `Ctrl+Z`, `jobs`, `fg`), and resets pane color and title when the agent exits.
3. Lifecycle hooks (`SessionStart`, `PreInvocation`/`UserPromptSubmit`, `PermissionRequest`, `Notification`, `PostToolUse`, `Stop`, `SessionEnd`) for `agy`, `claude`, and `codex` only activate when `ZELLIJ_PANE_ID` is present, leaving normal non-Zellij terminals untouched.
4. On new or shifted prompts, the hook spawns a detached `mog _worker` that picks a 1-3 word lowercase task label and updates the pane title and color via `zellij action`.

## Uninstall

```sh
~/github/panemog/install.sh --uninstall
```


<!-- PDL-NETWORK:START -->
## More from Plausible Deniability Labs

- [Plausible Deniability Labs](https://pdl.wtf?ref=gh-panemog) - Research reports, benchmarks, and open-source tools.
- [meshmog](https://meshmog.pdl.wtf?ref=gh-panemog) - Split one Mixture-of-Experts model across your own GPUs over key-bound mTLS.
- [BasedBench](https://basedbench.pdl.wtf?ref=gh-panemog) - Benchmark measuring how far you can push frontier and open-weight models.
- [Inkling Halo](https://pdl.wtf/halo?ref=gh-panemog) - AppSec LoRA observatory: 0% frozen thinking loops to 59.5% patched in 8 minutes on 1x B200.
- [skrrt](https://skrrt.pdl.wtf?ref=gh-panemog) - Find the single neuron that steers a language model into a persona.
- [H-1B Guide](https://pdl.wtf/h1b?ref=gh-panemog) - Say vs. Do voter guide across 30 midterm races and 1,035 immigration bills.
- [User Autonomy](https://pdl.wtf/reports/ai-user-autonomy.pdf?ref=gh-panemog) - Investment thesis on user autonomy as AI's next competitive advantage.
- [Showreel 95](https://showreel95.com?ref=gh-panemog) - Native macOS screen recorder and editor with a Windows 95 desktop shell.
- [Essays](https://drjoshcsimmons.com?ref=gh-panemog) - Essays on AI, technology, and the repricing of creative labor.
<!-- PDL-NETWORK:END -->
