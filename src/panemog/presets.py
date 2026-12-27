"""Named workspace presets: schema helpers, TOML persistence, snapshotting, and CLI."""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import tempfile
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from panemog.config import config_path, load_config
from panemog.layout import parse_terminal_command
from panemog.state import list_pane_states
from panemog.zellij import _normalize_pane_id, current_tab_info, list_panes, list_tabs

_PRESET_NAME_RE = re.compile(r"[A-Za-z0-9_-]+")
_BARE_TOML_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
_VALID_FRAME_STYLES = ("full", "titles", "none")


def validate_preset_name(name: str) -> str:
    """Validate that a preset name matches ``[A-Za-z0-9_-]+``."""
    if not isinstance(name, str) or not _PRESET_NAME_RE.fullmatch(name):
        raise ValueError(
            f"Invalid preset name {name!r}; must match [A-Za-z0-9_-]+"
        )
    return name


def list_presets(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the configured ``presets`` mapping from ``cfg``."""
    presets = cfg.get("presets") or {}
    if not isinstance(presets, dict):
        return {}
    return presets


def get_preset(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """Return the preset dictionary for ``name`` or raise ``KeyError``."""
    presets = list_presets(cfg)
    if name not in presets or not isinstance(presets[name], dict):
        raise KeyError(f"Unknown preset: {name!r}")
    return presets[name]


def apply_preset_to_config(
    cfg: dict[str, Any], name: str
) -> tuple[dict[str, Any], list[str] | None, str | None]:
    """Deep-copy ``cfg``, apply preset layout/styling, and return launch overrides.

    Returns ``(updated_cfg, slot_cwds, preset_session)``.
    """
    preset = get_preset(cfg, name)
    updated = copy.deepcopy(cfg)
    grid = updated.setdefault("grid", {})

    if "rows" in preset and preset["rows"] is not None:
        raw_rows = preset["rows"]
        if (
            not isinstance(raw_rows, list)
            or not raw_rows
            or any(
                not isinstance(row, list)
                or not row
                or any(not isinstance(agent, str) or not agent for agent in row)
                for row in raw_rows
            )
        ):
            raise ValueError(
                f"Preset {name!r} has invalid 'rows' (expected non-empty list of agent lists)"
            )
        grid["rows"] = [list(row) for row in raw_rows]

    if "pane_tint" in preset and preset["pane_tint"] is not None:
        grid["pane_tint"] = bool(preset["pane_tint"])

    if "frame_style" in preset and preset["frame_style"] is not None:
        frame_style = str(preset["frame_style"])
        if frame_style not in _VALID_FRAME_STYLES:
            raise ValueError(
                f"Preset {name!r} has invalid frame_style {frame_style!r}"
            )
        grid["frame_style"] = frame_style

    raw_cwds = preset.get("slot_cwds")
    slot_cwds: list[str] | None = None
    if raw_cwds is not None:
        if not isinstance(raw_cwds, list):
            raise ValueError(f"Preset {name!r} has invalid 'slot_cwds' (expected list)")
        if raw_cwds:
            slot_cwds = [str(cwd) for cwd in raw_cwds]

    raw_session = preset.get("session")
    preset_session = (
        str(raw_session).strip()
        if isinstance(raw_session, str) and raw_session.strip()
        else None
    )

    return updated, slot_cwds, preset_session


def _index_pane_states(
    session: str,
    states: list[dict[str, Any]] | dict[Any, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    raw_items: list[tuple[str | None, dict[str, Any]]] = []
    if states is None:
        for item in list_pane_states(session):
            if isinstance(item, dict):
                raw_items.append((None, item))
    elif isinstance(states, dict):
        for key, item in states.items():
            if isinstance(item, dict):
                raw_items.append((str(key), item))
    else:
        for item in states:
            if isinstance(item, dict):
                raw_items.append((None, item))

    indexed: dict[str, dict[str, Any]] = {}
    for key_hint, st in raw_items:
        candidates: list[str] = []
        if key_hint:
            candidates.append(key_hint)
        if st.get("pane_id") is not None:
            candidates.append(str(st["pane_id"]))
        for raw_pid in candidates:
            norm = _normalize_pane_id(raw_pid)
            indexed.setdefault(raw_pid, st)
            indexed.setdefault(norm, st)
            indexed.setdefault(f"terminal_{norm}", st)
    return indexed


def _extract_pane_command_details(
    terminal_command: str | None,
) -> tuple[str | None, str | None]:
    """Extract ``(agent, cwd)`` from a ``mog _pane ...`` terminal command."""
    parsed = parse_terminal_command(terminal_command)
    if parsed is None:
        return None, None
    _, cmd_args = parsed

    is_mog_pane = "_pane" in cmd_args
    scan_args = (
        cmd_args[cmd_args.index("_pane") + 1 :] if is_mog_pane else cmd_args
    )

    agent: str | None = None
    cwd: str | None = None
    i = 0
    while i < len(scan_args):
        tok = scan_args[i]
        if is_mog_pane and tok == "--agent" and i + 1 < len(scan_args):
            agent = scan_args[i + 1].strip() or None
            i += 2
        elif is_mog_pane and tok.startswith("--agent="):
            agent = tok.split("=", 1)[1].strip() or None
            i += 1
        elif tok == "--cwd" and i + 1 < len(scan_args):
            cwd = scan_args[i + 1] or None
            i += 2
        elif tok.startswith("--cwd="):
            cwd = tok.split("=", 1)[1] or None
            i += 1
        else:
            i += 1
    return agent, cwd


def _pane_id_sort_key(raw_id: Any) -> tuple[int, str]:
    if raw_id is None:
        return (1, "")
    norm = _normalize_pane_id(raw_id)
    if norm.isdigit():
        return (0, f"{int(norm):012d}")
    return (1, norm)


def _active_tab_panes(
    session: str, panes: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    if panes is None:
        tab = current_tab_info(session)
        if tab is None:
            tabs = list_tabs(session)
            tab = next((t for t in tabs if t.get("active")), tabs[0] if tabs else None)
        all_panes = list_panes(session)
        if tab is not None and tab.get("tab_id") is not None:
            tid = tab["tab_id"]
            return [p for p in all_panes if p.get("tab_id") == tid]
        if tab is not None and tab.get("position") is not None:
            pos = tab["position"]
            return [p for p in all_panes if p.get("tab_position") == pos]
        return all_panes

    tab_ids = {p.get("tab_id") for p in panes if p.get("tab_id") is not None}
    if len(tab_ids) > 1:
        active_tid = next(
            (
                p.get("tab_id")
                for p in panes
                if p.get("is_focused") and p.get("tab_id") is not None
            ),
            None,
        )
        if active_tid is None:
            active_tid = min(tab_ids, key=lambda x: str(x))
        return [p for p in panes if p.get("tab_id") == active_tid]

    tab_positions = {
        p.get("tab_position") for p in panes if p.get("tab_position") is not None
    }
    if len(tab_positions) > 1:
        active_pos = next(
            (
                p.get("tab_position")
                for p in panes
                if p.get("is_focused") and p.get("tab_position") is not None
            ),
            None,
        )
        if active_pos is None:
            active_pos = min(tab_positions, key=lambda x: str(x))
        return [p for p in panes if p.get("tab_position") == active_pos]

    return list(panes)


def snapshot_active_tab(
    session: str,
    cfg: dict[str, Any],
    *,
    agents_only: bool = False,
    panes: list[dict[str, Any]] | None = None,
    states: list[dict[str, Any]] | dict[Any, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Snapshot the active tab's visual grid rows, agent names, and pane CWDs."""
    resolved_session = session or str(cfg.get("grid", {}).get("session") or "panemog")
    tab_panes = _active_tab_panes(resolved_session, panes)
    terminals = [
        p
        for p in tab_panes
        if not p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
    ]
    state_map = _index_pane_states(resolved_session, states)
    fallback_cwd = os.getcwd()

    by_y: dict[int, list[dict[str, Any]]] = {}
    for p in terminals:
        y = int(p.get("pane_y") or 0)
        by_y.setdefault(y, []).append(p)

    rows: list[list[str]] = []
    slot_cwds: list[str] = []
    for y in sorted(by_y):
        row_panes = sorted(
            by_y[y],
            key=lambda p: (int(p.get("pane_x") or 0), _pane_id_sort_key(p.get("id"))),
        )
        row_agents: list[str] = []
        for p in row_panes:
            raw_id = p.get("id")
            st: dict[str, Any] = {}
            if raw_id is not None:
                pid_str = str(raw_id)
                norm = _normalize_pane_id(pid_str)
                st = (
                    state_map.get(pid_str)
                    or state_map.get(f"terminal_{norm}")
                    or state_map.get(norm)
                    or {}
                )

            cmd_agent, cmd_cwd = _extract_pane_command_details(
                p.get("terminal_command")
            )
            state_agent = (
                str(st["agent"]).strip()
                if isinstance(st.get("agent"), str) and st["agent"].strip()
                else None
            )
            state_cwd = (
                str(st["cwd"])
                if isinstance(st.get("cwd"), str) and st["cwd"]
                else None
            )

            if agents_only and not (state_agent or cmd_agent):
                continue
            from panemog.machines import qualified_agent

            agent = qualified_agent(st, state_agent or cmd_agent or "agy")
            cwd = state_cwd or cmd_cwd or fallback_cwd
            row_agents.append(agent)
            slot_cwds.append(cwd)
        if row_agents:
            rows.append(row_agents)

    return {
        "session": resolved_session,
        "rows": rows,
        "slot_cwds": slot_cwds,
    }


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _stream_on(args: Any, cfg: dict[str, Any]) -> bool:
    """Stream privacy for preset views: args.session, then $ZELLIJ_SESSION_NAME, then config."""
    from panemog.redact import stream_redacted

    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg.get("grid", {}).get("session")
    )
    return stream_redacted(session)


