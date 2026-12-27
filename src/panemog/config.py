"""Configuration loading, defaults, agent specs, and pane title formatting."""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "grid": {
        "session": "panemog",
        "rows": [["agy", "agy", "agy"], ["claude", "claude", "claude"]],
        "frame_style": "full",
        "compact_bar": True,
        "shell_on_exit": True,
        "pane_tint": False,
        "progress_in_title": True,
        "badge_style": "emoji",
        "show_git_branch": "worktree",
        "splash": "new_session",
        "splash_duration": 1.6,
        "inject_agent_context": True,
    },
    "summarizer": {
        "providers": ["heuristic"],
        "max_words": 3,
        "max_chars": 24,
        "openrouter_model": "google/gemini-2.5-flash-lite",
        "ai_gateway_model": "anthropic/claude-haiku-4.5",
        "openai_model": "gpt-4o-mini",
        "anthropic_model": "claude-haiku-4-5",
        "custom_base_url": "",
        "custom_model": "",
        "custom_api_key_env": "",
    },
    "status": {
        "working_glyph": "●",
        "idle_glyph": "✓",
        "waiting_glyph": "!",
        "fresh_glyph": "○",
        "fresh_title": "new session",
        "stall_seconds": 300,
        "stall_glyph": "⏳",
        "notify_on_waiting_seconds": 0,
        "flash_on_waiting": True,
        "flash_on_done": True,
        "flash_interval": 0.7,
        "flash_max_seconds": 0,
        "attention_style": "light",
        "attention_bg": "#F5F1E6",
        "attention_fg": "#16181D",
        "ready_bg": "#EBF2F7",
        "ready_fg": "#16181D",
        "attention_on_done": True,
        "attention_on_focused": False,
        "attention_clear_on_focus": True,
        "waiting_bg": "#241C08",
        "waiting_fg": "",
    },
    "alerts": {
        "sound_enabled": False,
        "waiting_sound": "Glass",
        "done_sound": "Pop",
        "speak_enabled": False,
        "speak_voice": "",
        "speak_rate": 200,
        "cooldown_seconds": 15,
        "only_when_unfocused": True,
        "respect_dnd": True,
    },
    "sound": {
        "enabled": False,
        "volume": 0.65,
        "respect_dnd": True,
        "hover_ticks": True,
    },
    "queue": {
        "settle_seconds": 2.5,
    },
    "router": {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "",
        "api_key_env": "",
        "timeout_seconds": 20,
        "disable_thinking": True,
        "start_command": [],
        "start_timeout_seconds": 20,
        "fallback": [],
        "plan_limit_percent": 95,
        "auto_send": False,
        "reuse": "fresh",
        "labels": {},
        "rules": [],
    },
    "machines": {},
    "find": {
        "background": True,
        "interval_minutes": 5,
    },
    "snapshots": {
        "auto_interval_seconds": 60,
    },
    "retro": {
        "crt_clear": True,
        "glitch_titles": True,
        "streak_banners": True,
        "pet_enabled": False,
        "vibe_volume": 0.20,
        "vibe_threshold": 4,
        "arcade_initials": "",
    },
    "mouse": {
        "hover_focus": False,
        "hover_dwell_ms": 120,
        "wispr_auto_enter": False,
        "wispr_enter_delay_ms": 200,
        "wispr_app_bundle": "com.github.wez.wezterm",
        "wispr_db_path": "~/Library/Application Support/Wispr Flow/flow.sqlite",
        "middle_click_zoom": True,
        "shift_right_click_clone": True,
        "drag_resize": False,
    },
    "agents": {
        "agy": {
            "command": ["agy"],
            "args": [],
            "label": "agy",
            "emoji": "🔵",
            "ascii_badge": "AGY",
            "idle_bg": "#0B1117",
            "working_bg": "#101A24",
            "fg": "",
        },
        "claude": {
            "command": ["claude"],
            "args": [],
            "label": "claude",
            "emoji": "🟠",
            "ascii_badge": "CC",
            "idle_bg": "#121018",
            "working_bg": "#1B1626",
            "fg": "",
        },
        "codex": {
            "command": ["codex"],
            "args": [],
            "label": "codex",
            "emoji": "🟢",
            "ascii_badge": "CDX",
            "idle_bg": "#0B1510",
            "working_bg": "#102018",
            "fg": "",
        },
        "opencode": {
            "command": ["opencode"],
            "args": [],
            "label": "opencode",
            "emoji": "🟣",
            "ascii_badge": "OC",
            "idle_bg": "#120E1A",
            "working_bg": "#1B1528",
            "fg": "",
        },
        "cursor": {
            "command": ["cursor-agent"],
            "args": [],
            "label": "cursor",
            "emoji": "🔷",
            "ascii_badge": "CUR",
            "idle_bg": "#0B131A",
            "working_bg": "#101E28",
            "fg": "",
        },
        "grok": {
            "command": ["grok"],
            "args": [],
            "label": "grok",
            "emoji": "⚡",
            "ascii_badge": "GRK",
            "idle_bg": "#16120B",
            "working_bg": "#221C10",
            "fg": "",
        },
    },
    "presets": {},
}

