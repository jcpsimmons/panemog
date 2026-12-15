---
title: Fun
nav: Fun
order: 140
summary: Aura farming for your terminal: CyberPet, an ambient synth loop, the arcade cabinet, a konami tunnel and a cartridge flex card.
commands: fun scores pet vibe konami cart
---

None of this is load bearing, all of it is real code. `mog fun` lists the toys, and each also runs as `mog <toy>`. Pet and vibe are daemons that touch your screen and speakers, so they ship off. Scores, konami and cart are one-shot commands.

{{commands}}

## `mog fun`

Prints the list of toys and passes everything after the toy name straight through, so `mog fun scores --today` and `mog scores --today` are the same command.

{{help fun}}

## `mog scores`

The arcade cabinet and terminal SMV leaderboard. One raw token is one point: panemog scans your local Claude, Codex and Agy logs for the last `--days` (default 30), keeps a per-day total and a lifetime total, and ranks you on a ladder:

| Rank | Points |
| --- | --- |
| COOKED NORMIE | 0 |
| MID OPERATOR | 1M |
| REDPILLED CODER | 10M |
| PANEMAXXED CHAD | 100M |
| SIGMA WARLORD | 500M |
| GIGACHAD OVERLORD | 1B |

The board also carries per-day counters for prompts, dones, acks, wins, overdrives and clears, and on a short board it fills in three classic 1983 CPU rivals (`--no-rivals` hides them). Initials come from `[retro] arcade_initials`, then `$USER`; set them with `--initials ABC`.

```sh
mog scores                 # syncs token logs, then shows the cabinet
mog scores --today
mog scores --initials JCS
mog scores --no-sync --json
mog scores reset --yes
```

{{help scores}}

## `mog pet`

CyberPet is a click-through pixel mascot overlay that dashes to the pane that needs you, naps when everything is calm, and has 64 animations and a corpus of quips. The overlay is a small native macOS program that panemog compiles on first use. From the CLI, `once` picks a target from live pane states and prints the mood and an ASCII pet, and `tricks` lists the animations.

Actions: `on`, `off`, `toggle`, `status`, `once`, `tricks`, `trick <name>`, `feed`, `play`, `say`, `quip`, `talk`, `pat`, `skin`, `mood`, `name`, `journal`, `game` and `eye`. `mog pet game missile` (or `breakout`) turns the overlay into an arcade game, and **Alt+Shift+G** toggles it. `mog pet eye ...` is an alias of [`mog eye`](/docs/eye).

```sh
mog pet on
mog pet trick random
mog pet quip
mog pet name BIGMOG
mog pet game missile
mog pet off
```

{{help pet}}

## `mog vibe`

An ambient Synthworld loop played through `afplay`. In `auto` mode it plays the chill track, and swells to the hyper track when 4 or more panes are working (`--threshold` changes the number). `chill` and `hyper` pin a track, `on` and `off` start and stop the daemon, and volume defaults to 0.20 (`--volume`). It respects Do Not Disturb.

```sh
mog vibe on
mog vibe hyper
mog vibe status --json
mog vibe off
```

{{help vibe}}

## `mog konami`

A neon wireframe tunnel drawn full screen for 3.8 seconds by default (`--duration` changes it), then back to your prompt. `--static` prints one frame and exits, and `--no-color` drops the ANSI colors. The same tunnel plays inside `mog top` when you enter the konami code: up, up, down, down, left, right, left, right, B, A.

{{help konami}}

## `mog cart`

Exports a shareable Atari cartridge flex card for the live grid: session, initials, high score, rank, working, waiting and idle counts, the agent roster and your top panes. Rank here is its own ladder: COOKED (0), NORMIE (1), MID (2,500), CHAD (10,000), SIGMA (25,000), OVERLORD (50,000), GIGACHAD (100,000).

By default it writes a PNG into a `cards/` folder in the panemog state dir and prints the path. `--ansi` prints the half-block card in the terminal instead. `-o -` writes the PNG to stdout, `--open` opens it, `--initials` overrides the initials, and `--redact` masks pane titles and paths so the card is safe to post.

```sh
mog cart                      # write a PNG and print its path
mog cart --ansi
mog cart --redact -o card.png
mog cart --json
```

{{help cart}}