def _stream_preset(preset: dict[str, Any]) -> dict[str, Any]:
    """Copy of ``preset`` with each slot folder replaced; agents and shape stay."""
    from panemog.redact import STREAM_HIDDEN

    out = dict(preset)
    if isinstance(out.get("slot_cwds"), list):
        out["slot_cwds"] = [STREAM_HIDDEN for _ in out["slot_cwds"]]
    return out


def _stream_toml(name: str, preset: dict[str, Any], redacted: bool) -> str:
    text = format_preset_toml(name, preset)
    if redacted and preset.get("slot_cwds"):
        from panemog.redact import STREAM_OFF_HINT

        text = f"# slot folders hidden in stream mode; {STREAM_OFF_HINT}\n{text}"
    return text


def format_preset_toml(name: str, preset: dict[str, Any]) -> str:
    """Format a preset dict as a clean ``[presets.<name>]`` TOML table."""
    validate_preset_name(name)
    lines: list[str] = [f"[presets.{name}]"]

    session = preset.get("session")
    if isinstance(session, str) and session:
        lines.append(f"session = {_toml_str(session)}")

    rows = preset.get("rows")
    if rows is not None:
        if not rows:
            lines.append("rows = []")
        else:
            lines.append("rows = [")
            for row in rows:
                items = ", ".join(_toml_str(str(agent)) for agent in row)
                lines.append(f"  [{items}],")
            lines.append("]")

    slot_cwds = preset.get("slot_cwds")
    if slot_cwds is not None:
        if not slot_cwds:
            lines.append("slot_cwds = []")
        else:
            lines.append("slot_cwds = [")
            for cwd in slot_cwds:
                lines.append(f"  {_toml_str(str(cwd))},")
            lines.append("]")

    if "pane_tint" in preset and preset["pane_tint"] is not None:
        lines.append(f"pane_tint = {'true' if preset['pane_tint'] else 'false'}")

    frame_style = preset.get("frame_style")
    if isinstance(frame_style, str) and frame_style:
        lines.append(f"frame_style = {_toml_str(frame_style)}")

    return "\n".join(lines) + "\n"


