"""Universal harness adapter registry and hookless screen-diff watcher."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from panemog.state import (
    list_pane_states,
    log,
    normalize_pane_id,
    save_pane_state,
    state_dir,
)
from panemog.timing import is_stalled, transition_status

HARNESS_REGISTRY: dict[str, dict[str, Any]] = {
    "agy": {
        "label": "agy",
        "emoji": "🔵",
        "ascii_badge": "AGY",
        "command": ["agy"],
        "args": [],
        "executables": ("agy", "agy-censor"),
        "detection_mode": "hooks",
        "idle_bg": "#0B1117",
        "working_bg": "#101A24",
        "fg": "",
    },
    "claude": {
        "label": "claude",
        "emoji": "🟠",
        "ascii_badge": "CC",
        "command": ["claude"],
        "args": [],
        "executables": ("claude",),
        "detection_mode": "hooks",
        "idle_bg": "#121018",
        "working_bg": "#1B1626",
        "fg": "",
    },
    "codex": {
        "label": "codex",
        "emoji": "🟢",
        "ascii_badge": "CDX",
        "command": ["codex"],
        "args": [],
        "executables": ("codex",),
        "detection_mode": "hooks",
        "idle_bg": "#0B1510",
        "working_bg": "#102018",
        "fg": "",
    },
    "opencode": {
        "label": "opencode",
        "emoji": "🟣",
        "ascii_badge": "OC",
        "command": ["opencode"],
        "args": [],
        "executables": ("opencode",),
        "detection_mode": "generic_watcher",
        "idle_bg": "#14101A",
        "working_bg": "#1E1629",
        "fg": "",
    },
    "cursor": {
        "label": "cursor",
        "emoji": "🔷",
        "ascii_badge": "CUR",
        "command": ["cursor-agent"],
        "args": [],
        "executables": ("cursor-agent", "agent"),
        "detection_mode": "generic_watcher",
        "idle_bg": "#0C131C",
        "working_bg": "#121E2D",
        "fg": "",
    },
    "grok": {
        "label": "grok",
        "emoji": "⚡",
        "ascii_badge": "GRK",
        "command": ["grok"],
        "args": [],
        "executables": ("grok",),
        "detection_mode": "generic_watcher",
        "idle_bg": "#16130B",
        "working_bg": "#221D10",
        "fg": "",
    },
}

_BUILTIN_ALIASES: dict[str, str] = {
    "antigravity": "agy",
    "claude-code": "claude",
    "cc": "claude",
    "cdx": "codex",
    "oc": "opencode",
    "cursor-cli": "cursor",
}

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_MOG_EXECUTABLES = frozenset({"mog", "panemog"})
_PYTHON_EXE_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")

_BOX_EDGE_CHARS = "│┃║"
_CURSOR_CHARS = "█▓▒░▌▍▎▏▉▊▋▄▁▂▃"
_DIVIDER_CHARS = frozenset("-=_~*·•─━═╭╮╰╯┌┐└┘├┤┬┴┼╔╗╚╝╠╣╦╩╬")

_BRAILLE_SPINNER_RE = re.compile(r"[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷◐◓◑◒]")

_WAITING_RE = re.compile(
    r"(?:"
    r"\[\s*y\s*/\s*n\s*\]"
    r"|\(\s*y\s*/\s*n\s*\)"
    r"|\[\s*yes\s*/\s*no\s*\]"
    r"|\(\s*yes\s*/\s*no\s*\)"
    r"|\bapprove\b(?!d)"
    r"|\ballow\b[^\n]*\btool\b"
    r"|\ballow\b[^\n]{0,40}\b(?:once|always|this|command|execution|edit|bash|write|read)\b"
    r"|(?<!permissionerror:\s)\bpermission\b(?!\s*(?:denied|error))"
    r"|press\s+enter\s+to\s+confirm"
    r"|enter\s+to\s+confirm"
    r"|do\s+you\s+want\s+to\b"
    r"|\baccept\s*\?"
    r"|\[\s*accept\s*\]"
    r"|\baccept\s*/\s*reject\b"
    r"|(?:^|[\s\[\(,/|•·\d.])reject\b(?!ed)"
    r"|select\s+an\s+option"
    r"|choose\s+an\s+option"
    r"|\byes\s*,\s*allow\b"
    r")",
    re.IGNORECASE,
)
_PERMISSION_FALSE_POSITIVE_RE = re.compile(
    r"(?:permissionerror|permission\s+denied)", re.IGNORECASE
)

_ACTIVE_CANCEL_RE = re.compile(
    r"(?:\(\s*esc\s+to\s+(?:cancel|interrupt|stop)\s*\)"
    r"|\besc\s+to\s+cancel\b"
    r"|\(\s*ctrl\+c\s+to\s+(?:interrupt|cancel|stop)\s*\)"
    r"|\bctrl\+c\s+to\s+interrupt\b)",
    re.IGNORECASE,
)
_ACTIVE_STATUS_LINE_RE = re.compile(
    r"^\s*(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷◐◓◑◒●•*·⏳]\s*)?"
    r"(?:working|thinking|generating|reasoning|streaming|running|executing|"
    r"searching|analyzing|planning|editing|writing|reading|building|compiling)\b",
    re.IGNORECASE,
)
_ACTIVE_ELLIPSIS_RE = re.compile(
    r"\b(?:working|thinking|generating|reasoning|streaming|searching|executing)"
    r"\s*(?:\.\.\.|…)",
    re.IGNORECASE,
)
_ACTIVE_RUNNING_RE = re.compile(r"\brunning\s+\S+", re.IGNORECASE)

_BARE_PROMPT_RE = re.compile(
    r"^(?:>>>|[>›❯]|(?:opencode|cursor|grok|agent|user)\s*[>›❯])\s*$",
    re.IGNORECASE,
)
_USER_PROMPT_LINE_RE = re.compile(
    r"^\s*(?:>>>|[>›❯]|(?:You|User|Prompt|Task)\s*:)\s+(.+)$",
    re.IGNORECASE,
)
_PLACEHOLDER_PROMPT_RE = re.compile(
    r"^(?:ask\s+anything|type\s+(?:a\s+|your\s+)?(?:message|prompt|command)|"
    r"enter\s+(?:a\s+|your\s+)?(?:prompt|message)|send\s+a\s+message|"
    r"write\s+a\s+message|what\s+would\s+you\s+like|press\s+enter|message\s+\w+)"
    r"(?:\s*[.…]*\s*)?$",
    re.IGNORECASE,
)
_IGNORED_HINT_COMMANDS = frozenset(
    {"/help", "/clear", "/new", "/exit", "/quit", "/status", "/model", "/models"}
)
_SHORTCUT_FOOTER_RE = re.compile(
    r"(?:\?\s+for\s+help|ctrl\+c\s+to\s+(?:exit|quit)|shift\+tab|tab\s+to\s+switch|"
    r"enter\s+to\s+(?:send|submit)|esc\s+to\s+clear)",
    re.IGNORECASE,
)
_WELCOME_HINT_RE = re.compile(
    r"(?:welcome(?:\s+to)?|getting\s+started|type\s+a\s+message|type\s+/help|"
    r"ask\s+anything|new\s+session|tips\s*:|\bopencode\b|\bcursor\s+agent\b|"
    r"\bgrok\s+cli\b|ctrl\+c\s+to\s+(?:exit|quit)|shortcuts|\bready\.?\b|"
    r"^(?:model|workspace|cwd|session|version)\s*:|^v?\d+\.\d+(?:\.\d+)?\b)",
    re.IGNORECASE,
)

# Per-(state_dir, session, norm_pane_id) screen-diff memory cache.
_WATCHER_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}


def clear_watcher_cache() -> None:
    """Clear the in-memory screen-diff cache (primarily for tests)."""
    _WATCHER_CACHE.clear()


def dump_screen(
    session: str | None,
    pane_id: str | None = None,
    *,
    full: bool = False,
    ansi: bool = False,
) -> str:
    """Delegate to ``panemog.zellij.dump_screen`` lazily to avoid import cycles."""
    from panemog.zellij import dump_screen as _dump_screen

    return _dump_screen(session, pane_id, full=full, ansi=ansi)


def list_panes(session: str | None) -> list[dict[str, Any]]:
    """Delegate to ``panemog.zellij.list_panes`` lazily to avoid import cycles."""
    from panemog.zellij import list_panes as _list_panes

    return _list_panes(session)


def apply_pane_appearance(
    cfg: dict[str, Any],
    session: str | None,
    pane_id: str,
    agent_name: str,
    status: str,
    task_title: str,
    *,
    reset_if_untinted: bool = False,
    stalled: bool = False,
    cwd: str = "",
) -> None:
    """Delegate to ``panemog.zellij.apply_pane_appearance`` lazily."""
    from panemog.zellij import apply_pane_appearance as _apply_pane_appearance

    _apply_pane_appearance(
        cfg,
        session,
        pane_id,
        agent_name,
        status,
        task_title,
        reset_if_untinted=reset_if_untinted,
        stalled=stalled,
        cwd=cwd,
    )


def _strip_env_prefix(tokens: list[str]) -> list[str]:
    """Strip leading ``env`` wrapper, flags, and ``VAR=val`` assignments."""
    idx = 0
    if tokens and os.path.basename(tokens[0]).lower() == "env":
        idx = 1
        while idx < len(tokens):
            tok = tokens[idx]
            if tok == "--":
                idx += 1
                break
            if tok in ("-u", "-C", "-S"):
                idx += 2
                continue
            if tok.startswith("-") or _ENV_ASSIGN_RE.match(tok):
                idx += 1
                continue
            break
    else:
        while idx < len(tokens) and _ENV_ASSIGN_RE.match(tokens[idx]):
            idx += 1
    return tokens[idx:]


def _split_command_tokens(raw_command: Any) -> list[str]:
    """Normalize a command list or shell string into argument tokens."""
    if isinstance(raw_command, (list, tuple)):
        return [str(t) for t in raw_command if str(t).strip()]
    if isinstance(raw_command, str):
        raw = raw_command.strip()
        if not raw:
            return []
        try:
            return shlex.split(raw)
        except ValueError:
            return raw.split()
    return []


def _normalize_command_list(raw_command: Any, fallback: list[str]) -> list[str]:
    tokens = _split_command_tokens(raw_command)
    return tokens if tokens else list(fallback)


def _normalize_detection_mode(raw: Any, default: str = "generic_watcher") -> str:
    mode = str(raw or "").strip().lower()
    if not mode:
        return default
    if mode in ("hook", "hooks"):
        return "hooks"
    if mode in ("generic_watcher", "watcher", "screen_diff", "screen-diff"):
        return "generic_watcher"
    return mode


def _collect_executables(
    command: list[str],
    extra: Any = None,
    fallback: str = "",
) -> tuple[str, ...]:
    seen: list[str] = []

    def _add(val: str) -> None:
        base = os.path.basename(val.strip()).lower()
        if base and base not in seen:
            seen.append(base)

    if isinstance(extra, (list, tuple, set, frozenset)):
        for item in extra:
            _add(str(item))
    elif isinstance(extra, str) and extra.strip():
        _add(extra)

    stripped = _strip_env_prefix(command)
    if stripped:
        _add(stripped[0])
    elif fallback:
        _add(fallback)

    return tuple(seen)


def _build_spec(
    name: str,
    builtin: dict[str, Any] | None,
    override: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge built-in registry metadata and optional ``cfg['agents'][name]`` overrides."""
    ov = override if isinstance(override, dict) else {}
    if builtin is not None:
        command = _normalize_command_list(ov.get("command"), list(builtin["command"]))
        args = [str(a) for a in (ov.get("args") if "args" in ov and ov.get("args") is not None else builtin["args"])]
        exes = list(builtin["executables"])
        if "executables" in ov and ov.get("executables") is not None:
            for e in _collect_executables(command, ov.get("executables")):
                if e not in exes:
                    exes.append(e)
        else:
            cmd_exes = _collect_executables(command)
            for e in cmd_exes:
                if e not in exes:
                    exes.append(e)
        return {
            "name": name,
            "label": str(ov.get("label") or builtin["label"]),
            "emoji": str(ov.get("emoji") if ov.get("emoji") is not None else builtin["emoji"]),
            "ascii_badge": str(ov.get("ascii_badge") if ov.get("ascii_badge") is not None else builtin["ascii_badge"]),
            "command": command,
            "args": args,
            "executables": tuple(exes),
            "detection_mode": _normalize_detection_mode(
                ov.get("detection_mode"), default=str(builtin["detection_mode"])
            ),
            "idle_bg": str(ov.get("idle_bg") if ov.get("idle_bg") is not None else builtin["idle_bg"]),
            "working_bg": str(ov.get("working_bg") if ov.get("working_bg") is not None else builtin["working_bg"]),
            "fg": str(ov.get("fg") if ov.get("fg") is not None else builtin["fg"]),
            "builtin": True,
        }

    command = _normalize_command_list(ov.get("command"), [name] if name else [])
    raw_args = ov.get("args") if isinstance(ov.get("args"), (list, tuple)) else []
    args = [str(a) for a in raw_args]
    exes = _collect_executables(command, ov.get("executables"), fallback=name)
    return {
        "name": name,
        "label": str(ov.get("label") or name),
        "emoji": str(ov.get("emoji") if ov.get("emoji") is not None else "⚪"),
        "ascii_badge": str(
            ov.get("ascii_badge")
            if ov.get("ascii_badge") is not None
            else (name[:3].upper() if name else "")
        ),
        "command": command,
        "args": args,
        "executables": exes,
        "detection_mode": _normalize_detection_mode(
            ov.get("detection_mode"), default="generic_watcher"
        ),
        "idle_bg": str(ov.get("idle_bg") if ov.get("idle_bg") is not None else "#111318"),
        "working_bg": str(ov.get("working_bg") if ov.get("working_bg") is not None else "#181C24"),
        "fg": str(ov.get("fg") if ov.get("fg") is not None else ""),
        "builtin": False,
    }


