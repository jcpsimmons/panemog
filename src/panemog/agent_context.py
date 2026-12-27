"""Zero-bloat agent self-awareness, CLI/env context injection, skill installer, and agent help."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from panemog.config import config_path, load_config

MAX_MICRO_CONTEXT_CHARS = 360

_ENV_TRUE = frozenset({"1", "true", "yes", "on"})
_ENV_FALSE = frozenset({"0", "false", "no", "off"})

SKILL_REL_PATH = Path(".agents") / "skills" / "panemog" / "SKILL.md"
SKILL_MARKER = "# Managed by panemog"
_SKILL_DIRS: tuple[Path, ...] = (
    Path(".agents") / "skills" / "panemog",
)

_CLAUDE_SYSTEM_FLAGS = (
    "--append-system-prompt",
    "--append-system-prompt-file",
    "--system-prompt",
)
_GROK_SYSTEM_FLAGS = (
    "--rules",
    "--system-prompt",
)

_GRID_HEADER_RE = re.compile(r"^\s*\[grid\]\s*(?:#.*)?$")
_TABLE_HEADER_RE = re.compile(
    r"^\s*\[\[?(?:\s*(?:[A-Za-z0-9_-]+|\"[^\"]*\"|'[^']*')\s*\.)*"
    r"\s*(?:[A-Za-z0-9_-]+|\"[^\"]*\"|'[^']*')\s*\]\]?\s*(?:#.*)?$"
)
_INJECT_KEY_RE = re.compile(
    r"^(\s*inject_agent_context\s*=\s*)([^#\n]*?)(\s*(?:#.*)?)\r?\n?$"
)


def _clean_inline_value(value: str) -> str:
    """Collapse whitespace/newlines so values stay single-line and CLI-safe."""
    return " ".join(str(value or "").split())


def _parse_bool_str(raw: str | None) -> bool | None:
    if raw is None:
        return None
    cleaned = str(raw).strip().lower()
    if cleaned in _ENV_TRUE:
        return True
    if cleaned in _ENV_FALSE:
        return False
    return None


def _truncate_text(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3] + "..."


def render_micro_context(*, session: str = "", pane_id: str = "", agent: str = "") -> str:
    """Render an ultra-compact (~55 token, <=360 char) panemog awareness pointer."""
    eff_session = _clean_inline_value(session) or "panemog"
    eff_pane = _clean_inline_value(pane_id) or "unknown"
    eff_agent = _clean_inline_value(agent)

    tail = (
        "For multi-agent/grid requests "
        "(add/wt/clone/swap/race/blast/relay/queue/diff/status/peek/balance/"
        "focus/sound/redact/serve), run `mog help --agent` instead of guessing flags."
    )

    def _fmt(s_val: str, p_val: str, a_val: str) -> str:
        agent_part = f", agent={a_val}" if a_val else ""
        return f"Running inside panemog (session={s_val}, pane={p_val}{agent_part}). {tail}"

    rendered = _fmt(eff_session, eff_pane, eff_agent)
    if len(rendered) <= MAX_MICRO_CONTEXT_CHARS:
        return rendered

    # Shrink dynamic identifiers gracefully if unusually long values were passed.
    eff_agent = _truncate_text(eff_agent, 24)
    rendered = _fmt(eff_session, eff_pane, eff_agent)
    if len(rendered) <= MAX_MICRO_CONTEXT_CHARS:
        return rendered

    eff_pane = _truncate_text(eff_pane, 24)
    rendered = _fmt(eff_session, eff_pane, eff_agent)
    if len(rendered) <= MAX_MICRO_CONTEXT_CHARS:
        return rendered

    overhead = len(_fmt("", eff_pane, eff_agent))
    avail = max(8, MAX_MICRO_CONTEXT_CHARS - overhead)
    eff_session = _truncate_text(eff_session, avail)
    rendered = _fmt(eff_session, eff_pane, eff_agent)
    return _truncate_text(rendered, MAX_MICRO_CONTEXT_CHARS)


def is_context_injection_enabled(
    cfg: Mapping[str, Any] | None = None,
    *,
    no_flag: bool = False,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Resolve whether agent micro-context injection is enabled.

    Precedence:
      1. ``no_flag=True`` -> ``False``
      2. ``PANEMOG_AGENT_CONTEXT`` env var (0/false/off/no vs 1/true/on/yes)
      3. ``cfg["grid"]["inject_agent_context"]``
      4. Default ``True``
    """
    if no_flag:
        return False

    environ = os.environ if env is None else env
    env_override = _parse_bool_str(environ.get("PANEMOG_AGENT_CONTEXT"))
    if env_override is not None:
        return env_override

    if isinstance(cfg, Mapping):
        grid = cfg.get("grid")
        if isinstance(grid, Mapping) and "inject_agent_context" in grid:
            raw_val = grid["inject_agent_context"]
            if isinstance(raw_val, str):
                parsed = _parse_bool_str(raw_val)
                if parsed is not None:
                    return parsed
            return bool(raw_val)

    return True


