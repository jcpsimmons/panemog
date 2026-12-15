---
title: Sound and alerts
nav: Sound and alerts
order: 100
summary: Cooldown-gated, focus-aware macOS sounds and spoken alerts when a pane needs you, plus a maximalist Atari 2600 sound bank.
commands: alert sound
---

Two separate systems share this page. `mog alert` is the practical one: when a pane goes `WAIT` or finishes, panemog plays a macOS system sound and can speak the pane title. `mog sound` is the aura one: 24 synthesized Atari 2600 cues for hover, balance, close, boot and the 6-up overdrive. Both are macOS only (they shell out to `afplay` and `say`), both respect Do Not Disturb, and both are off by default. The GIFs on this page are silent.

{{commands}}

## `mog alert`

Inspects or tests focus-aware alerts. The alerts themselves fire from the attention flasher, once per WAIT or READY event, so there is nothing to run: set `[alerts]` in `config.toml` and the grid does the rest.

An alert is skipped when any of these is true:

- Both `sound_enabled` and `speak_enabled` are off (the defaults).
- The pane is focused and `only_when_unfocused` is on (the default).
- macOS Do Not Disturb is active and `respect_dnd` is on (the default).
- The same pane and mode alerted less than `cooldown_seconds` ago (default 15).
- Spoken alerts only: privacy mode is on (see [Stream privacy](/docs/stream)), so pane titles never get read aloud.

```toml
[alerts]
sound_enabled = true
waiting_sound = "Glass"     # system sound name or a path to an .aiff/.caf/.wav
done_sound = "Pop"
speak_enabled = true
speak_voice = "Samantha"    # empty means the system voice
speak_rate = 200
cooldown_seconds = 15
only_when_unfocused = true
respect_dnd = true
```

Sound names resolve against `/System/Library/Sounds`. Spoken text is the pane title followed by `waiting` or `ready`, falling back to the agent name when the pane has no title yet.

`mog alert status` is read only. `mog alert test` plays what you configured right now (`--sound`, `--speak`, `--mode waiting|done`), so run it when you want to hear it.

```sh
mog alert status
mog alert status --json
mog alert test --mode done --sound
mog alert test --speak
```

{{help alert}}

{{help alert status}}

{{help alert test}}

## `mog sound`

Turns the Atari 2600 sound bank on or off and previews cues. The bank is 24 base cues plus 69 variants synthesized from the Atari SF2 samples: hover pentatonic notes per slot (`hover_1` to `hover_6`), per-agent done cues, `ack_combo_1` to `ack_combo_4`, `balance_snap`, `pane_add`, `pane_close`, `popup_open`, `waiting_boss`, `boot_fanfare`, `overdrive_6up` and more.

State is a sentinel file in the panemog state dir, so the toggle is instant and survives restarts. Precedence is the `PANEMOG_SOUND` environment variable (`1` or `0`), then the sentinel, then `enabled` under `[sound]` in `config.toml`. Cues are skipped while Do Not Disturb is active unless you set `respect_dnd = false` there.

Bound to **Alt+Shift+S** by `mog setup-zellij`, which runs `mog sound toggle`.

```sh
mog sound on
mog sound status
mog sound test overdrive_6up
mog sound test hover_3 --volume 0.5
mog sound test ack_combo --combo 3
```

`mog sound test` always plays, even with the bank off, and exits non-zero when the cue name is unknown.

{{help sound}}
