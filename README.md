# panemog

Run several AI coding agents (Claude Code, Codex, Antigravity's `agy`) side by side in one terminal grid, with every pane named after its task and a flash on the one that needs you.

It's for people who already run agents in the terminal and keep losing track of which tab named "claude" is stuck on a `y/n` prompt. Panemog is a [Zellij](https://zellij.dev) layout plus hooks; your agents stay the stock CLIs.

Full docs, one page per feature plus a CLI reference generated from the code: [panemog.pdl.wtf/docs](https://panemog.pdl.wtf/docs/)

![Six agents in a 3x2 grid, each pane titled with its task; one flashes READY when it finishes and one flashes WAIT on a permission prompt](docs/media/grid.gif)

[Find the blocked agent in your browser](https://panemog.pdl.wtf/play) with one keystroke, or watch the [walkthrough on YouTube](https://youtu.be/EMe1j1Km58E).

## Install

On macOS or Linux, install at least one agent CLI first. Homebrew pulls in Zellij and Python.

```sh
brew install jcpsimmons/tap/panemog && mog setup
```

`mog setup` detects your agents, recommends a grid, installs the hooks for supported agents in it and launches Zellij. It keeps your existing config and hooks. Preview with `mog setup --dry-run` or remove Panemog's hooks with `mog uninstall`. See the [guide](docs/guide.md#install) for Nix, uv and clone installs.

## Share your grid

Run `mog share` to print a [playable layout](https://panemog.pdl.wtf/play#agents=claude:4,codex:2&cols=3). Anyone with the link can try the grid and copy its setup command. The link carries agent types and layout only. The simulator supplies fictional tasks.

## Three commands

```sh
mog            # open the grid, or re-attach to it
mog next       # jump to the pane that's waiting on you
mog balance    # snap the grid back into even rows after you open or close panes
```

When something looks cooked, `mog doctor --fix` checks Zellij, the hooks, and your config and repairs what it can.

## What you get

- **Task titles on every pane.** A background worker names each pane in 1-3 words ("stripe webhook fix") instead of six NPC tabs all called "claude".
- **Flashes when an agent needs you.** Unfocused panes flash `WAIT` on a permission prompt and `READY` when they finish, then go back to normal once you focus them.
- **Your agents, unwrapped.** Claude Code, Codex, and agy run as the real CLIs with real scrollback and `Ctrl+Z` job control, so you get their new features the day they ship. Custom CLIs work too.
- **Any grid shape.** `mog --agents claude:4,codex:2 --cols 3`, Git worktree panes with `mog wt <branch>`, and hot-swapping a mid agent with `mog swap`.
- **Tasks that route themselves.** `mog route "fix the CUDA OOM"` labels the task with a small local model and sends it where your rules say, including `claude@gpu-box` over SSH.
- **Find any chat.** `mog find cuda oom` searches every agent on every machine and resumes the one you meant.
- **Loose tabs, yoinked.** Started six chats in plain tabs? `mog yoink` moves them all into the grid with their history.
- **No runtime dependencies.** Python 3.11+ standard library only. Optional extras: look-to-focus with `mog eye`, Atari sound cues with `mog sound on`, and aura farming under `mog fun`.

## Privacy

Panemog has no telemetry or account. Titles use local keywords by default. Existing configs with explicit providers keep them. If you enable model titles, the provider can receive prompt text and the folder name. To keep titles offline, set `providers = ["heuristic"]` in the existing `[summarizer]` section of `~/.config/panemog/config.toml`.

Full details, including a local-model option, are in the [guide](docs/guide.md#privacy-and-network-use).

## More

- [Guide](docs/guide.md): every command, configuration, eye gaze, Divergence, how it works, uninstall
- [Live site and browser simulator](https://panemog.pdl.wtf)
- [Changelog](CHANGELOG.md)

The startup splash bundles a pure-Python port of [ponysay](https://github.com/jcpsimmons/ponysay-rust) with its pony art. The art and balloons are GPL-3.0-or-later and ship in `src/panemog/ponysay/assets/` with their own `COPYING`, `LICENSE`, and `CREDITS`. The rest of panemog is MIT.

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
