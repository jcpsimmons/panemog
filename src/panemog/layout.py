"""KDL layout generator for arbitrary NxM Zellij agent grids."""

from __future__ import annotations

import math
import re
import shlex
from pathlib import Path
from typing import Any

from panemog.config import format_pane_title, get_agent_config

_PANE_VALUE_FLAGS = frozenset({
    "--agent",
    "--slot",
    "--cwd",
    "--frame-style",
    "--config",
    "--resume",
    "--attach",
    "--title",
    "--take",
    "--carry",
    "--remote-cwd",
    "--first-prompt",
    "--model",
    "--effort",
})
_PANE_BOOL_FLAGS = frozenset({"--no-agent-context", "--take-now"})
_PANE_FLAG_RE = re.compile(
    r"(?:^|\s)("
    + "|".join(re.escape(f) for f in sorted(_PANE_VALUE_FLAGS | _PANE_BOOL_FLAGS))
    + r")(?=[\s=]|$)"
)
_PANE_SUBCMD_RE = re.compile(r"\s_pane(?=\s|$)")
_REJOIN_VALUE_FLAGS = frozenset({"--cwd", "--title", "--config"})


def kdl_escape(value: str) -> str:
    """Escape a Python string for double-quoted KDL literals."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def render_layout_mousebinds_kdl(cfg: dict[str, Any] | None = None) -> list[str]:
    """Return top-level Zellij ``mousebinds`` KDL lines for panemog session layouts.

    When ``mouse.drag_resize`` is False (the default), overrides Zellij's
    frame-border drag-resize bindings so clicking a border focuses the pane
    instead of resizing it, without affecting non-panemog Zellij sessions.
    """
    mouse_cfg = (cfg or {}).get("mouse", {}) if isinstance(cfg, dict) else {}
    if isinstance(mouse_cfg, dict) and bool(mouse_cfg.get("drag_resize", False)):
        return []
    return [
        "mousebinds {",
        "    shared {",
        '        bind "Left" on="frame" { FocusPane; }',
        '        bind "Ctrl Left" on="frame" { Ignore; }',
        "    }",
        "}",
    ]


def _parse_pane_invocation(raw: str, match: re.Match[str]) -> tuple[str, list[str]] | None:
    """Parse a Zellij ``panemog _pane ...`` command line without mangling flag values."""
    prefix = raw[: match.start()].strip()
    suffix = raw[match.end() :]
    try:
        prefix_parts = shlex.split(prefix)
    except ValueError:
        prefix_parts = prefix.split()
    if not prefix_parts:
        return None
    cmd = prefix_parts[0]
    args = [*prefix_parts[1:], "_pane"]

    matches = list(_PANE_FLAG_RE.finditer(suffix))
    if not matches:
        args.extend(suffix.split())
        return cmd, args

    leading = suffix[: matches[0].start()].strip()
    if leading:
        args.extend(leading.split())

    for idx, m in enumerate(matches):
        flag = m.group(1)
        val_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(suffix)
        segment = suffix[m.end() : val_end]
        if flag in _PANE_BOOL_FLAGS:
            args.append(flag)
            extra = segment.strip()
            if extra:
                args.extend(extra.split())
            continue
        if segment.startswith("="):  # --remote-cwd=... keeps an empty value intact
            args.append(flag + segment)
            continue
        val = segment[1:] if segment.startswith(" ") else segment
        args.extend([flag, val])
    return cmd, args


def parse_terminal_command(
    terminal_command: str | None,
) -> tuple[str, list[str]] | None:
    """Parse Zellij's ``terminal_command`` string into ``(command, args)``.

    Returns ``None`` for default-shell panes (where ``terminal_command`` is empty
    or ``None``). Preserves spaces, quotes, and unicode in ``_pane`` flag values
    (such as ``--cwd``, ``--title``, and ``--config``) emitted by ``panemog _pane``.
    """
    if not terminal_command or not terminal_command.strip():
        return None
    raw = terminal_command.strip()
    pane_match = _PANE_SUBCMD_RE.search(raw)
    if pane_match is not None:
        return _parse_pane_invocation(raw, pane_match)

    try:
        parts = shlex.split(raw)
    except ValueError:
        parts = raw.split()
    if not parts:
        return None
    # Rejoin multi-word values for known flags when followed by another `--flag` or EOL.
    merged: list[str] = []
    i = 0
    while i < len(parts):
        tok = parts[i]
        if tok in _REJOIN_VALUE_FLAGS and i + 1 < len(parts):
            merged.append(tok)
            i += 1
            val_parts = [parts[i]]
            i += 1
            while i < len(parts) and not parts[i].startswith("--"):
                val_parts.append(parts[i])
                i += 1
            merged.append(" ".join(val_parts))
        else:
            merged.append(tok)
            i += 1
    return merged[0], merged[1:]


def balanced_row_counts(
    pane_count: int,
    *,
    rows: int | None = None,
    cols: int | None = None,
) -> list[int]:
    """Compute balanced panes-per-row counts for ``pane_count`` tiled panes.

    Default landscape grid uses ``isqrt(n)`` rows with smaller rows first:
    1->[1], 2->[2], 3->[3], 4->[2, 2], 5->[2, 3], 6->[3, 3], 7->[3, 4],
    8->[4, 4], 9->[3, 3, 3].
    """
    if pane_count < 1:
        raise ValueError("pane_count must be >= 1")
    if rows is not None and cols is not None:
        raise ValueError("Specify at most one of rows or cols")

    if rows is not None:
        if rows < 1:
            raise ValueError("rows must be >= 1")
        num_rows = min(rows, pane_count)
    elif cols is not None:
        if cols < 1:
            raise ValueError("cols must be >= 1")
        num_rows = math.ceil(pane_count / cols)
    else:
        num_rows = math.isqrt(pane_count)

    base, rem = divmod(pane_count, num_rows)
    return [base] * (num_rows - rem) + [base + 1] * rem


def generate_balance_layout_kdl(
    row_counts: list[int],
    *,
    pane_commands: list[tuple[str, list[str]] | None] | None = None,
    pane_cwds: list[str | None] | None = None,
    top_bars: list[tuple[str, int]] | None = None,
    bottom_bars: list[tuple[str, int]] | None = None,
) -> str:
    """Generate a Zellij KDL layout for ``override-layout`` balancing.

    When ``pane_commands`` is supplied, each slot emits matching ``command`` /
    ``args`` so Zellij's ``override-layout`` reuses existing command panes
    (such as ``panemog _pane``) in place instead of spawning fresh shells.
    Zellij 0.46.1 also compares the folder a command was started in, so
    ``pane_cwds`` carries it per slot (None for a pane started without one).
    """
    if not row_counts or any(c < 1 for c in row_counts):
        raise ValueError("row_counts must be a non-empty list of positive integers")

    total = sum(row_counts)
    slots: list[tuple[str, list[str]] | None] = (
        list(pane_commands) if pane_commands is not None else [None] * total
    )
    if len(slots) < total:
        slots.extend([None] * (total - len(slots)))

    def _emit_bar(plugin_url: str, size: int, indent: str) -> list[str]:
        sz = max(1, int(size))
        return [
            f"{indent}pane size={sz} borderless=true {{",
            f'{indent}    plugin location="{kdl_escape(plugin_url)}"',
            f"{indent}}}",
        ]

    slot_idx = 0

    def _emit_pane(indent: str) -> list[str]:
        nonlocal slot_idx
        spec = slots[slot_idx]
        cwd = pane_cwds[slot_idx] if pane_cwds and slot_idx < len(pane_cwds) else None
        slot_idx += 1
        if spec is None:
            return [f"{indent}pane"]
        cmd, cmd_args = spec
        escaped_cmd = kdl_escape(cmd)
        body: list[str] = []
        if cmd_args:
            body.append(f"{indent}    args " + " ".join(f'"{kdl_escape(a)}"' for a in cmd_args))
        if cwd:
            body.append(f'{indent}    cwd "{kdl_escape(cwd)}"')
        if not body:
            return [f'{indent}pane command="{escaped_cmd}"']
        return [f'{indent}pane command="{escaped_cmd}" {{', *body, f"{indent}}}"]

    lines: list[str] = ["layout {"]
    for plugin_url, size in top_bars or []:
        lines.extend(_emit_bar(plugin_url, size, "    "))

    if len(row_counts) == 1:
        count = row_counts[0]
        if count == 1:
            lines.extend(_emit_pane("    "))
        else:
            lines.append('    pane split_direction="vertical" {')
            for _ in range(count):
                lines.extend(_emit_pane("        "))
            lines.append("    }")
    else:
        lines.append('    pane split_direction="horizontal" {')
        for count in row_counts:
            if count == 1:
                lines.extend(_emit_pane("        "))
            else:
                lines.append('        pane split_direction="vertical" {')
                for _ in range(count):
                    lines.extend(_emit_pane("            "))
                lines.append("        }")
        lines.append("    }")

    for plugin_url, size in bottom_bars or []:
        lines.extend(_emit_bar(plugin_url, size, "    "))

    lines.append("}")
    return "\n".join(lines) + "\n"


def generate_layout_kdl(
    cfg: dict[str, Any],
    panemog_bin: str,
    cwd: str | Path | None = None,
    slot_cwds: list[str] | None = None,
    config_override: str | Path | None = None,
) -> str:
    """Generate a Zellij KDL layout matching `cfg['grid']['rows']`."""
    grid = cfg.get("grid", {})
    rows: list[list[str]] = grid.get("rows") or [
        ["agy", "agy", "agy"],
        ["claude", "claude", "claude"],
    ]
    compact_bar = bool(grid.get("compact_bar", True))
    frame_style = str(grid.get("frame_style", "full"))
    default_cwd = str(Path(cwd).expanduser().resolve()) if cwd else str(Path.cwd())

    lines: list[str] = ["layout {"]
    if compact_bar:
        lines.extend(
            [
                "    default_tab_template {",
                "        children",
                '        pane size=1 borderless=true {',
                '            plugin location="compact-bar"',
                "        }",
                "    }",
            ]
        )

    def _emit_row(row_agents: list[str], indent: str, slot_start: int) -> int:
        slot = slot_start
        for agent_name in row_agents:
            agent_cfg = get_agent_config(cfg, agent_name)
            label = agent_cfg.get("label", agent_name)
            pane_title = format_pane_title(cfg, agent_name, "", f"{label} · {slot}")
            pane_cwd = default_cwd
            if slot_cwds and slot - 1 < len(slot_cwds) and slot_cwds[slot - 1]:
                pane_cwd = str(Path(slot_cwds[slot - 1]).expanduser().resolve())

            arg_parts = [
                '"_pane"',
                '"--agent"',
                f'"{kdl_escape(agent_name)}"',
                '"--slot"',
                f'"{slot}"',
                '"--cwd"',
                f'"{kdl_escape(pane_cwd)}"',
            ]
            if slot == 1 and frame_style in ("full", "titles", "none"):
                arg_parts.extend(['"--frame-style"', f'"{kdl_escape(frame_style)}"'])
            if config_override:
                arg_parts.extend(['"--config"', f'"{kdl_escape(str(config_override))}"'])

            lines.append(
                f'{indent}pane name="{kdl_escape(pane_title)}" '
                f'command="{kdl_escape(panemog_bin)}" {{'
            )
            lines.append(f"{indent}    args {' '.join(arg_parts)}")
            lines.append(f'{indent}    cwd "{kdl_escape(pane_cwd)}"')
            lines.append(f"{indent}}}")
            slot += 1
        return slot

    slot = 1
    if len(rows) == 1:
        if len(rows[0]) == 1:
            _emit_row(rows[0], "    ", slot)
        else:
            lines.append('    pane split_direction="vertical" {')
            _emit_row(rows[0], "        ", slot)
            lines.append("    }")
    else:
        lines.append('    pane split_direction="horizontal" {')
        for row in rows:
            if len(row) == 1:
                slot = _emit_row(row, "        ", slot)
            else:
                lines.append('        pane split_direction="vertical" {')
                slot = _emit_row(row, "            ", slot)
                lines.append("        }")
        lines.append("    }")

    lines.append("}")
    mousebinds_lines = render_layout_mousebinds_kdl(cfg)
    if mousebinds_lines:
        lines.append("")
        lines.extend(mousebinds_lines)
    return "\n".join(lines) + "\n"