def _parse_dotted_toml_key(inner: str) -> list[str] | None:
    keys: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        while i < n and inner[i] in " \t":
            i += 1
        if i >= n:
            return None
        ch = inner[i]
        if ch == '"':
            i += 1
            buf: list[str] = []
            while i < n:
                if inner[i] == "\\" and i + 1 < n:
                    buf.append(inner[i + 1])
                    i += 2
                elif inner[i] == '"':
                    i += 1
                    break
                else:
                    buf.append(inner[i])
                    i += 1
            else:
                return None
            keys.append("".join(buf))
        elif ch == "'":
            i += 1
            start = i
            end = inner.find("'", i)
            if end == -1:
                return None
            keys.append(inner[start:end])
            i = end + 1
        else:
            m = _BARE_TOML_KEY_RE.match(inner, i)
            if not m:
                return None
            keys.append(m.group(0))
            i = m.end()

        while i < n and inner[i] in " \t":
            i += 1
        if i >= n:
            break
        if inner[i] != ".":
            return None
        i += 1
    return keys if keys else None


def _parse_toml_header(line: str) -> tuple[bool, list[str]] | None:
    s = line.rstrip("\r\n").lstrip(" \t")
    if not s.startswith("["):
        return None
    is_array = s.startswith("[[")
    open_len = 2 if is_array else 1
    i = open_len
    n = len(s)
    quote: str | None = None
    while i < n:
        ch = s[i]
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = None
            i += 1
        elif quote == "'":
            if ch == "'":
                quote = None
            i += 1
        else:
            if ch in "\"'":
                quote = ch
                i += 1
            elif ch == "#":
                return None
            elif ch == "]":
                if is_array:
                    if i + 1 < n and s[i + 1] == "]":
                        trailing = s[i + 2 :].lstrip(" \t")
                        if trailing and not trailing.startswith("#"):
                            return None
                        keys = _parse_dotted_toml_key(s[open_len:i])
                        return (True, keys) if keys else None
                    return None
                trailing = s[i + 1 :].lstrip(" \t")
                if trailing and not trailing.startswith("#"):
                    return None
                keys = _parse_dotted_toml_key(s[open_len:i])
                return (False, keys) if keys else None
            else:
                i += 1
    return None