DEFAULT_CONFIG_TOML = """# panemog configuration
# Location: ~/.config/panemog/config.toml (override with PANEMOG_CONFIG or --config)

[grid]
session = "panemog"
# Each inner list is a horizontal row of agent panes.
# Default is a 3x2 6-up grid: 3 agy panes on top, 3 claude panes on bottom.
rows = [
  ["agy", "agy", "agy"],
  ["claude", "claude", "claude"],
]
frame_style = "full"     # "full", "titles", or "none"
compact_bar = true
shell_on_exit = true     # drop to an interactive shell if an agent exits
pane_tint = false        # keep your terminal color scheme; set true for subtle bg tinting
badge_style = "emoji"    # "emoji", "ascii", or "none"
show_git_branch = "worktree"  # "off", "worktree", or "always"
splash = "new_session"   # "new_session", "first_run", "always", or "off"
splash_duration = 1.6    # seconds for fullscreen animated PANEMOG intro splash
inject_agent_context = true  # tiny (~55-tok) panemog pointer on agent launch; `mog context-inject off` disables

[summarizer]
# Offline by default. To send prompts to a model for titles, use e.g. ["openai", "heuristic"].
providers = ["heuristic"]
max_words = 3
max_chars = 24
openrouter_model = "google/gemini-2.5-flash-lite"
ai_gateway_model = "anthropic/claude-haiku-4.5"
openai_model = "gpt-4o-mini"
anthropic_model = "claude-haiku-4-5"
# Optional OpenAI-compatible local or custom endpoint (add "custom" to providers above):
custom_base_url = ""
custom_model = ""
custom_api_key_env = ""

[status]
working_glyph = "●"
idle_glyph = "✓"
waiting_glyph = "!"
fresh_glyph = "○"             # hollow circle shown after /clear (replaces colored dot)
fresh_title = "new session"   # pane title shown after /clear
stall_seconds = 300           # mark working/waiting panes stalled after N seconds (0 disables)
stall_glyph = "⏳"            # glyph shown when a pane is stalled
notify_on_waiting_seconds = 0 # send macOS notification after waiting N seconds (0 disables)
flash_on_waiting = true       # flash pane title on permission or question prompts
flash_on_done = true          # flash unfocused pane title when a turn finishes
flash_interval = 0.7          # seconds between flash frames
flash_max_seconds = 0         # stop flashing automatically after N seconds (0 = until acknowledged)
attention_style = "light"     # "light", "pulse", "amber", or "none"
attention_bg = "#F5F1E6"      # warm paper light mode for waiting panes
attention_fg = "#16181D"      # dark ink text for waiting panes
ready_bg = "#EBF2F7"          # soft cool paper light mode for unfocused done panes
ready_fg = "#16181D"          # dark ink text for unfocused done panes
attention_on_done = true      # highlight unfocused panes when a turn finishes
attention_on_focused = false  # keep focused pane native unless explicitly enabled
attention_clear_on_focus = true  # snap back to dark/native on focus
waiting_bg = "#241C08"
waiting_fg = ""

[alerts]
sound_enabled = false         # play a macOS system sound when an agent waits/finishes
waiting_sound = "Glass"       # sound name in /System/Library/Sounds or path to .aiff/.caf/.wav
done_sound = "Pop"            # sound name in /System/Library/Sounds or path to .aiff/.caf/.wav
speak_enabled = false         # speak a short status phrase via macOS `say`
speak_voice = ""              # optional `say -v` voice (empty = system default)
speak_rate = 200              # speech rate in words per minute (`say -r`)
cooldown_seconds = 15         # minimum seconds between alerts per session+mode
only_when_unfocused = true    # suppress alerts when the pane is already focused
respect_dnd = true            # suppress alerts while macOS Focus / Do Not Disturb is active

[sound]
enabled = false               # maximalist Atari 2600 SFX mode (toggle via `mog sound on|off`)
volume = 0.65                 # SFX volume multiplier (0.0 - 2.0)
respect_dnd = true            # suppress Atari SFX while macOS Focus / DND is active
hover_ticks = true            # play hover_1..6 relay clicks once per pane switch on hover-focus

[queue]
settle_seconds = 2.5          # wait N seconds after done/idle before dispatching next queued prompt

# Task routing (`mog route`) and other machines: run `mog route --example` for a full
# setup to copy into router.toml in this folder.

[snapshots]
auto_interval_seconds = 60    # watcher auto-checkpoint interval in seconds (0 disables)

[retro]
crt_clear = true              # 160ms horizontal CRT beam collapse header FX on /clear
glitch_titles = true          # scramble-decode animation when 1-3 word titles lock in
streak_banners = true         # escalating Synthworld streak toast banners on fast acks
pet_enabled = false           # desktop click-through pixel mascot overlay (`mog pet on`)
vibe_volume = 0.20            # ambient Synthworld hum volume multiplier (`mog vibe on`)
vibe_threshold = 4            # working panes count required to swell vibe chill -> hyper
arcade_initials = ""          # 3-char initials for `mog scores` leaderboard (auto-derived if blank)

[mouse]
hover_focus = false           # opt-in: focus hovered agent pane after dwell on macOS WezTerm (`mog mouse on`)
hover_dwell_ms = 120          # milliseconds cursor must rest on a pane before focusing
wispr_auto_enter = false      # opt-in: press Enter automatically after Wispr Flow pastes into an agent pane (`mog mouse on`)
wispr_enter_delay_ms = 200    # settle delay in ms before confirming pasted text and sending Enter
wispr_app_bundle = "com.github.wez.wezterm"
wispr_db_path = "~/Library/Application Support/Wispr Flow/flow.sqlite"
middle_click_zoom = true      # middle-click pane toggles fullscreen zoom
shift_right_click_clone = true  # Shift+right-click pane clones it side-by-side
drag_resize = false           # disable click-and-drag pane border resizing inside panemog sessions

[agents.agy]
command = ["agy"]
args = []
label = "agy"
emoji = "🔵"
ascii_badge = "AGY"
idle_bg = "#0B1117"
working_bg = "#101A24"
fg = ""

[agents.claude]
command = ["claude"]
args = []
label = "claude"
emoji = "🟠"
ascii_badge = "CC"
idle_bg = "#121018"
working_bg = "#1B1626"
fg = ""

[agents.codex]
command = ["codex"]
args = []
label = "codex"
emoji = "🟢"
ascii_badge = "CDX"
idle_bg = "#0B1510"
working_bg = "#102018"
fg = ""

[agents.opencode]
command = ["opencode"]
args = []
label = "opencode"
emoji = "🟣"
ascii_badge = "OC"
idle_bg = "#120E1A"
working_bg = "#1B1528"
fg = ""

[agents.cursor]
command = ["cursor-agent"]
args = []
label = "cursor"
emoji = "🔷"
ascii_badge = "CUR"
idle_bg = "#0B131A"
working_bg = "#101E28"
fg = ""

[agents.grok]
command = ["grok"]
args = []
label = "grok"
emoji = "⚡"
ascii_badge = "GRK"
idle_bg = "#16120B"
working_bg = "#221C10"
fg = ""
"""


