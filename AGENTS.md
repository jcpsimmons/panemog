# Panemog agent rules

Read `README.md` first. These rules sit on top of it.

## Show, don't tell

This is a core tenet of the project. When a command has something to say, draw it: motion while it works, shape, color and position for state, one symbol for a caveat. Use words only for what a picture can't carry, such as an error and its fix. Prefer changing the pane the user is looking at over printing a message about another one. Scripts and pipes still get plain text or `--json`.

## Project basics

- Short CLI command is `mog`; package name, module (`src/panemog`), repo (`jcpsimmons/panemog`), alias (`panemog`), and Homebrew formula (`jcpsimmons/tap/panemog`) are `panemog`.
- Default branch is `master`. Commit completed, verified edits locally without asking (stage only files you changed). Do not `git push` unless asked.
- Lint: `uvx ruff check --select F --ignore F841 src tests`.
- Tests: `env -u ZELLIJ -u ZELLIJ_SESSION_NAME -u ZELLIJ_PANE_ID PANEMOG_STATE_DIR="$(mktemp -d)" PYTHONPATH=src python3 -m unittest discover -s tests` (pytest gets a temp state dir from `tests/conftest.py`; never run tests against the real `~/.cache/panemog`, it prunes live pane state).
- Site lives in `site/` and deploys to `https://panemog.pdl.wtf` via `vercel deploy --prod`. Docs live under `site/docs/` and are generated (see "Docs site" below).
- Homebrew formula lives in `~/github/homebrew-tap/panemog.rb`.

## Docs site: update it in the same change, every time

The docs at `https://panemog.pdl.wtf/docs/` are generated from `docs/pages/*.md` and the live argparse tree. They must never fall behind the code. Read `docs/AUTHORING.md` before touching them.

- Any change to a command, flag, default, hotkey, config key, or user-visible behavior updates the owning page in `docs/pages/` in the same commit. No follow-ups, no "docs later".
- New public subcommand: add it to exactly one page's `commands:` front matter, and add a `## \`mog <cmd>\`` section with `{{help <cmd>}}`.
- Then run `python3 scripts/build_docs.py` and commit the regenerated `site/docs/` with the code. Never hand-edit `site/docs/*.html`.
- `python3 scripts/build_docs.py --check` runs in CI and in `tests/test_docs_site.py`; a red docs check is a failing build, same as a test.
- After shipping docs changes, deploy the site (`vercel deploy --prod` from `site/`) only when asked or when the task is a release.

## Zero third-party Python deps

`src/panemog` uses Python 3.11+ standard library only (`dependencies = []` in `pyproject.toml`). Never add runtime PyPI dependencies. Keep hot paths (`entry.py`, `hooks.py`, `codex_hooks.py`) fast and free of heavy imports.

## Vocabulary (README, site copy, CLI subcommands, and X media)

Whenever editing `README.md`, `site/` copy (`index.html`, `play.html`, `site.js`, `og.png`), CLI help/verdict copy (`cli_parser.py`, `completion.py`, `scores.py`, `cartridge.py`, `doctor.py`, `race.py`), or X posts about Panemog, use this exact vocabulary. The voice is deadpan terminal-engineering precision colliding with modestly offensive looksmaxxing and internet-slang humor aimed at mid single-tab setups, bloated Electron wrappers, glowie telemetry, and chopped layouts. Keep CLI facts, flags, and mechanics honest; let the terminology carry the punch.

### Core status and looks terms

- **Chad** / **Gigachad**: peak terminal setup, 6-up grid firing cleanly with live titles and instant attention jumps.
- **Sigma**: lone-wolf operator running stock CLIs in pure Zellij + stdlib Python, or offline heuristic mode with zero cloud dependencies.
- **Looksmaxxing** / **Panemaxxing** / **Agentmaxxing** / **-maxxing**: optimizing your terminal aesthetic, grid layout, and parallel agent throughput (`pane_tint = false`, crisp headers, worktree isolation, sound cues).
- **SMV** ("Session Market Value"): your terminal setup's operational desirability, output throughput, and flex-card score (`mog fun cart`, `mog fun scores`).
- **Frame** / **holding frame**: keeping layout geometry intact and focus locked on what matters instead of Alt-Tabbing in chaos.
- **Mid**: average single-pane or unorganized workflow, or an underperforming agent contestant you hot-swap out with `mog swap`.

### Truth and culture terms

- **Redpilled**: waking up to the fact that running six stock CLIs in Zellij beats bloated Electron IDEs.
- **Blackpilled**: losing hope while hunting through six identical "claude" tabs for the one stuck on a `y/n` prompt.
- **Whitepilled**: watching `mog next` snap you straight to the waiting pane and `mog balance` fix a broken grid in one keystroke.
- **NPC**: generic identical tabs named "claude" repeating nothing useful, or stock setups with zero task awareness.
- **Normie**: regular terminal user still Alt-Tabbing between windows without pane titles or hooks.
- **Cringe**: trying too hard with heavy Electron wrappers, fake multi-agent UIs, or unreadable neon clutter.
- **Woke** / **Wokescold**: bloated wrappers or nagging guardrails that get in the way of shipping code.
- **Cope** / **Seethe**: defending a messy six-tab workflow instead of installing a real multiplexer grid.

### Put-downs and status checks

- **Chopped**: broken pane splits and uneven row geometry before running `mog balance` (e.g., `slightly chopped` in `mog doctor`).
- **Unc**: out-of-touch legacy workflow (manual window switching, hunting for stuck prompts by hand).
- **Larping**: pretending to run six agents in parallel while five of them sit idle or blocked on permissions.
- **Cooked** / **It's over**: a stalled agent, broken hook setup, or session sitting blocked on a prompt for ten minutes (`fail_n > 0` in `mog doctor`).
- **Aura** / **Aura farming**: clean visual flex from the ponysay splash, Atari 2600 SFX, Teletext 3D Divergence tree, CyberPet overlay, or cartridge flex card (`mog fun`).
- **Gooning**: obsessing over panes, prompt chains, or terminal eye-tracking calibration.
- **Ratioed**: one contestant in `mog race` passing tests and out-diffing another cleanly (`mog race judge`).
- **Glowie**: cloud telemetry, tracking, or account-gated bloatware (`zero glowie telemetry`, `zero glowie deps`).
- **High IQ** / **Low IQ**: sharp keyboard/CLI automation (`mog next`, `mog relay`, `mog queue`) vs. wasting minutes clicking through tabs.

### Arcade ranks

- `src/panemog/scores.py` (`RANK_THRESHOLDS`): `COOKED NORMIE` (0), `MID OPERATOR` (1M), `REDPILLED CODER` (10M), `PANEMAXXED CHAD` (100M), `SIGMA WARLORD` (500M), `GIGACHAD OVERLORD` (1B).
- `src/panemog/cartridge.py` (`_rank_for_score`): `COOKED` (0), `NORMIE` (1+), `MID` (2,500+), `CHAD` (10,000+), `SIGMA` (25,000+), `OVERLORD` (50,000+), `GIGACHAD` (100,000+).

### Avoid

- Aim humor at terminal setups, bloated IDE wrappers, chopped layouts, telemetry, and agent-herding culture; skip slurs targeting protected groups (`foid`, `dilate`, `schizo`, or gendered/sexual demeaning slurs).
- Keep prose aligned with `dr-j-voice` and `unslop`: straight quotes only, no em dashes or en dashes, sentence case headings, and zero AI filler.