def _scan_toml_headers(lines: list[str]) -> list[tuple[int, bool, list[str]]]:
    headers: list[tuple[int, bool, list[str]]] = []
    in_multiline: str | None = None
    bracket_depth = 0

    for idx, raw_line in enumerate(lines):
        line = raw_line.rstrip("\r\n")
        if in_multiline is None and bracket_depth == 0:
            hdr = _parse_toml_header(line)
            if hdr is not None:
                headers.append((idx, hdr[0], hdr[1]))

        i = 0
        n = len(line)
        while i < n:
            if in_multiline == '"""':
                if line[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if line.startswith('"""', i):
                    while i + 3 < n and line[i + 3] == '"':
                        i += 1
                    i += 3
                    in_multiline = None
                else:
                    i += 1
            elif in_multiline == "'''":
                if line.startswith("'''", i):
                    while i + 3 < n and line[i + 3] == "'":
                        i += 1
                    i += 3
                    in_multiline = None
                else:
                    i += 1
            else:
                ch = line[i]
                if ch == "#":
                    break
                if line.startswith('"""', i):
                    in_multiline = '"""'
                    i += 3
                elif line.startswith("'''", i):
                    in_multiline = "'''"
                    i += 3
                elif ch == '"':
                    i += 1
                    while i < n:
                        if line[i] == "\\" and i + 1 < n:
                            i += 2
                        elif line[i] == '"':
                            i += 1
                            break
                        else:
                            i += 1
                elif ch == "'":
                    i += 1
                    while i < n:
                        if line[i] == "'":
                            i += 1
                            break
                        i += 1
                elif ch in "[{":
                    bracket_depth += 1
                    i += 1
                elif ch in "]}":
                    bracket_depth = max(0, bracket_depth - 1)
                    i += 1
                else:
                    i += 1

    return headers


def _find_preset_section_bounds(lines: list[str], name: str) -> tuple[int, int] | None:
    headers = _scan_toml_headers(lines)
    for pos, (idx, is_array, keys) in enumerate(headers):
        if not is_array and keys == ["presets", name]:
            start = idx
            if pos + 1 < len(headers):
                next_idx = headers[pos + 1][0]
                end = next_idx
                comment_start = next_idx
                while (
                    comment_start > start + 1
                    and lines[comment_start - 1].lstrip().startswith("#")
                ):
                    comment_start -= 1
                if (
                    comment_start < next_idx
                    and comment_start > start + 1
                    and lines[comment_start - 1].strip() == ""
                ):
                    end = comment_start
                return start, end
            return start, len(lines)
    return None


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def save_preset_to_toml(
    config_file: Path, name: str, preset: dict[str, Any]
) -> Path:
    """Insert or replace ``[presets.<name>]`` in ``config_file`` preserving comments."""
    validate_preset_name(name)
    target = Path(config_file)
    section_block = format_preset_toml(name, preset).strip("\n")

    existing = (
        target.read_text(encoding="utf-8").replace("\r\n", "\n")
        if target.is_file()
        else ""
    )
    lines = existing.splitlines(keepends=True)
    bounds = _find_preset_section_bounds(lines, name)

    if bounds is not None:
        start, end = bounds
        prefix = "".join(lines[:start]).rstrip("\n")
        suffix = "".join(lines[end:]).lstrip("\n")
        if prefix:
            last_line = prefix.splitlines()[-1]
            sep = "\n" if last_line.lstrip().startswith("#") else "\n\n"
            new_text = prefix + sep + section_block
        else:
            new_text = section_block
        if suffix:
            new_text += "\n\n" + suffix
    else:
        prefix = existing.rstrip("\n")
        if prefix:
            last_line = prefix.splitlines()[-1]
            sep = "\n" if last_line.lstrip().startswith("#") else "\n\n"
            new_text = prefix + sep + section_block
        else:
            new_text = section_block

    if not new_text.endswith("\n"):
        new_text += "\n"

    tomllib.loads(new_text)
    _atomic_write_text(target, new_text)
    return target


def delete_preset_from_toml(config_file: Path, name: str) -> bool:
    """Remove ``[presets.<name>]`` from ``config_file`` preserving other TOML content."""
    validate_preset_name(name)
    target = Path(config_file)
    if not target.is_file():
        return False

    existing = target.read_text(encoding="utf-8").replace("\r\n", "\n")
    lines = existing.splitlines(keepends=True)
    bounds = _find_preset_section_bounds(lines, name)
    if bounds is None:
        return False

    start, end = bounds
    prefix = "".join(lines[:start]).rstrip("\n")
    suffix = "".join(lines[end:]).lstrip("\n")
    if prefix and suffix:
        new_text = prefix + "\n\n" + suffix
    elif prefix:
        new_text = prefix + "\n"
    elif suffix:
        new_text = suffix
    else:
        new_text = ""

    if new_text and not new_text.endswith("\n"):
        new_text += "\n"

    tomllib.loads(new_text)
    _atomic_write_text(target, new_text)
    return True


def _preset_summary_fields(preset: dict[str, Any]) -> tuple[str, int, str]:
    rows = preset.get("rows") or []
    shape = "+".join(str(len(r)) for r in rows) if rows else "-"
    panes = sum(len(r) for r in rows)
    seen: list[str] = []
    for row in rows:
        for agent in row:
            if agent not in seen:
                seen.append(agent)
    agents = ", ".join(seen) if seen else "-"
    return shape, panes, agents


def cmd_preset(
    args: argparse.Namespace,
    *,
    launch_fn: Callable[[argparse.Namespace], int],
) -> int:
    """Dispatch ``mog preset <save|list|show|delete|run>`` actions."""
    import sys

    action = getattr(args, "preset_action", None)
    if not action:
        preset_parser = getattr(args, "_preset_parser", None)
        if preset_parser is not None:
            preset_parser.print_help()
        else:
            print(
                "Usage: mog preset {save,list,show,delete,run} ...",
                file=sys.stderr,
            )
        return 2

    cfg_override = getattr(args, "config", None)
    cfg_file = config_path(cfg_override)

    if action == "list":
        cfg = load_config(cfg_file)
        presets = list_presets(cfg)
        if getattr(args, "json", False):
            if _stream_on(args, cfg):
                masked = {
                    k: _stream_preset(v) if isinstance(v, dict) else v
                    for k, v in presets.items()
                }
                print(json.dumps({"presets": masked, "redacted": True}, indent=2))
                return 0
            print(json.dumps({"presets": presets}, indent=2))
            return 0
        if not presets:
            print("No presets configured.")
            return 0
        print(f"{'NAME':<14} {'SESSION':<14} {'SHAPE':<8} {'PANES':<6} {'AGENTS'}")
        for name in sorted(presets):
            preset = presets[name]
            if not isinstance(preset, dict):
                continue
            sess = str(preset.get("session") or "-")
            shape, panes, agents = _preset_summary_fields(preset)
            print(f"{name:<14} {sess:<14} {shape:<8} {panes:<6} {agents}")
        return 0

    if action == "show":
        try:
            name = validate_preset_name(args.name)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        cfg = load_config(cfg_file)
        try:
            preset = get_preset(cfg, name)
        except KeyError:
            print(f"Preset {name!r} not found.", file=sys.stderr)
            return 1
        redacted = _stream_on(args, cfg)
        if redacted:
            preset = _stream_preset(preset)
        if getattr(args, "json", False):
            payload = {"name": name, **preset}
            if redacted:
                payload["redacted"] = True
            print(json.dumps(payload, indent=2))
            return 0
        sys.stdout.write(_stream_toml(name, preset, redacted))
        return 0

    if action == "save":
        try:
            name = validate_preset_name(args.name)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        cfg = load_config(cfg_file)
        session = (
            getattr(args, "session", None)
            or os.environ.get("ZELLIJ_SESSION_NAME")
            or cfg["grid"]["session"]
        )
        try:
            preset = snapshot_active_tab(session, cfg)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if not preset.get("rows"):
            print(
                f"No open tiled panes found in active tab for session {session!r}.",
                file=sys.stderr,
            )
            return 1
        if getattr(args, "dry_run", False):
            redacted = _stream_on(args, cfg)
            shown = _stream_preset(preset) if redacted else preset
            sys.stdout.write(_stream_toml(name, shown, redacted))
            return 0
        save_preset_to_toml(cfg_file, name, preset)
        pane_count = sum(len(r) for r in preset["rows"])
        row_count = len(preset["rows"])
        print(
            f"Saved preset {name!r} ({pane_count} panes, {row_count} rows) -> {cfg_file}"
        )
        return 0

    if action == "delete":
        try:
            name = validate_preset_name(args.name)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        if not delete_preset_from_toml(cfg_file, name):
            print(f"Preset {name!r} not found in {cfg_file}.", file=sys.stderr)
            return 1
        print(f"Deleted preset {name!r} from {cfg_file}")
        return 0

    if action == "run":
        try:
            name = validate_preset_name(args.name)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        launch_ns = argparse.Namespace(
            config=cfg_override,
            session=getattr(args, "session", None),
            agents=getattr(args, "agents", None),
            cols=getattr(args, "cols", None),
            cwd=getattr(args, "cwd", None),
            slot_cwd=getattr(args, "slot_cwd", None),
            fresh=bool(getattr(args, "fresh", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
            tint=bool(getattr(args, "tint", False)),
            no_tint=bool(getattr(args, "no_tint", False)),
            preset=name,
        )
        return launch_fn(launch_ns)

    print(f"Unknown preset action: {action!r}", file=sys.stderr)
    return 2