def _has_any_flag(cmd_list: list[str], flags: tuple[str, ...]) -> bool:
    for token in cmd_list:
        if token == "--":
            break
        if token in flags:
            return True
        for flag in flags:
            if token.startswith(f"{flag}="):
                return True
    return False


def _append_cli_flags(cmd_list: list[str], extra: list[str]) -> list[str]:
    updated = list(cmd_list)
    if "--" in updated:
        idx = updated.index("--")
        return updated[:idx] + extra + updated[idx:]
    updated.extend(extra)
    return updated


def _resolve_cfg_session(cfg: Mapping[str, Any] | None) -> str:
    if not isinstance(cfg, Mapping):
        return ""
    grid = cfg.get("grid")
    if isinstance(grid, Mapping):
        return str(grid.get("session") or "").strip()
    return ""


def inject_command_context(
    agent_name: str,
    cmd_list: list[str],
    *,
    session: str = "",
    pane_id: str = "",
    cfg: Mapping[str, Any] | None = None,
    no_flag: bool = False,
    env: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Return ``(new_cmd_list, env_updates)`` with non-destructive panemog context."""
    eff_session = str(session or "").strip() or _resolve_cfg_session(cfg)
    eff_pane = str(pane_id or "").strip()
    eff_agent = str(agent_name or "").strip()

    env_updates: dict[str, str] = {
        "PANEMOG_SESSION": eff_session,
        "PANEMOG_PANE_ID": eff_pane,
        "PANEMOG_AGENT": eff_agent,
        "PANEMOG_HELP_CMD": "mog help --agent",
    }

    if not is_context_injection_enabled(cfg, no_flag=no_flag, env=env):
        env_updates["PANEMOG_AGENT_CONTEXT"] = "0"
        return list(cmd_list), env_updates

    ctx = render_micro_context(session=eff_session, pane_id=eff_pane, agent=eff_agent)
    env_updates["PANEMOG_CONTEXT"] = ctx

    new_cmd = list(cmd_list)
    if not new_cmd:
        return new_cmd, env_updates

    exe_base = os.path.basename(str(new_cmd[0])).lower()
    norm_agent = eff_agent.lower()

    if exe_base == "claude" or norm_agent == "claude":
        if not _has_any_flag(new_cmd, _CLAUDE_SYSTEM_FLAGS):
            new_cmd = _append_cli_flags(new_cmd, ["--append-system-prompt", ctx])
    elif exe_base == "grok" or norm_agent == "grok":
        if not _has_any_flag(new_cmd, _GROK_SYSTEM_FLAGS):
            new_cmd = _append_cli_flags(new_cmd, ["--rules", ctx])

    return new_cmd, env_updates


def _resolve_home(home: Path | None) -> Path:
    return Path(home).expanduser() if home is not None else Path.home()


def _skill_targets(home: Path | None = None) -> list[Path]:
    base = _resolve_home(home)
    targets: list[Path] = []
    seen: set[Path] = set()
    for rel_entry in _SKILL_DIRS:
        candidate = (
            base / rel_entry
            if rel_entry.name == "SKILL.md"
            else base / rel_entry / "SKILL.md"
        )
        if candidate not in seen:
            seen.add(candidate)
            targets.append(candidate)
    primary = base / SKILL_REL_PATH
    if primary not in seen:
        targets.insert(0, primary)
    return targets


def render_panemog_skill() -> str:
    """Render the tiny managed SKILL.md pointer (~45 tokens total)."""
    return (
        "---\n"
        "name: panemog\n"
        "description: Manage the panemog multi-agent Zellij grid when $PANEMOG_SESSION is set.\n"
        "---\n"
        f"<!-- {SKILL_MARKER} -->\n"
        "\n"
        "Inside a `panemog` pane, check `$PANEMOG_SESSION` and `$PANEMOG_PANE_ID`.\n"
        "Run `mog help --agent` (or `mog help --agent --json`) for exact `mog` commands and flags instead of guessing.\n"
    )


def _atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_path, mode if mode is not None else 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def get_skill_status(home: Path | None = None) -> dict[str, Any]:
    """Inspect managed SKILL.md installation state under ``home``."""
    primary = _resolve_home(home) / SKILL_REL_PATH
    installed = primary.is_file()
    managed = False
    if installed:
        try:
            managed = SKILL_MARKER in primary.read_text(encoding="utf-8")
        except OSError:
            managed = False
    return {
        "path": str(primary),
        "installed": installed,
        "managed": managed,
    }


def install_panemog_skill(home: Path | None = None, *, force: bool = False) -> Path:
    """Idempotently install the tiny managed panemog SKILL.md into shared skill dirs."""
    targets = _skill_targets(home)
    content = render_panemog_skill()
    for target in targets:
        if target.is_file():
            existing = target.read_text(encoding="utf-8")
            if existing.strip() and SKILL_MARKER not in existing and not force:
                continue
            if existing == content:
                continue
            mode = stat.S_IMODE(target.stat().st_mode)
            _atomic_write_text(target, content, mode=mode)
        else:
            _atomic_write_text(target, content, mode=0o644)
    return _resolve_home(home) / SKILL_REL_PATH


def uninstall_panemog_skill(home: Path | None = None) -> Path | None:
    """Remove panemog-managed SKILL.md files only if they contain ``# Managed by panemog``."""
    removed_primary: Path | None = None
    primary = _resolve_home(home) / SKILL_REL_PATH
    for target in _skill_targets(home):
        if not target.is_file():
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except OSError:
            continue
        if SKILL_MARKER not in text:
            continue
        target.unlink()
        if removed_primary is None or target == primary:
            removed_primary = target
        try:
            target.parent.rmdir()
        except OSError:
            pass
    return removed_primary


_CHEAT_SHEET_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "name": "Inspect & Triage",
        "commands": [
            {
                "name": "status",
                "usage": "mog status [-s SESSION] [--json] [-w|--watch]",
                "summary": "Show live grid panes, status glyphs, task titles, and git branches.",
            },
            {
                "name": "top",
                "usage": "mog top [-s SESSION] [--once] [--interval SEC]",
                "summary": "Live interactive TUI dashboard for all panes in the session.",
            },
            {
                "name": "inbox",
                "usage": "mog inbox [-s SESSION] [--waiting-only] [--once] [--json]",
                "summary": "Attention inbox prioritized by waiting, ready, and idle panes.",
            },
            {
                "name": "peek",
                "usage": "mog peek [TARGET] [-n LINES] [--full] [--ansi] [--json]",
                "summary": "Read trailing scrollback of a pane without changing focus.",
            },
            {
                "name": "digest",
                "usage": "mog digest [--all] [-n LINES] [--summarize] [--json]",
                "summary": "Compact multi-pane scrollback tail digest for waiting/ready/idle panes.",
            },
            {
                "name": "diff",
                "usage": "mog diff [--dirty-only] [--plain] [--once] [-p PANE] [--json]",
                "summary": "Inspect git status and worktree diffs across open agent panes.",
            },
            {
                "name": "context",
                "usage": "mog context [-p PANE] [--agent NAME] [--json]",
                "summary": "Show per-pane context-window fill %, token usage, and idle heat.",
            },
            {
                "name": "next",
                "usage": "mog next [--status working|idle|waiting|fresh] [--all] [--list] [--json]",
                "summary": "Jump to (or list) the next pane needing attention.",
            },
            {
                "name": "focus",
                "usage": "mog focus [QUERY...] [-z|--zoom] [--list] [--json]",
                "summary": "Fuzzy-jump to a pane by ID, title, agent, or folder.",
            },
            {
                "name": "zoom",
                "usage": "mog zoom [QUERY...] [--list] [--json]",
                "summary": "Fuzzy-jump to a pane and toggle fullscreen zoom.",
            },
        ],
    },
    {
        "name": "Spawn & Worktrees",
        "commands": [
            {
                "name": "add",
                "usage": "mog add [AGENT] [-C DIR] [-d right|down] [-f] [--no-balance] [-w BRANCH] [--base REF] [--dry-run]",
                "summary": "Spawn a new agent pane (optionally in a worktree) and balance grid.",
            },
            {
                "name": "find",
                "usage": "mog find [WORDS...] [-o N] [-n LIMIT] [-s SESSION] [--refresh] [--json]",
                "summary": "Search every agent chat on every machine and resume one.",
            },
            {
                "name": "yoink",
                "usage": "mog yoink [MATCH...] [-s SESSION] [-N] [--now] [--min-panes N] [--dry-run]",
                "summary": "Move agent chats from loose terminal tabs into the grid.",
            },
            {
                "name": "wt",
                "usage": "mog wt [BRANCH|list|clean|new] [AGENT] [-C DIR] [--base REF] [-f] [-y] [--dry-run] [--json]",
                "summary": "Create/reuse a Git worktree pane, list worktrees, or clean idle ones.",
            },
            {
                "name": "clone",
                "usage": "mog clone [AGENT] [-p PANE] [-f] [--no-balance] [--dry-run]",
                "summary": "Clone a pane's working directory into a new side-by-side agent pane.",
            },
            {
                "name": "swap",
                "usage": "mog swap [AGENT] [-p PANE] [--force] [--dry-run]",
                "summary": "Hot-swap a pane's running agent in place while keeping its CWD.",
            },
            {
                "name": "close",
                "usage": "mog close [TARGET] [--fresh] [--current] [--force] [-y] [--no-balance] [--dry-run] [--json]",
                "summary": "Close fresh or targeted panes cleanly and rebalance the grid.",
            },
        ],
    },
    {
        "name": "Race & Cross-Agent Messaging",
        "commands": [
            {
                "name": "race",
                "usage": "mog race [PROMPT...] [--agents SPEC] [--base REF] [--dry-run] [--json]",
                "summary": "Race the same prompt across multiple agents in isolated worktrees.",
            },
            {
                "name": "send",
                "usage": "mog send [TARGET] [TEXT...] [-m MSG] [--status S] [--idle] [--agent A] [--all -y] [--no-enter] [--exclude-self] [--dry-run] [--json]",
                "summary": "Send text or a prompt to targeted or filtered Zellij panes.",
            },
            {
                "name": "blast",
                "usage": "mog blast [-p PROMPT] [--all|--idle|--fresh] [--agent A] [--panes IDS] [--exclude IDS] [--no-enter] [--stagger-ms MS] [--dry-run] [--json]",
                "summary": "Broadcast one prompt across multiple selected or filtered panes.",
            },
            {
                "name": "relay",
                "usage": "mog relay [SOURCE] TARGET [--from-focused] [-n LINES] [--diff] [-p PROMPT] [--no-enter] [--force] [--dry-run] [--json]",
                "summary": "Pipe scrollback output (and optional git diff) from one pane to another.",
            },
            {
                "name": "route",
                "usage": "mog route [TASK...] [--to AGENT[@MACHINE]] [--yes] [--dry-run] [--check] [--example] [-C DIR] [--json]",
                "summary": "Label a task with a small local model and send it where your rules say.",
            },
            {
                "name": "queue",
                "usage": "mog queue <add TARGET PROMPT...|list [TARGET]|clear [TARGET]|pause TARGET|resume TARGET|next TARGET> [--json]",
                "summary": "Manage auto-pilot follow-up prompts dispatched when a pane goes idle.",
            },
        ],
    },
    {
        "name": "Grid Layout & Maintenance",
        "commands": [
            {
                "name": "balance",
                "usage": "mog balance [--rows N] [--cols N] [--dry-run]",
                "summary": "Snap tiled panes in the active tab into balanced equal-size rows.",
            },
            {
                "name": "refresh",
                "usage": "mog refresh [--tint|--no-tint] [-s SESSION]",
                "summary": "Re-apply pane titles and tint/color configuration across open panes.",
            },
            {
                "name": "rename",
                "usage": "mog rename [TITLE...] [-u|--unlock] [-p PANE]",
                "summary": "Lock (pin) a manual pane title so auto-summarizer won't overwrite it.",
            },
            {
                "name": "unpin",
                "usage": "mog unpin [-p PANE]",
                "summary": "Unlock a pane's manual title so auto-summarizer resumes.",
            },
            {
                "name": "save",
                "usage": "mog save [--list] [--dry-run] [--json]",
                "summary": "Capture a recovery checkpoint snapshot of the live grid.",
            },
            {
                "name": "restore",
                "usage": "mog restore [SNAPSHOT|latest] [--list] [--no-resume] [--fresh] [--dry-run] [--json]",
                "summary": "Rehydrate a grid layout and agent sessions from a saved snapshot.",
            },
            {
                "name": "preset",
                "usage": "mog preset <save|list|show|delete|run> [NAME] [--dry-run] [--json]",
                "summary": "Save, inspect, delete, or launch named workspace grid presets.",
            },
            {
                "name": "template",
                "usage": "mog template <save|load|run|list|show|delete> [NAME] [--dry-run] [--json]",
                "summary": "Manage multi-repo workspace blueprint templates.",
            },
            {
                "name": "harnesses",
                "usage": "mog harnesses [list|check|install] [--json]",
                "summary": "Inspect or configure supported agent harnesses and hook integrations.",
            },
            {
                "name": "onboard",
                "usage": "mog onboard [--yes] [--dry-run] [--json]",
                "summary": "Guided first-run setup for config, hooks, terminal, and agent context.",
            },
            {
                "name": "doctor",
                "usage": "mog doctor [--fix] [--json]",
                "summary": "Diagnose Zellij, config, hooks, summarizer, watcher, and stale state.",
            },
            {
                "name": "context-inject",
                "usage": "mog context-inject [status|on|off] [--skill] [--uninstall-skill] [--json] [--config PATH]",
                "summary": "Enable/disable automatic agent context injection and managed SKILL.md.",
            },
            {
                "name": "setup-terminal",
                "usage": "mog setup-terminal [--dry-run] [--json]",
                "summary": "Detect and configure supported terminal integrations for panemog.",
            },
            {
                "name": "setup-zellij",
                "usage": "mog setup-zellij [--no-keys] [--keep-hover] [--dry-run] [--uninstall]",
                "summary": "Configure ~/.config/zellij/config.kdl with panemog UX defaults.",
            },
            {
                "name": "setup-wezterm",
                "usage": "mog setup-wezterm [--dry-run] [--remove] [--print]",
                "summary": "Install or remove right-click /clear mouse binding in ~/.wezterm.lua.",
            },
        ],
    },
    {
        "name": "Sound, Privacy & Web UI",
        "commands": [
            {
                "name": "sound",
                "usage": "mog sound <on|off|toggle|status|test> [CUE] [--json]",
                "summary": "Toggle or test retro Atari 2600 SFX audio cues.",
            },
            {
                "name": "redact",
                "usage": "mog redact [on|off|toggle|status] [--global] [--json]",
                "summary": "Toggle livestream privacy mode (masks titles, branches, paths, tokens).",
            },
            {
                "name": "serve",
                "usage": "mog serve [--host HOST] [--port PORT] [--json]",
                "summary": "Start the local web UI/API server for monitoring and controlling the grid.",
            },
        ],
    },
)