def default_agent_entries(*, include_hooks: bool = True) -> dict[str, dict[str, Any]]:
    """Return clean ``config['agents']`` defaults for built-in harnesses."""
    entries: dict[str, dict[str, Any]] = {}
    for name, spec in HARNESS_REGISTRY.items():
        if not include_hooks and spec.get("detection_mode") == "hooks":
            continue
        entries[name] = {
            "command": list(spec["command"]),
            "args": list(spec["args"]),
            "label": str(spec["label"]),
            "emoji": str(spec["emoji"]),
            "ascii_badge": str(spec["ascii_badge"]),
            "idle_bg": str(spec["idle_bg"]),
            "working_bg": str(spec["working_bg"]),
            "fg": str(spec["fg"]),
        }
    return entries


def all_agent_executables(cfg: dict[str, Any] | None = None) -> frozenset[str]:
    """Return lowercase executable basenames from ``HARNESS_REGISTRY`` and ``cfg['agents']``."""
    exes: set[str] = set()
    for name, spec in HARNESS_REGISTRY.items():
        for exe in spec.get("executables", ()):
            base = os.path.basename(str(exe).strip()).lower()
            if base:
                exes.add(base)
        for exe in _collect_executables(list(spec.get("command") or []), fallback=name):
            exes.add(exe)

    agents = (cfg or {}).get("agents", {})
    if isinstance(agents, dict):
        for agent_name, agent_cfg in agents.items():
            if not isinstance(agent_cfg, dict):
                continue
            command = _normalize_command_list(agent_cfg.get("command"), [str(agent_name)])
            for exe in _collect_executables(
                command, agent_cfg.get("executables"), fallback=str(agent_name)
            ):
                exes.add(exe)

    return frozenset(exes)


