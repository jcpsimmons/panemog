---
title: Stream privacy
nav: Stream privacy
order: 120
summary: One toggle masks pane titles, repo paths, branches, keys, emails and hostnames so you can screen share a grid without doxxing yourself.
commands: redact
---

Six agent panes on a livestream means six chances to flash a client repo name, an API key or your home directory. Privacy mode swaps every title for a generic slot label and scrubs terminal output as it is drawn.

{{commands}}

## `mog redact`

Toggles privacy mode for the current Zellij session. Actions: `on`, `off`, `toggle` and `status` (the default). `--global` applies it across all sessions. The state lives in `redact.json` in the panemog state dir, and `PANEMOG_REDACT=1` or `0` overrides it for a single process.

Turning it on refreshes every tracked pane right away. What gets masked:

- **Pane titles** become `slot N · agent`, for example `slot 3 · codex`. The real task title is never used.
- **Repo path and branch** are dropped from pane headers and from panemog's own views (see below). `mog cart --redact` does the same for the flex card.
- **Terminal output** goes through a live PTY filter that masks Bearer tokens, `Authorization` headers, URL credentials, `sk-`, `ghp_`, `xox` and similar API keys, JWTs, private key blocks, emails, `/Users/...` and `/home/...` paths, Tailscale hostnames and your machine's hostname. Masks keep the original width so layouts do not shift.
- **Extra terms** you list under `[redact] terms = ["acme", "project-x"]` are masked too (4 characters or more).
- **Spoken alerts** are suppressed, and `--remote-control` is stripped from agent commands.
- **Flashes and notifications** stay masked: WAIT/READY frames, the header restored after a click or zoom, the macOS waiting notification, and new worktree, fork, restored and template panes all use the slot label.

### What panemog's own views show

Every view panemog draws checks privacy mode each time it redraws, so turning it on takes effect without restarting an open `mog top`, `mog inbox`, `mog focus` or `mog diff`. While it is on:

- **Still shown:** pane number, slot label (`slot N · agent`), agent, status, age, context meter and counts.
- **Hidden:** task titles, folder and repo names, branches and prompt text.
- **`mog top`, `mog status` and `mog inbox`** replace screen previews and prompts with `hidden in stream mode`.
- **`mog focus`, `mog zoom`, `mog next` and `mog close`** list slot labels. Typing a real title or folder still finds the pane, but the query is shown as `***` and never echoed back.
- **`mog diff`** shows only counts per pane (files, `+` and `-` lines) and a note to run `mog redact off`. File names, branches and the patch view stay hidden. Ship, focus and worktree clean keys still act on the real pane.
- **`mog peek`, `mog digest` and the web cockpit** show the slot label, but their pane output only goes through the text filter above. It masks secrets, paths, hostnames and your `[redact] terms`, not arbitrary text, so a client name on screen shows unless you add it to `terms`.

- **Commands that print pane details** follow the same rules: `mog send`, `queue`, `relay`, `blast`, `rename`, `context`, `history`, `race`, `wt`, `add`, `clone`, `swap`, `preset`, `template`, `save`, `restore` and the `mog diverge` views. Prompt, message and relay text shows as `hidden in stream mode`. Dry runs print a summary line instead of the command or layout, since those name folders. `mog wt list` prints a count instead of branches and paths.
- **CyberPet** quips, city labels and alert badges stop naming panes or repos. Diverge nodes show as `A · claude` with questions, prompts and snippets hidden.
- **Not covered:** error text passed through from git or Zellij, the config file path, preset and template names you typed yourself, and `mog --dry-run` launch layouts.

Actions always use the real values underneath: focusing, closing, quick replies and sends reach the right pane.

`--json` output follows the same rules as the screen, because a script's output usually ends up on screen too. Masked fields keep their keys (empty strings, empty lists or the slot label), and the payload gets `"redacted": true`. With privacy mode off, JSON output is unchanged. If a script needs real values while you are live, run it with `PANEMOG_REDACT=0`.

The live output filter wraps each agent as the pane starts, so launch with `mog --redact launch` (or `--stream`) when you know you are going live. Panes started that way follow the toggle both ways without a restart; panes started without it get masked titles and headers but their output is not filtered.

Bound to **Alt+Shift+R** by `mog setup-zellij`, which runs `mog redact toggle`.

```sh
mog redact on
mog redact status --json
mog redact toggle --global
mog --redact launch
```

{{help redact}}