def render_agent_cheat_sheet(
    *,
    session: str = "",
    pane_id: str = "",
    as_json: bool = False,
) -> str:
    """Render the complete intent-grouped panemog CLI reference for agents."""
    eff_session = (
        str(session or "").strip()
        or os.environ.get("PANEMOG_SESSION", "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or "panemog"
    )
    eff_pane = (
        str(pane_id or "").strip()
        or os.environ.get("PANEMOG_PANE_ID", "").strip()
        or os.environ.get("ZELLIJ_PANE_ID", "").strip()
        or "unknown"
    )

    tips = [
        "Pass --json for machine-parseable output and --dry-run before mutating or broadcasting.",
        "When sending from inside an agent pane, use --exclude-self (send) or --exclude (blast) to avoid prompting yourself.",
        "Target panes by numeric ID (3), terminal_3, or title substring; pass -s SESSION when targeting another grid.",
    ]

    if as_json:
        payload = {
            "tool": "mog",
            "session": eff_session,
            "pane_id": eff_pane,
            "help_command": "mog help --agent",
            "env_vars": {
                "PANEMOG_SESSION": eff_session,
                "PANEMOG_PANE_ID": eff_pane,
                "PANEMOG_AGENT": os.environ.get("PANEMOG_AGENT", ""),
                "PANEMOG_AGENT_CONTEXT": os.environ.get("PANEMOG_AGENT_CONTEXT", ""),
                "PANEMOG_HELP_CMD": "mog help --agent",
            },
            "tips": tips,
            "groups": list(_CHEAT_SHEET_GROUPS),
        }
        return json.dumps(payload, indent=2) + "\n"

    lines: list[str] = [
        f"panemog agent reference (session={eff_session}, pane={eff_pane})",
        "Rules: " + " ".join(tips),
        "",
    ]
    for group in _CHEAT_SHEET_GROUPS:
        lines.append(f"## {group['name']}")
        for cmd in group["commands"]:
            lines.append(f"- {cmd['usage']} — {cmd['summary']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _scan_toml_line_state(line: str, in_multiline: str | None, bracket_depth: int) -> tuple[str | None, int]:
    """Track TOML multiline quotes and bracket depth across lines."""
    i = 0
    n = len(line)
    in_single_quote: str | None = None
    while i < n:
        ch = line[i]
        if in_multiline is not None:
            if line.startswith(in_multiline, i):
                i += 3
                in_multiline = None
                continue
            if in_multiline == '"""' and ch == "\\":
                i += 2
                continue
            i += 1
            continue

        if in_single_quote is not None:
            if in_single_quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == in_single_quote:
                in_single_quote = None
            i += 1
            continue

        if ch == "#":
            break
        if line.startswith('"""', i):
            in_multiline = '"""'
            i += 3
            continue
        if line.startswith("'''", i):
            in_multiline = "'''"
            i += 3
            continue
        if ch in ('"', "'"):
            in_single_quote = ch
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        i += 1

    return in_multiline, bracket_depth


def _find_grid_section_bounds(lines: list[str]) -> tuple[int, int] | None:
    """Return ``(start_idx, end_idx)`` for ``[grid]`` or ``None`` if absent."""
    in_multiline: str | None = None
    bracket_depth = 0
    grid_start: int | None = None

    for idx, line in enumerate(lines):
        if in_multiline is None and bracket_depth == 0:
            if grid_start is None:
                if _GRID_HEADER_RE.match(line):
                    grid_start = idx
                    continue
            else:
                if _TABLE_HEADER_RE.match(line):
                    return grid_start, idx
        in_multiline, bracket_depth = _scan_toml_line_state(
            line, in_multiline, bracket_depth
        )

    if grid_start is not None:
        return grid_start, len(lines)
    return None


def set_inject_agent_context(config_file: str | Path | None, enabled: bool) -> Path:
    """Persist ``[grid].inject_agent_context = true|false`` atomically in config.toml."""
    target = config_path(config_file)
    val_literal = "true" if enabled else "false"
    existed = target.is_file()
    existing_mode = stat.S_IMODE(target.stat().st_mode) if existed else None

    if not existed:
        new_text = f"[grid]\ninject_agent_context = {val_literal}\n"
        tomllib.loads(new_text)
        _atomic_write_text(target, new_text, mode=0o644)
        return target

    raw = target.read_text(encoding="utf-8")
    tomllib.loads(raw)
    normalized = raw.replace("\r\n", "\n")
    lines = normalized.splitlines(keepends=True)
    bounds = _find_grid_section_bounds(lines)

    if bounds is None:
        prefix = normalized.rstrip("\n")
        block = f"[grid]\ninject_agent_context = {val_literal}\n"
        new_text = f"{prefix}\n\n{block}" if prefix else block
    else:
        start, end = bounds
        in_multiline: str | None = None
        bracket_depth = 0
        replaced = False
        for idx in range(start + 1, end):
            line = lines[idx]
            if in_multiline is None and bracket_depth == 0:
                m = _INJECT_KEY_RE.match(line)
                if m:
                    suffix = m.group(3)
                    lines[idx] = f"{m.group(1)}{val_literal}{suffix}\n"
                    replaced = True
                    break
            in_multiline, bracket_depth = _scan_toml_line_state(
                line, in_multiline, bracket_depth
            )

        if not replaced:
            insert_at = end
            while insert_at > start + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            if insert_at > start + 1 and not lines[insert_at - 1].endswith("\n"):
                lines[insert_at - 1] += "\n"
            lines.insert(insert_at, f"inject_agent_context = {val_literal}\n")

        new_text = "".join(lines)

    if not new_text.endswith("\n"):
        new_text += "\n"

    tomllib.loads(new_text)
    _atomic_write_text(target, new_text, mode=existing_mode if existing_mode is not None else 0o644)
    return target


def cmd_help_agent(args: argparse.Namespace) -> int:
    """CLI handler for ``mog help --agent [--json]``."""
    as_json = bool(getattr(args, "json", False))
    session = str(getattr(args, "session", None) or "").strip()
    pane_id = str(
        getattr(args, "pane", None)
        or getattr(args, "pane_id", None)
        or ""
    ).strip()
    sys.stdout.write(
        render_agent_cheat_sheet(session=session, pane_id=pane_id, as_json=as_json)
    )
    return 0


def cmd_context_inject(args: argparse.Namespace) -> int:
    """CLI handler for ``mog context-inject [status|on|off] [--skill] [--uninstall-skill] [--json] [--config PATH]``."""
    raw_action = getattr(args, "context_action", None)
    if raw_action is None:
        raw_action = getattr(args, "action", None)
    action = str(raw_action or "status").strip().lower()

    if action not in ("status", "on", "off"):
        print(
            f"Unknown context-inject action {action!r} (expected status, on, or off).",
            file=sys.stderr,
        )
        return 2

    install_skill = bool(getattr(args, "skill", False))
    uninstall_skill = bool(getattr(args, "uninstall_skill", False))
    if install_skill and uninstall_skill:
        print(
            "Cannot pass both --skill and --uninstall-skill.",
            file=sys.stderr,
        )
        return 2

    use_json = bool(getattr(args, "json", False))
    cfg_override = getattr(args, "config", None)
    home_override = getattr(args, "home", None)
    force_skill = bool(getattr(args, "force", False))
    cfg_file = config_path(cfg_override)

    if action in ("on", "off"):
        try:
            set_inject_agent_context(cfg_file, action == "on")
        except (OSError, tomllib.TOMLDecodeError) as exc:
            msg = f"Failed to update {cfg_file}: {exc}"
            if use_json:
                print(json.dumps({"ok": False, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 1

    skill_action: str | None = None
    if install_skill:
        install_panemog_skill(home_override, force=force_skill)
        after = get_skill_status(home_override)
        skill_action = "installed" if after["managed"] else "preserved_unmanaged"
    elif uninstall_skill:
        removed = uninstall_panemog_skill(home_override)
        skill_action = "removed" if removed is not None else "unchanged"

    try:
        cfg = load_config(cfg_file)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        msg = f"Failed to read {cfg_file}: {exc}"
        if use_json:
            print(json.dumps({"ok": False, "error": msg}, indent=2))
        else:
            print(msg, file=sys.stderr)
        return 1

    config_enabled = bool(cfg.get("grid", {}).get("inject_agent_context", True))
    effective_enabled = is_context_injection_enabled(cfg)
    env_override = os.environ.get("PANEMOG_AGENT_CONTEXT")
    skill_info = get_skill_status(home_override)

    payload: dict[str, Any] = {
        "ok": True,
        "action": action,
        "enabled": effective_enabled,
        "config_enabled": config_enabled,
        "env_override": env_override,
        "config_path": str(cfg_file),
        "skill_path": skill_info["path"],
        "skill_installed": skill_info["installed"],
        "skill_managed": skill_info["managed"],
    }
    if skill_action is not None:
        payload["skill_action"] = skill_action

    if use_json:
        print(json.dumps(payload, indent=2))
        return 0

    state_label = "on" if effective_enabled else "off"
    print(f"Agent context injection: {state_label}")
    print(f"  config: {cfg_file} (inject_agent_context={str(config_enabled).lower()})")
    if env_override is not None:
        print(f"  PANEMOG_AGENT_CONTEXT: {env_override!r} (env override)")
    skill_state = (
        "installed (managed)"
        if skill_info["managed"]
        else ("present (unmanaged user skill)" if skill_info["installed"] else "not installed")
    )
    print(f"  skill: {skill_info['path']} ({skill_state})")
    if skill_action == "preserved_unmanaged":
        print("  note: existing unmanaged SKILL.md was preserved")
    return 0