def get_harness_spec(
    name_or_exec: str, cfg: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Resolve a harness name, executable, or alias to its normalized spec dict."""
    raw = str(name_or_exec or "").strip()
    agents = (cfg or {}).get("agents", {})
    agents_map: dict[str, dict[str, Any]] = (
        {str(k): v for k, v in agents.items() if isinstance(v, dict)}
        if isinstance(agents, dict)
        else {}
    )
    lower_agents = {k.lower(): (k, v) for k, v in agents_map.items()}

    if not raw:
        return _build_spec("", None, None)

    key = raw.lower()

    # 1. Exact harness name match in cfg["agents"] or HARNESS_REGISTRY.
    if key in HARNESS_REGISTRY:
        ov = lower_agents.get(key, (key, None))[1]
        return _build_spec(key, HARNESS_REGISTRY[key], ov)
    if key in lower_agents:
        orig_name, ov = lower_agents[key]
        return _build_spec(orig_name, None, ov)

    # 2. Extract executable basename when passed a path or command string.
    tokens = _strip_env_prefix(_split_command_tokens(raw))
    exe = os.path.basename(tokens[0]).lower() if tokens else os.path.basename(raw).lower()

    if exe in HARNESS_REGISTRY:
        ov = lower_agents.get(exe, (exe, None))[1]
        return _build_spec(exe, HARNESS_REGISTRY[exe], ov)

    # 3. Match executable against built-in HARNESS_REGISTRY executables (e.g. cursor-agent/agent).
    for b_name, b_spec in HARNESS_REGISTRY.items():
        b_exes = _collect_executables(
            list(b_spec["command"]), b_spec.get("executables"), fallback=b_name
        )
        if key in b_exes or exe in b_exes:
            ov = lower_agents.get(b_name, (b_name, None))[1]
            return _build_spec(b_name, b_spec, ov)

    # 4. Match executable against custom cfg["agents"] entries.
    for orig_name, ov in agents_map.items():
        lower_name = orig_name.lower()
        builtin = HARNESS_REGISTRY.get(lower_name)
        default_cmd = list(builtin["command"]) if builtin else [orig_name]
        cmd = _normalize_command_list(ov.get("command"), default_cmd)
        exes = _collect_executables(cmd, ov.get("executables"), fallback=orig_name)
        if exe in exes or (builtin is None and key in exes):
            target_name = lower_name if builtin else orig_name
            return _build_spec(target_name, builtin, ov)

    # 5. Built-in short aliases (cc, cdx, oc, antigravity, etc.).
    alias_target = _BUILTIN_ALIASES.get(key) or _BUILTIN_ALIASES.get(exe)
    if alias_target and alias_target in HARNESS_REGISTRY:
        ov = lower_agents.get(alias_target, (alias_target, None))[1]
        return _build_spec(alias_target, HARNESS_REGISTRY[alias_target], ov)

    # 6. Unknown/custom ad-hoc agent name falls back to generic_watcher.
    fallback_name = exe if ("/" in raw or " " in raw) and exe else raw
    return _build_spec(fallback_name, None, None)


def uses_generic_watcher(
    agent_name: str | None, cfg: dict[str, Any] | None = None
) -> bool:
    """Return True when ``agent_name`` relies on the hookless generic screen-diff watcher."""
    cleaned = str(agent_name or "").strip()
    if not cleaned or cleaned == "-":
        return False
    spec = get_harness_spec(cleaned, cfg)
    return spec.get("detection_mode") == "generic_watcher"


def _resolve_binary(
    spec: dict[str, Any],
    which_fn: Callable[[str], str | None],
) -> str | None:
    candidates: list[str] = []
    cmd = spec.get("command") or []
    if cmd and str(cmd[0]).strip():
        candidates.append(str(cmd[0]).strip())
    for exe in spec.get("executables") or ():
        s = str(exe).strip()
        if s and s not in candidates:
            candidates.append(s)

    for candidate in candidates:
        resolved = which_fn(candidate)
        if resolved:
            return str(resolved)
    return None


def list_harnesses(
    cfg: dict[str, Any] | None = None,
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> list[dict[str, Any]]:
    """Return ordered built-in and configured custom harnesses with install status."""
    resolver = which_fn or shutil.which
    agents = (cfg or {}).get("agents", {})
    agents_map: dict[str, dict[str, Any]] = (
        {str(k): v for k, v in agents.items() if isinstance(v, dict)}
        if isinstance(agents, dict)
        else {}
    )
    lower_agents = {k.lower(): (k, v) for k, v in agents_map.items()}

    ordered_names: list[str] = list(HARNESS_REGISTRY.keys())
    custom_names = sorted(
        (orig for orig in agents_map if orig.lower() not in HARNESS_REGISTRY),
        key=str.lower,
    )
    ordered_names.extend(custom_names)

    results: list[dict[str, Any]] = []
    for name in ordered_names:
        if name in HARNESS_REGISTRY:
            ov = lower_agents.get(name, (name, None))[1]
            spec = _build_spec(name, HARNESS_REGISTRY[name], ov)
        else:
            spec = _build_spec(name, None, agents_map[name])
        resolved_bin = _resolve_binary(spec, resolver)
        results.append(
            {
                "name": spec["name"],
                "label": spec["label"],
                "emoji": spec["emoji"],
                "ascii_badge": spec["ascii_badge"],
                "command": list(spec["command"]),
                "args": list(spec["args"]),
                "executables": list(spec["executables"]),
                "detection_mode": spec["detection_mode"],
                "installed": bool(resolved_bin),
                "resolved_bin": resolved_bin,
                "builtin": spec["builtin"],
            }
        )
    return results


def _normalize_screen_lines(raw_text: str) -> list[str]:
    """Strip ANSI escapes, collapse CR overwrites, and return non-empty lines."""
    from panemog.peek import strip_ansi

    plain = strip_ansi(raw_text or "")
    lines: list[str] = []
    for raw_line in plain.replace("\r\n", "\n").split("\n"):
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p.strip()]
            line = parts[-1].rstrip() if parts else ""
        else:
            line = raw_line.rstrip()
        if line.strip():
            lines.append(line)
    return lines


def _strip_box_edges(line: str) -> str:
    text = line.strip()
    while text and text[0] in _BOX_EDGE_CHARS:
        text = text[1:].lstrip()
    while text and text[-1] in _BOX_EDGE_CHARS:
        text = text[:-1].rstrip()
    return text


def _strip_cursor(text: str) -> str:
    return text.rstrip(_CURSOR_CHARS + " \t")


def _is_divider_line(line: str) -> bool:
    stripped = _strip_box_edges(line)
    if not stripped:
        return True
    compact = "".join(ch for ch in stripped if not ch.isspace())
    return bool(compact) and all(ch in _DIVIDER_CHARS for ch in compact)


def _is_bare_prompt_line(line: str) -> bool:
    cleaned = _strip_cursor(_strip_box_edges(line))
    if not cleaned:
        return False
    if _BARE_PROMPT_RE.match(cleaned):
        return True
    m = _USER_PROMPT_LINE_RE.match(cleaned)
    if m and _PLACEHOLDER_PROMPT_RE.match(m.group(1).strip()):
        return True
    return False


def _extract_user_prompt(recent: list[str]) -> str:
    """Extract the most recent non-placeholder user prompt line if visible."""
    candidate = ""
    for line in recent:
        cleaned = _strip_cursor(_strip_box_edges(line))
        if not cleaned or _is_divider_line(cleaned):
            continue
        m = _USER_PROMPT_LINE_RE.match(cleaned)
        if not m:
            continue
        body = " ".join(m.group(1).strip().split())
        if not body or _PLACEHOLDER_PROMPT_RE.match(body):
            continue
        first_tok = body.split()[0].lower()
        if first_tok in _IGNORED_HINT_COMMANDS:
            continue
        if len(body) < 2 or not any(ch.isalnum() for ch in body):
            continue
        candidate = body[:200]
    return candidate


def _find_waiting_line(recent: list[str]) -> str:
    """Return the matching permission/confirmation prompt line from bottom lines, or ''."""
    tail = recent[-10:]
    for line in reversed(tail):
        cleaned = _strip_cursor(_strip_box_edges(line))
        if not cleaned or _is_divider_line(cleaned):
            continue
        if _PERMISSION_FALSE_POSITIVE_RE.search(cleaned):
            continue
        if _WAITING_RE.search(cleaned):
            return cleaned
    return ""


def _clean_waiting_hint(line: str) -> str:
    cleaned = re.sub(r"\[\s*[yY]\s*/\s*[nN]\s*\]|\(\s*[yY]\s*/\s*[nN]\s*\)", "", line)
    cleaned = re.sub(r"\[\s*yes\s*/\s*no\s*\]|\(\s*yes\s*/\s*no\s*\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = " ".join(cleaned.strip().split())
    return cleaned[:200]


def _has_active_progress(recent: list[str]) -> bool:
    """Detect live spinners, cancel hints, or active status lines near the bottom."""
    at_prompt = _is_at_input_prompt(recent)
    window = recent[-3:] if at_prompt else recent[-5:]
    for line in window:
        cleaned = _strip_box_edges(line)
        if not cleaned:
            continue
        if (
            _BRAILLE_SPINNER_RE.search(cleaned)
            or _ACTIVE_CANCEL_RE.search(cleaned)
            or _ACTIVE_ELLIPSIS_RE.search(cleaned)
        ):
            return True
        if not at_prompt and (
            _ACTIVE_STATUS_LINE_RE.match(cleaned)
            or _ACTIVE_RUNNING_RE.search(cleaned)
        ):
            return True
    return False


def _is_at_input_prompt(recent: list[str]) -> bool:
    """Return True if the bottom non-divider line(s) show an idle input prompt."""
    non_div = [ln for ln in recent[-4:] if not _is_divider_line(ln)]
    if not non_div:
        return False
    if _is_bare_prompt_line(non_div[-1]):
        return True
    if (
        len(non_div) >= 2
        and _SHORTCUT_FOOTER_RE.search(_strip_box_edges(non_div[-1]))
        and not _ACTIVE_CANCEL_RE.search(non_div[-1])
        and _is_bare_prompt_line(non_div[-2])
    ):
        return True
    return False


def _is_fresh_screen(recent: list[str]) -> bool:
    """Return True when the screen is empty or a newly launched welcome screen."""
    if not recent:
        return True
    if _find_waiting_line(recent) or _extract_user_prompt(recent):
        return False

    remaining = [
        _strip_box_edges(ln)
        for ln in recent
        if not _is_divider_line(ln) and not _is_bare_prompt_line(ln)
    ]
    remaining = [ln for ln in remaining if ln]
    if not remaining:
        return True

    # Never call active progress screens fresh.
    for ln in remaining[-5:]:
        if (
            _BRAILLE_SPINNER_RE.search(ln)
            or _ACTIVE_CANCEL_RE.search(ln)
            or _ACTIVE_STATUS_LINE_RE.match(ln)
            or _ACTIVE_ELLIPSIS_RE.search(ln)
            or _ACTIVE_RUNNING_RE.search(ln)
        ):
            return False

    if len(remaining) <= 14:
        welcome_hits = sum(
            1
            for ln in remaining
            if _WELCOME_HINT_RE.search(ln) or _SHORTCUT_FOOTER_RE.search(ln)
        )
        if welcome_hits > 0:
            return True

    return False


def analyze_pane_screen(
    screen_text: str,
    *,
    prev_text: str = "",
    unchanged_polls: int = 0,
) -> tuple[str, str]:
    """Classify a hookless agent pane's screen state into ``(status, topic_hint)``.

    States returned: ``'fresh'``, ``'working'``, ``'waiting'``, or ``'idle'``.
    """
    cur_lines = _normalize_screen_lines(screen_text)
    prev_lines = _normalize_screen_lines(prev_text) if prev_text else []
    cur_norm = "\n".join(cur_lines)
    prev_norm = "\n".join(prev_lines)
    content_changed = cur_norm != prev_norm

    recent = cur_lines[-30:]
    topic_hint = _extract_user_prompt(recent)

    waiting_line = _find_waiting_line(recent)
    if waiting_line:
        return ("waiting", topic_hint or _clean_waiting_hint(waiting_line))

    if _is_fresh_screen(recent):
        return ("fresh", "")

    if unchanged_polls >= 2:
        return ("idle", topic_hint)

    if _has_active_progress(recent):
        return ("working", topic_hint)

    if _is_at_input_prompt(recent):
        return ("idle", topic_hint)

    if content_changed and unchanged_polls == 0:
        return ("working", topic_hint)

    if 0 < unchanged_polls < 2:
        return ("working", topic_hint)

    return ("idle", topic_hint)


def _format_term_id(pane_id: str | int | None) -> str:
    norm = normalize_pane_id(pane_id or "")
    return f"terminal_{norm}" if norm else ""


def _default_pane_title(cfg: dict[str, Any], agent: str, cwd: str) -> str:
    spec = get_harness_spec(agent, cfg)
    label = str(spec.get("label") or agent)
    if cwd:
        p = Path(cwd)
        if p != Path.home() and p.name:
            return f"{label} · {p.name}"[:24]
    return label


def _summarize_topic_hint(
    cfg: dict[str, Any],
    topic_hint: str,
    cwd: str,
) -> tuple[str, str]:
    """Summarize ``topic_hint`` via ``panemog.summarizer`` without network blocking."""
    hint = (topic_hint or "").strip()
    if not hint:
        return "", "none"
    sum_cfg = cfg.get("summarizer", {}) if isinstance(cfg, dict) else {}
    max_words = int(sum_cfg.get("max_words", 3) or 3)
    max_chars = int(sum_cfg.get("max_chars", 24) or 24)

    try:
        from panemog import summarizer as _summarizer

        summarize_prompt = getattr(_summarizer, "summarize_prompt", None)
        if callable(summarize_prompt):
            res = summarize_prompt(cfg, hint, cwd=cwd)
            if isinstance(res, tuple) and res:
                title = str(res[0] or "").strip()
                src = str(res[1] or "llm") if len(res) > 1 else "llm"
                if title:
                    return title, src
            elif isinstance(res, str) and res.strip():
                return res.strip(), "llm"

        title = _summarizer.heuristic_title(
            hint, cwd=cwd, max_words=max_words, max_chars=max_chars
        )
        if title:
            return title, "heuristic"
        cleaned = _summarizer.clean_words(hint, max_words=max_words, max_chars=max_chars)
        if cleaned:
            return cleaned, "heuristic"
    except Exception:
        pass
    return "", "none"


def _parse_pane_wrapper_args(tokens: list[str]) -> tuple[str, str]:
    """Extract ``(--agent, --cwd)`` from ``mog _pane`` / ``python -m panemog _pane``."""
    agent_val = ""
    cwd_val = ""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--agent" and i + 1 < len(tokens):
            agent_val = tokens[i + 1].strip()
            i += 2
            continue
        if tok == "--cwd" and i + 1 < len(tokens):
            cwd_parts = [tokens[i + 1]]
            i += 2
            while i < len(tokens) and not tokens[i].startswith("--"):
                cwd_parts.append(tokens[i])
                i += 1
            cwd_val = " ".join(cwd_parts).strip()
            continue
        i += 1
    return agent_val, cwd_val


def detect_harness_from_command(
    raw_command: Any,
    cfg: dict[str, Any] | None = None,
) -> tuple[str, str] | None:
    """Return ``(agent_name, cwd)`` if ``raw_command`` runs a known agent harness."""
    tokens = _strip_env_prefix(_split_command_tokens(raw_command))
    if not tokens:
        return None
    exe = os.path.basename(tokens[0]).lower()

    if exe in _MOG_EXECUTABLES and len(tokens) >= 2 and tokens[1] == "_pane":
        agent_val, cwd_val = _parse_pane_wrapper_args(tokens[2:])
        if agent_val:
            spec = get_harness_spec(agent_val, cfg)
            return spec["name"], cwd_val
        return None

    if _PYTHON_EXE_RE.match(exe):
        for idx in range(1, len(tokens) - 2):
            if tokens[idx] == "-m" and tokens[idx + 1] == "panemog" and tokens[idx + 2] == "_pane":
                agent_val, cwd_val = _parse_pane_wrapper_args(tokens[idx + 3 :])
                if agent_val:
                    spec = get_harness_spec(agent_val, cfg)
                    return spec["name"], cwd_val
                return None

    if exe in all_agent_executables(cfg):
        spec = get_harness_spec(exe, cfg)
        return spec["name"], ""
    return None


def _emit_transition_side_effects(
    cfg: dict[str, Any],
    session: str,
    pane_id: str,
    agent: str,
    state: dict[str, Any],
    prev_status: str,
    new_status: str,
    prev_since: Any,
    *,
    now: float,
    cwd: str,
    is_focused: bool,
) -> None:
    """Trigger history, alerts, and Atari SFX safely on status transitions."""
    try:
        from panemog import history as _history

        if prev_status == "waiting" and new_status == "working":
            _history.record_state_event(
                session, pane_id, agent, "waiting_resolved", state,
                since=prev_since, now=now, cwd=cwd,
            )
        elif prev_status in ("working", "waiting") and new_status == "idle":
            _history.record_state_event(
                session, pane_id, agent, "turn_done", state,
                since=prev_since, now=now, cwd=cwd,
            )
        elif prev_status != "fresh" and new_status == "fresh":
            _history.record_state_event(
                session, pane_id, agent, "cleared", state,
                since=prev_since, now=now, cwd=cwd,
            )
    except Exception:
        pass

    alert_mode: str | None = None
    if new_status == "waiting" and prev_status != "waiting":
        alert_mode = "waiting"
    elif prev_status in ("working", "waiting") and new_status == "idle":
        alert_mode = "done"

    if alert_mode is None:
        return

    try:
        from panemog import alerts as _alerts

        alert_fn = getattr(_alerts, "maybe_trigger_alert", None) or getattr(
            _alerts, "trigger_alert", None
        )
        if callable(alert_fn):
            alert_fn(
                cfg,
                session,
                pane_id,
                alert_mode,
                agent=agent,
                title=str(state.get("title") or ""),
                is_focused=is_focused,
            )
    except Exception:
        pass

    try:
        from panemog import atari_sfx as _atari_sfx

        if alert_mode == "waiting":
            _atari_sfx.play_cue("waiting", cfg)
        else:
            _atari_sfx.play_cue("done", cfg, agent=agent)
    except Exception:
        pass


def poll_generic_watcher_panes(
    session: str,
    cfg: dict[str, Any],
    *,
    now: float | None = None,
    dump_fn: Callable[[str, str], str] | None = None,
    list_panes_fn: Callable[[str], list[dict[str, Any]]] | None = None,
) -> list[str]:
    """Poll hookless ``generic_watcher`` panes via screen-diff and update pane states."""
    ts = time.time() if now is None else float(now)
    dumper = dump_fn or dump_screen
    lister = list_panes_fn or list_panes

    try:
        live_panes_raw = lister(session) or []
    except Exception:
        live_panes_raw = []

    live_by_norm: dict[str, dict[str, Any]] = {}
    for p in live_panes_raw:
        if not isinstance(p, dict) or p.get("is_plugin") or p.get("is_suppressed"):
            continue
        raw_id = p.get("id")
        if raw_id is None:
            continue
        norm_id = normalize_pane_id(raw_id)
        if norm_id:
            live_by_norm[norm_id] = p

    candidates: dict[str, tuple[str, dict[str, Any], bool]] = {}
    seen_norms: set[str] = set()

    for st in list_pane_states(session):
        if not isinstance(st, dict):
            continue
        raw_pid = str(st.get("pane_id") or "").strip()
        norm_id = normalize_pane_id(raw_pid)
        if not norm_id or norm_id in seen_norms:
            continue
        seen_norms.add(norm_id)

        agent = str(st.get("agent") or "").strip()
        # On another machine the hooks may not reach us; the screen always does.
        watched = bool(st.get("remote_watch")) if st.get("machine") else uses_generic_watcher(agent, cfg)
        if not watched:
            continue
        if live_by_norm and norm_id not in live_by_norm:
            continue
        candidates[norm_id] = (raw_pid or norm_id, dict(st), False)

    # Auto-detect untracked generic_watcher panes from live Zellij pane commands.
    fresh_title = str(cfg.get("status", {}).get("fresh_title") or "new session").strip() or "new session"
    for norm_id, pane in live_by_norm.items():
        if norm_id in seen_norms:
            continue
        detected = (
            detect_harness_from_command(pane.get("terminal_command"), cfg)
            or detect_harness_from_command(pane.get("pane_command"), cfg)
        )
        if not detected:
            continue
        det_agent, det_cwd = detected
        if "@" in det_agent or not uses_generic_watcher(det_agent, cfg):
            continue  # a remote pane without saved state has already exited to a shell
        seen_norms.add(norm_id)
        init_state: dict[str, Any] = {
            "pane_id": norm_id,
            "session": session,
            "agent": det_agent,
            "session_id": "",
            "title": fresh_title,
            "title_source": "fresh",
            "status": "fresh",
            "cwd": det_cwd,
            "history": [],
            "updated": ts,
        }
        candidates[norm_id] = (norm_id, init_state, True)

    cache_root = str(state_dir())
    updated_panes: list[str] = []

    for norm_id, (state_pane_id, st, is_new) in candidates.items():
        agent = str(st.get("agent") or "").strip()
        term_id = _format_term_id(state_pane_id) or state_pane_id
        try:
            raw_screen = dumper(session, term_id)
        except Exception as exc:
            log(f"[{session}:{state_pane_id}] generic watcher dump error: {exc!r}")
            continue
        if not isinstance(raw_screen, str):
            raw_screen = str(raw_screen or "")

        prev_status = str(st.get("status") or "fresh")
        if not raw_screen.strip() and prev_status != "fresh" and not is_new:
            # Skip transient empty dump-screen output for already active panes.
            continue

        cur_lines = _normalize_screen_lines(raw_screen)
        cur_norm = "\n".join(cur_lines)
        cur_hash = hashlib.sha1(cur_norm.encode("utf-8", errors="replace")).hexdigest()

        cache_key = (cache_root, session or "default", norm_id)
        cached = _WATCHER_CACHE.get(cache_key)
        if cached is not None:
            prev_hash = str(cached.get("hash") or "")
            prev_text = str(cached.get("text") or "")
            prev_unchanged = int(cached.get("unchanged_polls") or 0)
        else:
            prev_hash = str(st.get("_screen_hash") or "")
            prev_text = ""
            prev_unchanged = int(st.get("_unchanged_polls") or 0)

        if prev_hash and cur_hash == prev_hash:
            unchanged_polls = prev_unchanged + 1
        else:
            unchanged_polls = 0

        _WATCHER_CACHE[cache_key] = {
            "hash": cur_hash,
            "text": cur_norm,
            "unchanged_polls": unchanged_polls,
        }

        new_status, topic_hint = analyze_pane_screen(
            raw_screen,
            prev_text=prev_text,
            unchanged_polls=unchanged_polls,
        )

        cwd = str(st.get("cwd") or "")
        status_changed = new_status != prev_status
        title_updated = False

        if not st.get("title_locked"):
            if new_status == "fresh" and prev_status != "fresh":
                if st.get("title") != fresh_title or st.get("title_source") != "fresh":
                    st["title"] = fresh_title
                    st["title_source"] = "fresh"
                    title_updated = True
            elif st.get("title_source") == "fresh" and topic_hint and new_status != "fresh":
                summarized, sum_source = _summarize_topic_hint(cfg, topic_hint, cwd)
                if summarized and summarized != st.get("title"):
                    st["title"] = summarized
                    st["title_source"] = sum_source
                    title_updated = True
            elif not st.get("title"):
                st["title"] = _default_pane_title(cfg, agent, cwd)
                st["title_source"] = "default"
                title_updated = True

        if not (status_changed or title_updated or is_new):
            continue

        prev_since = st.get("status_since")
        if new_status in ("working", "fresh"):
            st.pop("flash_token", None)
            st.pop("flash_mode", None)
            st.pop("focus_source", None)

        transition_status(st, new_status, now=ts)
        st["updated"] = ts
        st["_screen_hash"] = cur_hash
        st["_unchanged_polls"] = unchanged_polls
        save_pane_state(session, state_pane_id, st)

        apply_pane_appearance(
            cfg,
            session,
            state_pane_id,
            agent,
            new_status,
            str(st.get("title") or ""),
            reset_if_untinted=(new_status in ("fresh", "working", "idle")),
            stalled=is_stalled(cfg, st, now=ts),
            cwd=cwd,
        )

        if status_changed:
            live_pane = live_by_norm.get(norm_id)
            is_focused = bool(live_pane.get("is_focused")) if live_pane else False
            _emit_transition_side_effects(
                cfg,
                session,
                state_pane_id,
                agent,
                st,
                prev_status,
                new_status,
                prev_since,
                now=ts,
                cwd=cwd,
                is_focused=is_focused,
            )

        updated_panes.append(state_pane_id)

    return updated_panes


def cmd_harnesses(args: argparse.Namespace) -> int:
    """CLI handler for ``mog harnesses``."""
    from panemog.config import load_config

    cfg = load_config(getattr(args, "config", None))
    items = list_harnesses(cfg)

    if getattr(args, "json", False):
        print(json.dumps({"harnesses": items, "count": len(items)}, indent=2))
        return 0

    rows: list[dict[str, str]] = []
    for item in items:
        emoji = str(item.get("emoji") or "").strip()
        name = str(item.get("name") or "")
        harness_cell = f"{emoji} {name}".strip() if emoji else name
        cmd_tokens = [str(t) for t in (item.get("command") or [])] + [
            str(a) for a in (item.get("args") or [])
        ]
        rows.append(
            {
                "harness": harness_cell,
                "installed": "yes" if item.get("installed") else "no",
                "detection": str(item.get("detection_mode") or "-"),
                "command": " ".join(cmd_tokens) or "-",
                "path": str(item.get("resolved_bin") or "-"),
            }
        )

    harness_w = max(9, max((len(r["harness"]) for r in rows), default=7) + 2)
    cmd_w = max(9, max((len(r["command"]) for r in rows), default=7) + 2)
    print(
        f"{'HARNESS':<{harness_w}} {'INSTALLED':<10} {'DETECTION':<16} "
        f"{'COMMAND':<{cmd_w}} {'PATH'}"
    )
    for r in rows:
        print(
            f"{r['harness']:<{harness_w}} {r['installed']:<10} {r['detection']:<16} "
            f"{r['command']:<{cmd_w}} {r['path']}"
        )
    return 0
