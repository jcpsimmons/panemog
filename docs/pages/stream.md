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
- **Repo path and branch** are dropped from pane headers, and the web cockpit and `mog peek` use the same masking (`mog cart --redact` does it for the flex card).
- **Terminal output** goes through a live PTY filter that masks Bearer tokens, `Authorization` headers, URL credentials, `sk-`, `ghp_`, `xox` and similar API keys, JWTs, private key blocks, emails, `/Users/...` and `/home/...` paths, Tailscale hostnames and your machine's hostname. Masks keep the original width so layouts do not shift.
- **Extra terms** you list under `[redact] terms = ["acme", "project-x"]` are masked too (4 characters or more).
- **Spoken alerts** are suppressed, and `--remote-control` is stripped from agent commands.
- **Flashes and notifications** stay masked: WAIT/READY frames, the header restored after a click or zoom, the macOS waiting notification, and new worktree, fork, restored and template panes all use the slot label.

> Not masked yet: the pickers and dashboards you open yourself, `mog top`, `mog inbox`, `mog focus`, `mog next`, `mog diff` and the `mog close` chooser, still show real task titles. Keep them off screen while you are live, or open them in a window you do not share.

The live output filter wraps each agent as the pane starts, so launch with `mog --redact launch` (or `--stream`) when you know you are going live. Panes started that way follow the toggle both ways without a restart; panes started without it get masked titles and headers but their output is not filtered.

Bound to **Alt+Shift+R** by `mog setup-zellij`, which runs `mog redact toggle`.

```sh
mog redact on
mog redact status --json
mog redact toggle --global
mog --redact launch
```

{{help redact}}
