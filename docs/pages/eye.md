---
title: Eye gaze
nav: Eye gaze
order: 110
summary: Experimental. Your webcam picks the pane: look at an agent and it takes focus, and dictation follows your gaze.
commands: eye
---

Most webcam eye tracking is a mid CNN squinting at your pupils. `mog eye` runs UniGaze, a ViT gaze model, locally through ONNX and CoreML, intersects the gaze ray with your real screen, and focuses whichever pane you are looking at. It runs as its own background daemon, does not need CyberPet, and the video never leaves your machine. macOS only, and marked experimental.

The model weights are not bundled. The first time you turn it on, panemog shows the download size, the sources and the licence, and asks. The UniGaze weights are licensed for non-commercial use only.

{{commands}}

## `mog eye`

One command with subcommands. The ones you will use:

- `mog eye setup`: one-time install into its own venv. Shows the size and licence first and asks. Add `-y` to accept without the prompt.
- `mog eye focus`: look-to-focus. Offers setup the first time. Calibration is about 30 seconds.
- `mog eye eyes` and `mog eye follow`: the CyberPet's eyes, or the whole pet, follow your gaze.
- `mog eye voice on`: the pane you look at gets dictation (**Cmd+Shift+M**). It targets Claude Code and Antigravity. Closing your eyes for about 0.6 seconds, or saying "send it", submits.
- `mog eye model unigaze_h14`: switch model. The choices are `unigaze_b16` (default), `unigaze_l16` and `unigaze_h14`. Switching resets calibration.
- `mog eye status`, `cameras`, `tracks`, `export`, `calibrate`, `off`.

Hotkeys while it is running: **Cmd+R** recalibrates, **Cmd+E** stops. Zellij gets **Alt+Shift+E** (`mog eye off`) and **Alt+Shift+C** (recalibrate, only when tracking is active). `mog pet eye ...` is kept as an alias.

Sessions are recorded as eye tracks by default (`--no-rec` turns it off). `mog eye tracks` lists them and `mog eye export --format json|csv|svg|blender|ae|all` writes them out.

```sh
mog eye setup
mog eye focus
mog eye voice on
mog eye model unigaze_l16
mog eye status --json
mog eye off
```

{{help eye}}
