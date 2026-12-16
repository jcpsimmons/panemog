---
title: Share a grid
order: 25
summary: Give someone an interactive copy of your launch grid without giving them a view into your terminal.
commands: share
---

## `mog share`

Print a link to the [browser simulator](https://panemog.pdl.wtf/play). Anyone with the link can try the grid with sample tasks and copy the setup command. You decide where to post it.

```sh
mog share
mog share --agents claude:2,codex:2,agy:2 --cols 3
```

Inside Zellij the default uses tiled Panemog agents on the active tab. With no active agents it uses your configured launch rows or the automatic recommendation. To reproduce a one-off launch, pass the same `--agents` and `--cols`. Uneven rows fill the widest row first in the preview. Use `--cols` to change that width without editing your config.

The simulator accepts up to 12 panes of `claude`, `codex`, `agy`, `grok`, `cursor` and `opencode` in 1-6 columns. Cursor aliases `cursor-agent` and `agent` appear as `cursor`. Custom agent names are rejected. The URL fragment contains only those stock names in order, counts and column width. Panemog builds the link locally. Prompts, paths, command arguments, titles and session names stay out of it.

{{help share}}