def config_path(override: str | Path | None = None) -> Path:
    """Resolve the active config.toml path."""
    if override:
        return Path(override).expanduser()
    env_path = os.environ.get("PANEMOG_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / ".config" / "panemog" / "config.toml"


def absolute_config_arg(override: str | Path | None) -> str | None:
    """Return ``--config`` as an absolute path, so panes in other folders can reuse it."""
    return os.path.abspath(os.path.expanduser(str(override))) if override else None


def export_config_env(override: str | Path | None) -> None:
    """Export ``--config`` as ``PANEMOG_CONFIG`` so agents, hooks and workers inherit it."""
    path = absolute_config_arg(override)
    if path:
        os.environ["PANEMOG_CONFIG"] = path


def _deep_merge(base: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in user.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load config merged with defaults. Missing config file returns defaults.

    ``[router]`` and ``[machines]`` may also live in a ``router.toml`` beside it.
    """
    cfg_file = config_path(path)
    if cfg_file.is_file():
        with cfg_file.open("rb") as f:
            cfg = _deep_merge(DEFAULT_CONFIG, tomllib.load(f))
    else:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
    return _merge_router_file(cfg, cfg_file.with_name("router.toml"))


def _merge_router_file(cfg: dict[str, Any], path: Path) -> dict[str, Any]:
    if not path.is_file():
        return cfg
    try:
        with path.open("rb") as f:
            extra = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        # Hooks load config on every event: a typo here must not take pane status down.
        cfg["router"]["_error"] = f"{path.name}: {exc}"
        return cfg
    return _deep_merge(cfg, {k: v for k, v in extra.items() if k in ("router", "machines")})


def split_target(name: str) -> tuple[str, str]:
    """Split ``agent@machine``; the machine is empty for a plain agent name."""
    agent, _, machine = str(name).strip().partition("@")
    return agent.strip(), machine.strip()


def grid_rows_explicit(path: str | Path | None = None) -> bool:
    """Return True when the user's config file sets ``grid.rows`` explicitly."""
    cfg_file = config_path(path)
    if not cfg_file.is_file():
        return False
    try:
        with cfg_file.open("rb") as f:
            user_cfg = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    grid = user_cfg.get("grid")
    return isinstance(grid, dict) and "rows" in grid


def get_agent_config(cfg: dict[str, Any], agent_name: str) -> dict[str, Any]:
    """Return agent config with sensible fallbacks for custom agent names.

    ``claude@gpu-box`` gets claude's settings with the full target as its label.
    """
    agents = cfg.get("agents", {})
    base_agent, machine = split_target(agent_name)
    if base_agent and machine and agent_name not in agents:
        return {**get_agent_config(cfg, base_agent), "label": agent_name}
    if agent_name in agents:
        base = {
            "command": [agent_name],
            "args": [],
            "label": agent_name,
            "emoji": "⚪",
            "ascii_badge": agent_name[:3].upper(),
            "idle_bg": "#111318",
            "working_bg": "#181C24",
            "fg": "",
        }
        base.update(agents[agent_name])
        return base
    return {
        "command": [agent_name],
        "args": [],
        "label": agent_name,
        "emoji": "⚪",
        "ascii_badge": agent_name[:3].upper(),
        "idle_bg": "#111318",
        "working_bg": "#181C24",
        "fg": "",
    }


def parse_agents_spec(spec: str, cols: int | None = None) -> list[list[str]]:
    """Parse `--agents agy:3,claude:3` (or `agy,claude`) into balanced grid rows."""
    flat: list[str] = []
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if ":" in part:
            name, count_str = part.split(":", 1)
            name = name.strip()
            count = int(count_str.strip())
            if count < 1:
                raise ValueError(f"Agent count must be >= 1 for {name!r}")
            flat.extend([name] * count)
        else:
            flat.append(part)
    if not flat:
        raise ValueError("Agent specification must include at least one agent")
    if cols is None:
        if len(flat) <= 3:
            cols = len(flat)
        elif len(flat) == 4:
            cols = 2
        else:
            cols = 3
    if cols < 1:
        raise ValueError("Column count must be >= 1")
    return [flat[i : i + cols] for i in range(0, len(flat), cols)]


def format_pane_title(
    cfg: dict[str, Any],
    agent_name: str,
    status: str,
    task_title: str,
    *,
    stalled: bool = False,
    redacted: bool = False,
    slot: int | str | None = None,
    heat: str = "normal",
) -> str:
    """Build the formatted Zellij pane title for an agent slot."""
    agent_cfg = get_agent_config(cfg, agent_name)
    badge_style = cfg.get("grid", {}).get("badge_style", "emoji")
    status_cfg = cfg.get("status", {})

    effective_task = task_title
    if redacted:
        from panemog.redact import redact_title

        effective_task = redact_title(task_title, slot=slot, agent=agent_name)

    if status == "fresh":
        glyph = status_cfg.get("fresh_glyph", "○")
        parts: list[str] = []
        if badge_style == "ascii" and agent_cfg.get("ascii_badge"):
            parts.append(f"[{agent_cfg['ascii_badge']}]")
        if glyph:
            parts.append(glyph)
        if effective_task:
            parts.append(effective_task)
        return " ".join(parts)

    glyph = ""
    if status == "working":
        glyph = status_cfg.get("working_glyph", "●")
    elif status == "idle":
        glyph = status_cfg.get("idle_glyph", "✓")
        if heat == "cold":
            glyph = f"{glyph} ❄"
        elif heat == "stale":
            glyph = f"{glyph} ·"
    elif status == "waiting":
        glyph = status_cfg.get("waiting_glyph", "!")

    if stalled and status in ("working", "waiting"):
        stall_glyph = str(status_cfg.get("stall_glyph") or "")
        if stall_glyph:
            glyph = stall_glyph

    parts = []
    if badge_style == "emoji" and agent_cfg.get("emoji"):
        parts.append(agent_cfg["emoji"])
    elif badge_style == "ascii" and agent_cfg.get("ascii_badge"):
        parts.append(f"[{agent_cfg['ascii_badge']}]")

    if glyph:
        parts.append(glyph)
    if effective_task:
        parts.append(effective_task)
    return " ".join(parts)


def format_flash_title(
    cfg: dict[str, Any],
    agent_name: str,
    mode: str,
    task_title: str,
) -> str:
    """Build the alternate alert frame shown when flashing a pane title."""
    badge_style = cfg.get("grid", {}).get("badge_style", "emoji")
    status_cfg = cfg.get("status", {})
    waiting_glyph = status_cfg.get("waiting_glyph", "!")

    if mode == "done":
        prefix = "🟡 READY ·" if badge_style == "emoji" else "[**] READY"
    else:
        prefix = (
            f"🔴 WAIT {waiting_glyph}"
            if badge_style == "emoji"
            else f"[!!] WAIT {waiting_glyph}"
        )

    if task_title:
        return f"{prefix} {task_title}"
    return prefix.rstrip(" ·")
