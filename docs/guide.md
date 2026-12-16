# panemog guide

The full reference for `mog`. The [README](../README.md) has the short version: what panemog is, the recommended install, and the three commands worth learning first. `panemog` also works as an alias for `mog`.

- [Requirements](#requirements)
- [Install](#install)
- [Usage](#usage)
- [What each feature does](#what-each-feature-does)
- [Divergence (3D branch explorer)](#divergence-3d-branch-explorer)
- [Eye gaze (look at a pane, it takes focus)](#eye-gaze-look-at-a-pane-it-takes-focus)
- [Configuration](#configuration-configpanemogconfigtoml)
- [Privacy and network use](#privacy-and-network-use)
- [How it works](#how-it-works)
- [Uninstall](#uninstall)

## Requirements

- [Zellij](https://zellij.dev) (`0.40+`; pane color tinting uses `zellij action set-pane-color` introduced in newer Zellij releases such as `0.45+`, while pane titles work on any version with `rename-pane`)
- Python 3.11+
- At least one agent CLI (`agy`, `claude`, `codex`, etc.)

Homebrew installs Zellij and Python for you. The other methods expect them on your `PATH` already.

## Install

### Homebrew (recommended, macOS / Linux)

```sh
brew install jcpsimmons/tap/panemog && mog setup
```

Run `mog setup --dry-run` to preview the grid and hook changes first. Setup keeps existing settings and installs hooks for supported agents in the selected grid. Use `mog` to return later.

Run `mog share` to print a browser link with just the layout and agent types. The simulator uses sample tasks. The recipient can copy a command like `mog setup --agents claude:4,codex:2 --cols 3` to try the same grid.

### From a clone with `install.sh`

```sh
git clone https://github.com/jcpsimmons/panemog.git ~/github/panemog
cd ~/github/panemog
./install.sh
```

`install.sh` installs `~/.local/bin/mog` (plus a `panemog` alias) linked straight to your clone so `git pull` updates it in place, writes `~/.config/panemog/config.toml` if missing, installs zsh completion, and runs the same hook install as `mog install`.

### Nix and uv

```sh
# Nix flake
nix run github:jcpsimmons/panemog
nix profile install github:jcpsimmons/panemog

# uv / pipx
uv tool install git+https://github.com/jcpsimmons/panemog.git
mog setup
```

### What `mog init` and `mog install` change

- `mog init` writes `~/.config/panemog/config.toml` (`--force` overwrites an existing one). It looks for the agent CLIs you have installed and builds the default grid from those, instead of always starting 3 `agy` panes over 3 `claude` panes. A first `mog` launch without a config does the same detection.
- `mog install` adds panemog's lifecycle hooks to Antigravity CLI (`~/.gemini/config/hooks.json`), Claude Code (`~/.claude/settings.json`), and Codex CLI (`~/.codex/hooks.json`). Hooks you already have are kept; panemog only replaces its own entries, so running it twice is safe. Before writing, it copies the existing Claude and agy files to `settings.json.bak-panemog` and `hooks.json.bak-panemog`. `CLAUDE_CONFIG_DIR`, `GEMINI_CONFIG_DIR`, and `CODEX_HOME` are honored if set.
- `mog install` also writes a small managed skill file to `~/.agents/skills/panemog/SKILL.md`. It never overwrites a `SKILL.md` there that panemog didn't write.
- `mog install --only claude` (or `agy`, `codex`) limits it to one CLI.
- The hooks do nothing outside panemog: they only act when `ZELLIJ_PANE_ID` is set, so your agents behave normally in a plain terminal.

## Usage

```sh
# Launch (or re-attach to) the default grid, or spin up an extra parallel grid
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
mog mouse status       # inspect hover-to-focus and Wispr Flow dictation auto-Enter
mog mouse on           # turn both on (off by default; hover-on / wispr-on / off also work)

# Preview the fullscreen animated PANEMOG intro splash (plays on new sessions by default)
mog splash
mog --no-splash        # skip intro splash on launch

# Print zsh autocompletion script (installed automatically by ./install.sh)
mog completion zsh

# Preview the generated Zellij KDL layout without launching
mog --dry-run
```

## What each feature does

- **Grid and `mog balance`.** The default grid comes from the agents `mog init` found on your machine, or pass any NxM layout with `--agents` and `--cols`. Run `mog balance` any time to fix chopped layouts and snap open panes into clean rows (`4 -> 2+2`, `5 -> 2+3`, `6 -> 3+3`) without killing running agents.
- **Native terminal colors.** Keeps your regular terminal color scheme untouched by default (`pane_tint = false`) so your chat stays readable, using clean header badges (`🔵` AGY, `🟠` Claude, `🟢` Codex, or ASCII `[AGY]`/`[CC]`/`[CDX]`). Subtle opt-in background tinting is still there via `pane_tint = true` or `mog --tint`.
- **Light-mode attention flashes.** Unfocused `waiting` panes flip to warm light mode (`#F5F1E6` / `#16181D`) and flash `🔴 WAIT !`. Unfocused `done` panes flip to cool light mode (`#EBF2F7`) and flash `🟡 READY ·`. The instant you focus or reply, the pane snaps straight back to dark mode. No more realizing an agent sat blocked for ten minutes while you were coping in another tab.
- **Floating mission control.** `Alt+Shift` Zellij shortcuts launch floating popups straight over running agents: `mog focus` / `mog zoom` (fuzzy jump plus fullscreen toggle), `mog inbox` (attention queue with `[y]`/`[n]`/`[c]` quick replies), `mog top` (single-key command deck: `z` zoom, `p` peek, `c` clear, `x` close, `i` inbox, `b` balance), `mog peek` / `mog digest` (clean scrollback tail), and `mog close` (safe cleanup plus auto-balance).
- **Per-pane Git worktrees and hot-swaps.** Automatic `[branch*]` title badges for worktree panes (`show_git_branch = "worktree"`), one-command isolated Git worktrees (`mog wt <branch>` / `mog add -w <branch>` and `mog wt clean`), `mog clone` / `mog swap` (swap a mid agent out in-place while keeping `cwd`), and `mog history` activity sprint replay.
- **Audio alerts, hover-focus, Wispr Flow auto-Enter, and right-click `/clear`.** Cooldown-gated macOS sound and spoken alerts (`[alerts]`, DND-aware via `mog alert`). Hover-to-focus and Wispr Flow dictation auto-Enter are off by default; `mog mouse on` turns them on for the current session name, and `hover_focus = true` / `wispr_auto_enter = true` under `[mouse]` turns them on everywhere. WezTerm right-click `/clear` (`mog setup-wezterm` maps right-clicking any agent pane straight to `/clear` + Enter via `mog clear-at`).
- **Full `agy` / `claude` / `codex` parity plus `Ctrl+Z` job control.** Lifecycle hooks for all three CLIs, interactive `zsh` job control (`Ctrl+Z`, `jobs`, `fg`), workspace presets (`mog preset`), `mog setup-zellij`, and `mog doctor --fix`.
- **Clean `/clear` resets.** Running `/clear` (or `/new` in `agy`/`codex`) resets the pane title to `○ new session` with a hollow circle instead of the colored agent dot, so you know immediately which slots are free.
- **Live 1-3 word pane titles.** Summarized in a detached background worker without adding turn latency. Every pane tells you what it is working on instead of six NPC tabs all named "claude". See [Privacy and network use](#privacy-and-network-use) for where your prompt text goes to make them.
- **Summarizer fallback chain.** OpenRouter, Vercel AI Gateway, OpenAI, Anthropic, `claude -p --model haiku`, custom OpenAI-compatible local or hosted endpoints, or an offline keyword heuristic for full sigma air-gapped mode.
- **Zero third-party Python deps.** Pure Python 3.11+ standard library only. No telemetry.
- **Eye-gaze focus (`mog eye focus`).** Look at a pane and it takes focus. Runs UniGaze, a ViT gaze model from WACV 2026, entirely on your Mac at ~13 ms a frame. Opt-in, downloaded on first use, and your camera feed never leaves the machine. Details below.

## Divergence (3D branch explorer)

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

## Eye gaze (look at a pane, it takes focus)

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

## Configuration (`~/.config/panemog/config.toml`)

Run `mog init` to generate `~/.config/panemog/config.toml`. Highlights:

- **`[grid]`**: customize `session`, `rows` (any 2D array of agent names), `frame_style` (`"full"`, `"titles"`, `"none"`), `badge_style` (`"emoji"`, `"ascii"`, `"none"`), `show_git_branch` (`"worktree"`, `"always"`, `"off"`), `pane_tint` (`false` by default to keep your terminal theme), `splash` (`"new_session"`, `"first_run"`, `"always"`, or `"off"`), `splash_duration`, and `shell_on_exit`.
- **`[status]`**: configure `working_glyph`, `idle_glyph`, `waiting_glyph`, `fresh_glyph` (`○`), `fresh_title` (`new session`), `stall_seconds` (`300`), `stall_glyph` (`⏳`), `notify_on_waiting_seconds`, `attention_style` (`"light"`, `"pulse"`, `"amber"`, or `"none"`), `attention_bg` / `attention_fg`, `ready_bg` / `ready_fg`, `flash_on_waiting`, `flash_on_done`, `flash_interval`, and `flash_max_seconds`.
- **`[alerts]`**: configure `sound_enabled`, `waiting_sound` (`"Glass"`), `done_sound` (`"Pop"`), `speak_enabled`, `speak_voice`, `speak_rate`, `cooldown_seconds` (`15`), `only_when_unfocused`, and `respect_dnd`.
- **`[sound]`**: maximalist Atari 2600 SFX bank (`enabled = false`, `volume = 0.65`, `respect_dnd = true`; toggle cleanly with `mog sound on|off` or `Alt+Shift+s`).
- **`[queue]`**: `settle_seconds` (`2.5`) settle wait before auto-dispatching queued prompts.
- **`[snapshots]`**: `auto_interval_seconds` (`60`) periodic checkpoint interval for `mog restore`.
- **`[mouse]`**: configure `hover_focus` (`false`), `hover_dwell_ms` (`120`), `wispr_auto_enter` (`false`), `wispr_enter_delay_ms` (`200`), `middle_click_zoom` (`true`), `shift_right_click_clone` (`true`), `wispr_app_bundle`, and `wispr_db_path`.
- **`[presets.<name>]`**: saved via `mog preset save <name>` (`session`, `rows`, `slot_cwds`) and launched via `mog --preset <name>`.
- **`[summarizer]`**: reorder `providers` (`openrouter`, `ai_gateway`, `openai`, `anthropic`, `claude_cli`, `custom`, `heuristic`), tune `max_words` / `max_chars`, or point `custom_base_url` + `custom_model` at a local vLLM, Ollama, or LM Studio server. See [Privacy and network use](#privacy-and-network-use).
- **`[agents.<name>]`**: override `command`, `args` (for example `args = ["--dangerously-skip-permissions"]`), `emoji`, `ascii_badge`, `idle_bg`, `working_bg`, and `fg`, or add your own custom agent sections.

## Privacy and network use

Panemog has no telemetry, no account, and no server of its own. Pane titles use local keywords by default. Existing provider lists stay in effect.

### Optional model titles

When you submit a prompt in a Claude Code, Codex, or agy pane, the hook may start a background worker (`mog _worker`) that asks a model for a 1-3 word title. The worker tries the providers in `[summarizer] providers` in order and stops at the first one that answers. Older configs may still use this order:

1. `openrouter`, if `OPENROUTER_API_KEY` is set (model `google/gemini-2.5-flash-lite`)
2. `ai_gateway` (Vercel AI Gateway), if `AI_GATEWAY_API_KEY` is set (`anthropic/claude-haiku-4.5`)
3. `openai`, if `OPENAI_API_KEY` is set (`gpt-4o-mini`)
4. `anthropic`, if `ANTHROPIC_API_KEY` is set (`claude-haiku-4-5`)
5. `claude_cli`: if a `claude` binary is installed, it runs `claude -p --model haiku` with your own Claude login, no tools, no MCP, and no saved session
6. `heuristic`: picks keywords out of the prompt locally, no network

If a provider fails or times out, the worker moves on to the next one. With that order, a machine that has Claude Code installed and none of those keys set sends titles through `claude -p`. A `custom` provider (any OpenAI-compatible URL, such as a local Ollama or vLLM server) is available but absent from this list.

What the request contains:

- **First title for a session:** a short instruction, the name of the current folder (only its last path part, like `payments`, not the full path), and the first 1,000 characters of your prompt.
- **Later prompts:** the current title, up to 4 of your earlier prompts in that pane (the first 300 characters of each), and the first 1,000 characters of the newest prompt. The model answers `KEEP` or a new title. The folder name is not sent here.

Not every prompt triggers a call. The hook skips slash commands and prompts under 4 characters (15 once a title exists). While a title worker is still running for a pane, new prompts in that pane don't start another for up to 45 seconds. A pinned title (`mog rename`) stops title calls for that pane entirely. The summarizer never reads agent output, files, or diffs, so those only go out if you paste them into a prompt. The code is in `src/panemog/summarizer.py` and the `job` built in `src/panemog/hooks.py` and `src/panemog/codex_hooks.py`.

### Fully offline titles

In `~/.config/panemog/config.toml`, change `providers` in the existing `[summarizer]` section (don't add a second `[summarizer]` section, TOML rejects duplicates):

```toml
[summarizer]
providers = ["heuristic"]
```

With only `heuristic` listed, the worker never opens a network connection or starts a subprocess. Titles come from keywords in your first prompt and stay put after that. To keep model-quality titles without a cloud provider, use `providers = ["custom", "heuristic"]` with `custom_base_url` and `custom_model` pointed at a local server.

### Other network use, all opt-in

- `mog eye setup` (or the first `mog eye focus`) asks before downloading the UniGaze weights from Hugging Face and the MediaPipe face model from Google's model storage, and installs Python packages (`mediapipe`, `onnxruntime`, `onnx`, `opencv-python-headless`, `numpy`) into a separate venv with `uv`. Camera frames stay on your machine.
- `mog serve` runs a token-protected web UI on localhost, or on your Tailscale network with `--tailscale`.
- `mog onboard --heal` sends a setup-repair prompt to the agent CLI you pick, which talks to its own provider like any other prompt you give it.

## How it works

1. `mog` generates a Zellij KDL layout and starts a named session where each pane runs `mog _pane`.
2. `_pane` sets the initial title and tint, launches your agent CLI as a real foreground `zsh` job (supporting `Ctrl+Z`, `jobs`, `fg`), and resets pane color and title when the agent exits.
3. Lifecycle hooks (`SessionStart`, `PreInvocation`/`UserPromptSubmit`, `PermissionRequest`, `Notification`, `PostToolUse`, `Stop`, `SessionEnd`) for `agy`, `claude`, and `codex` only activate when `ZELLIJ_PANE_ID` is present, leaving normal non-Zellij terminals untouched.
4. On new or shifted prompts, the hook spawns a detached `mog _worker` that picks a 1-3 word lowercase task label and updates the pane title and color via `zellij action`.

## Uninstall

Remove the hooks first, from any install method. This strips only panemog's entries from the Claude Code, Codex, and agy settings and leaves your other hooks alone. It also removes the managed skill file.

```sh
mog uninstall                 # or: mog uninstall --only claude
```

Then remove the program:

```sh
brew uninstall panemog                    # Homebrew
~/github/panemog/install.sh --uninstall   # install.sh (also runs mog uninstall and removes the zsh completion)
uv tool uninstall panemog                 # uv
nix profile list                          # Nix: find the panemog entry, then `nix profile remove` it
```

`~/.config/panemog/config.toml` and the `.bak-panemog` backups are left in place; delete them by hand if you want them gone.
