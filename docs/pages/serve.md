---
title: Web cockpit
nav: Web cockpit
order: 130
summary: A small token-authed web UI and JSON API for the grid, bound to localhost by default, for watching and nudging agents from a phone or another machine.
commands: serve
---

`mog serve` starts a companion web cockpit for the live session: a page of pane cards with status, title, age and a tail of each pane, plus buttons to focus, `/clear`, answer `y` or `n`, or send a prompt. It is plain stdlib `http.server`, no dependencies, and it reads the same pane state the rest of panemog uses.

{{commands}}

## `mog serve`

Serves the session named by `-s`, `$ZELLIJ_SESSION_NAME` or `[grid] session`. Defaults: bind `127.0.0.1`, port `8765`, a random bearer token generated at startup, snapshots pushed every `--interval 1.0` seconds, and `--lines 20` of scrollback per pane. The startup line prints the URL with the token in it.

Binding and auth:

- The default is loopback only. `--host` changes the address, so passing something other than `127.0.0.1` exposes the cockpit to that network and the token is then the only guard.
- `--tailscale` binds to this machine's Tailscale IPv4 address instead, and falls back to `127.0.0.1` with a warning when none is found.
- The token is accepted as `Authorization: Bearer <token>`, as `?token=` in the URL, or from the cookie the page sets when you open the tokened URL. `--token` pins your own, and `--no-auth` removes it (not recommended outside localhost).
- Privacy mode carries over: with `mog redact on`, titles become slot labels and paths and prompts are dropped. Pane tails go through the stream text filter, which masks secrets, paths and your `[redact] terms` but not other text (see [Stream privacy](/docs/stream)).

Endpoints:

| Route | Auth | What it does |
| --- | --- | --- |
| `GET /` | token in URL | The web UI |
| `GET /healthz` | none | `{"ok": true}` |
| `GET /api/state` | yes | JSON snapshot: `session`, `redacted`, `sound_enabled`, `counts`, `panes` |
| `GET /api/events` | yes | Server-sent events with the same snapshots |
| `POST /api/action` | yes | `{"action": "balance"}`, `redact_toggle` or `sound_toggle` |
| `POST /api/pane/<id>/send` | yes | `{"text": "...", "enter": true}` |
| `POST /api/pane/<id>/clear` | yes | Sends `/clear` |
| `POST /api/pane/<id>/focus` | yes | Focuses the pane |

JSON request bodies are capped at 64 KB.

```sh
mog serve                              # 127.0.0.1:8765, random token
mog serve --port 9000 --token mytoken
mog serve --tailscale                  # Tailscale IPv4 only
mog serve --dry-run --json             # print the URL and settings, serve nothing
```

{{help serve}}
