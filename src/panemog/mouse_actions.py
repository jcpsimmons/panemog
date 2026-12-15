"""Mouse-first cell shortcuts (`mog zoom-at` and `mog clone-at`)."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from panemog import mouse_clear as _mouse_clear
from panemog import zellij as _zellij
from panemog.attention import apply_attention_visual
from panemog.clone_swap import (
    _build_pane_launch_spec,
    _format_dry_run_new_pane_cmd,
    _parse_pane_command_details,
    resolve_source_pane,
)
from panemog.config import load_config
from panemog.mouse_clear import (
    _parse_bool_flag,
    _parse_wh,
    _strip_env_prefix,
    find_pane_at_cell,
    get_macos_mouse_and_window,
    is_agent_pane,
    parse_session_from_title,
    screen_point_to_cell,
)
from panemog.sender import format_terminal_pane_id
from panemog.state import (
    list_pane_states,
    load_pane_state,
    normalize_pane_id,
    pane_state_path,
    save_pane_state,
)
from panemog.timing import is_stalled
from panemog.zellij import (
    focus_pane_id,
    format_resting_pane_title,
    list_panes,
    list_tabs,
    new_pane,
    rename_pane,
    toggle_fullscreen,
)

__all__ = [
    "clone_pane_at",
    "cmd_clone_at",
    "cmd_zoom_at",
    "resolve_pane_at",
    "zoom_pane_at",
]

_ORIG_FIND_PANE_AT_CELL = find_pane_at_cell
_ORIG_GET_MACOS_MOUSE = get_macos_mouse_and_window
_ORIG_PARSE_SESSION = parse_session_from_title
_ORIG_SCREEN_POINT_TO_CELL = screen_point_to_cell

_ORIG_LIST_PANES = list_panes
_ORIG_LIST_TABS = list_tabs
_ORIG_FOCUS_PANE_ID = focus_pane_id
_ORIG_TOGGLE_FULLSCREEN = toggle_fullscreen
_ORIG_NEW_PANE = new_pane
_ORIG_RENAME_PANE = rename_pane


def _call_mouse_clear(
    _fn_name: str, _local_fn: Any, _orig_fn: Any, /, *args: Any, **kwargs: Any
) -> Any:
    fn = _local_fn if _local_fn is not _orig_fn else getattr(_mouse_clear, _fn_name)
    return fn(*args, **kwargs)


def _call_zellij(
    _fn_name: str, _local_fn: Any, _orig_fn: Any, /, *args: Any, **kwargs: Any
) -> Any:
    fn = _local_fn if _local_fn is not _orig_fn else getattr(_zellij, _fn_name)
    return fn(*args, **kwargs)


def _resolve_session_name(
    session: str | None = None,
    *,
    title: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Resolve Zellij session with explicit > title > config > env precedence."""
    explicit = (session or "").strip()
    if explicit:
        return explicit
    title_session = _call_mouse_clear(
        "parse_session_from_title",
        parse_session_from_title,
        _ORIG_PARSE_SESSION,
        title,
    )
    if title_session:
        return str(title_session)
    if cfg is not None:
        return str((cfg.get("grid") or {}).get("session") or "panemog")
    env_session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
    if env_session:
        return env_session
    return str((load_config().get("grid") or {}).get("session") or "panemog")


def _resolve_panemog_bin_local(explicit: str | None = None) -> str:
    """Resolve the `mog` / `panemog` executable path without importing `panemog.cli`."""
    if explicit and explicit.strip():
        return explicit.strip()
    argv0 = sys.argv[0] if sys.argv else ""
    if argv0 and os.path.basename(argv0) in ("mog", "panemog"):
        found = shutil.which(argv0) or (argv0 if os.path.isfile(argv0) else None)
        if found and os.access(found, os.X_OK):
            return str(Path(found).resolve())
    for candidate in (
        shutil.which("mog"),
        str(Path.home() / ".local" / "bin" / "mog"),
        shutil.which("panemog"),
        str(Path.home() / ".local" / "bin" / "panemog"),
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
    return "mog"


def _load_pane_state_with_key(
    session: str,
    raw_id: Any,
    norm_id: str,
    term_id: str,
) -> tuple[dict[str, Any], str]:
    """Load saved pane state dict and return ``(state, state_key)``."""
    if norm_id:
        direct_norm = load_pane_state(session, norm_id)
        if direct_norm:
            return dict(direct_norm), norm_id
    if term_id and term_id != norm_id:
        direct_term = load_pane_state(session, term_id)
        if direct_term:
            return dict(direct_term), term_id

    state_map: dict[str, dict[str, Any]] = {}
    for st in list_pane_states(session):
        if not isinstance(st, dict):
            continue
        st_id = st.get("pane_id")
        st_norm = normalize_pane_id(st_id) if st_id is not None else ""
        if st_norm:
            state_map[st_norm] = st
        if st_id is not None:
            state_map[str(st_id)] = st

    mapped = state_map.get(norm_id) or state_map.get(str(raw_id)) or state_map.get(term_id)
    if mapped:
        key = str(mapped.get("pane_id") or "").strip() or norm_id or term_id
        return dict(mapped), key
    return {}, norm_id or term_id


def _infer_direct_agent(raw_command: Any) -> str | None:
    """Infer an agent name when a pane runs an agent binary directly."""
    if not isinstance(raw_command, str) or not raw_command.strip():
        return None
    try:
        tokens = shlex.split(raw_command.strip())
    except ValueError:
        tokens = raw_command.strip().split()
    tokens = _strip_env_prefix(tokens)
    if not tokens:
        return None
    exe = os.path.basename(tokens[0]).lower()
    if exe in ("agy", "agy-censor"):
        return "agy"
    if exe in ("claude", "codex"):
        return exe
    return None


def _next_slot_from_panes(panes: Sequence[dict[str, Any]], source_pane: dict[str, Any]) -> int:
    """Compute the next 1-based tiled slot number in ``source_pane``'s tab."""
    tab_id = source_pane.get("tab_id")
    tab_pos = source_pane.get("tab_position")
    if tab_id is not None:
        scoped = [p for p in panes if p.get("tab_id") == tab_id]
    elif tab_pos is not None:
        scoped = [p for p in panes if p.get("tab_position") == tab_pos]
    else:
        scoped = list(panes)

    tiled = [
        p
        for p in scoped
        if not p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
    ]
    return len(tiled) + 1


def _strip_done_attention_fields(state: dict[str, Any]) -> bool:
    """Return True and clear ``done`` attention fields in-place when active."""
    is_done = (
        state.get("flash_mode") == "done"
        or state.get("attention") == "done"
    )
    if not is_done:
        return False
    state.pop("flash_token", None)
    state.pop("flash_mode", None)
    state.pop("focus_source", None)
    if state.get("attention") == "done":
        state.pop("attention", None)
    return True


def _clear_done_attention(
    cfg: dict[str, Any],
    session: str,
    pane: dict[str, Any],
    state_entry: dict[str, Any],
    state_key: str,
    norm_id: str,
    term_id: str,
) -> bool:
    """Clear active ``done`` attention state, visual highlight, and title."""
    updated = dict(state_entry)
    if not _strip_done_attention_fields(updated):
        return False

    target_key = state_key or norm_id or term_id
    try:
        save_pane_state(session, target_key, updated)
        alt_key = term_id if target_key == norm_id else norm_id
        if alt_key and alt_key != target_key and pane_state_path(session, alt_key).is_file():
            alt_state = load_pane_state(session, alt_key)
            if _strip_done_attention_fields(alt_state):
                save_pane_state(session, alt_key, alt_state)
    except OSError:
        pass

    cmd_agent, cmd_cwd, _ = _parse_pane_command_details(pane.get("terminal_command"))
    agent = str(updated.get("agent") or cmd_agent or "claude")
    status = str(updated.get("status") or "idle")
    raw_title = str(updated.get("title") or pane.get("title") or "")
    cwd = str(updated.get("cwd") or pane.get("cwd") or cmd_cwd or "")

    try:
        apply_attention_visual(
            cfg,
            session,
            term_id,
            "done",
            active=False,
            agent_name=agent,
            status=status,
        )
    except RuntimeError:
        pass

    try:
        resting = format_resting_pane_title(
            cfg,
            session,
            term_id,
            agent,
            status,
            raw_title,
            stalled=is_stalled(cfg, updated),
            cwd=cwd,
            slot=updated.get("slot"),
        )
        _call_zellij("rename_pane", rename_pane, _ORIG_RENAME_PANE, session, term_id, resting)
    except RuntimeError:
        pass

    return True


def resolve_pane_at(
    session: str | None = None,
    *,
    col: int,
    row: int,
    pid: int | None = None,
    title: str = "",
) -> dict[str, Any] | None:
    """Resolve the visible Zellij pane and saved metadata at cell ``(col, row)``."""
    _ = pid  # Accepted for caller/cursor metadata compatibility.
    if col < 0 or row < 0:
        return None

    resolved_session = _resolve_session_name(session, title=title)
    panes = _call_zellij("list_panes", list_panes, _ORIG_LIST_PANES, resolved_session)
    tabs = _call_zellij("list_tabs", list_tabs, _ORIG_LIST_TABS, resolved_session)
    pane = _call_mouse_clear(
        "find_pane_at_cell",
        find_pane_at_cell,
        _ORIG_FIND_PANE_AT_CELL,
        panes,
        tabs,
        col,
        row,
    )
    if pane is None:
        return None

    raw_id = pane.get("id")
    term_id = format_terminal_pane_id(raw_id)
    norm_id = normalize_pane_id(raw_id)
    state_entry, state_key = _load_pane_state_with_key(
        resolved_session,
        raw_id,
        norm_id,
        term_id,
    )
    pane_title = str(state_entry.get("title") or pane.get("title") or "")
    return {
        "session": resolved_session,
        "col": col,
        "row": row,
        "id": raw_id,
        "pane_id": term_id,
        "norm_id": norm_id,
        "term_id": term_id,
        "title": pane_title,
        "is_agent": is_agent_pane(pane, state_entry or None),
        "is_fullscreen": bool(pane.get("is_fullscreen", False)),
        "is_floating": bool(pane.get("is_floating", False)),
        "is_focused": bool(pane.get("is_focused", False)),
        "state_key": state_key,
        "state": state_entry,
        "pane": pane,
    }


def _extract_target_fields(
    target: dict[str, Any],
    resolved_session: str,
) -> tuple[dict[str, Any], Any, str, str, dict[str, Any], str, str]:
    pane = target.get("pane") if isinstance(target.get("pane"), dict) else target
    raw_id = pane.get("id") if pane.get("id") is not None else target.get("pane_id")
    term_id = str(target.get("term_id") or format_terminal_pane_id(raw_id))
    norm_id = str(
        target.get("norm_id")
        or normalize_pane_id(raw_id if raw_id is not None else term_id)
    )
    state_entry = target.get("state") if isinstance(target.get("state"), dict) else {}
    state_key = str(target.get("state_key") or "").strip()
    if not state_entry and norm_id:
        state_entry, loaded_key = _load_pane_state_with_key(
            resolved_session, raw_id, norm_id, term_id
        )
        state_key = state_key or loaded_key
    pane_title = str(
        target.get("title") or state_entry.get("title") or pane.get("title") or ""
    )
    return pane, raw_id, norm_id, term_id, state_entry, state_key, pane_title


def zoom_pane_at(
    cfg: dict[str, Any] | None,
    *,
    session: str | None = None,
    col: int,
    row: int,
    pid: int | None = None,
    title: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Focus the pane at ``(col, row)``, clear ``done`` attention, and toggle zoom."""
    effective_cfg = cfg if cfg is not None else load_config()
    resolved_session = _resolve_session_name(session, title=title, cfg=effective_cfg)

    def _fail(msg: str, **extra: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "action": "zoom-at",
            "session": resolved_session,
            "col": col,
            "row": row,
            "focused": False,
            "toggled": False,
            "zoomed": False,
            "attention_cleared": False,
            "dry_run": dry_run,
            "error": msg,
        }
        payload.update(extra)
        return payload

    if col < 0 or row < 0:
        return _fail(f"Invalid grid coordinates ({col}, {row}).")

    try:
        target = resolve_pane_at(
            resolved_session, col=col, row=row, pid=pid, title=title
        )
    except RuntimeError as exc:
        return _fail(str(exc))

    if target is None:
        return _fail(
            f"No pane found at cell ({col}, {row}) in session {resolved_session!r}."
        )

    pane, _raw_id, norm_id, term_id, state_entry, state_key, pane_title = (
        _extract_target_fields(target, resolved_session)
    )
    if not term_id:
        return _fail(
            f"Resolved pane at ({col}, {row}) has no valid pane ID.",
            title=pane_title,
        )

    was_fullscreen = bool(pane.get("is_fullscreen", False))
    if dry_run:
        return {
            "ok": True,
            "action": "zoom-at",
            "session": resolved_session,
            "col": col,
            "row": row,
            "pane_id": term_id,
            "term_id": term_id,
            "title": pane_title,
            "was_fullscreen": was_fullscreen,
            "zoomed": False,
            "fullscreen": was_fullscreen,
            "focused": False,
            "toggled": False,
            "attention_cleared": False,
            "dry_run": True,
        }

    try:
        focused = bool(
            _call_zellij(
                "focus_pane_id",
                focus_pane_id,
                _ORIG_FOCUS_PANE_ID,
                resolved_session,
                term_id,
            )
        )
    except RuntimeError as exc:
        return _fail(str(exc), pane_id=term_id, term_id=term_id, title=pane_title)

    if not focused:
        return _fail(
            f"Failed to focus pane {term_id} in session {resolved_session!r}.",
            pane_id=term_id,
            term_id=term_id,
            title=pane_title,
        )

    attention_cleared = _clear_done_attention(
        effective_cfg,
        resolved_session,
        pane,
        state_entry,
        state_key,
        norm_id,
        term_id,
    )

    try:
        toggled = bool(
            _call_zellij(
                "toggle_fullscreen",
                toggle_fullscreen,
                _ORIG_TOGGLE_FULLSCREEN,
                resolved_session,
                term_id,
            )
        )
    except RuntimeError as exc:
        return _fail(
            str(exc),
            pane_id=term_id,
            term_id=term_id,
            title=pane_title,
            focused=True,
            attention_cleared=attention_cleared,
        )

    if not toggled:
        return _fail(
            f"Failed to toggle fullscreen on pane {term_id} in session {resolved_session!r}.",
            pane_id=term_id,
            term_id=term_id,
            title=pane_title,
            focused=True,
            attention_cleared=attention_cleared,
        )

    now_fullscreen = not was_fullscreen
    try:
        from panemog.atari_sfx import play_cue

        play_cue("balance", effective_cfg)
    except Exception:
        pass
    return {
        "ok": True,
        "action": "zoom-at",
        "session": resolved_session,
        "col": col,
        "row": row,
        "pane_id": term_id,
        "term_id": term_id,
        "title": pane_title,
        "was_fullscreen": was_fullscreen,
        "zoomed": now_fullscreen,
        "fullscreen": now_fullscreen,
        "focused": True,
        "toggled": True,
        "attention_cleared": attention_cleared,
        "dry_run": False,
    }


def clone_pane_at(
    cfg: dict[str, Any] | None,
    *,
    session: str | None = None,
    col: int,
    row: int,
    pid: int | None = None,
    title: str = "",
    dry_run: bool = False,
    agent: str | None = None,
    floating: bool = False,
    panemog_bin: str | None = None,
    config_arg: str | None = None,
) -> dict[str, Any]:
    """Inspect the pane at ``(col, row)`` and spawn a clone in the same CWD."""
    effective_cfg = cfg if cfg is not None else load_config(config_arg)
    resolved_session = _resolve_session_name(session, title=title, cfg=effective_cfg)

    def _fail(msg: str, **extra: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "action": "clone-at",
            "session": resolved_session,
            "col": col,
            "row": row,
            "spawned": False,
            "dry_run": dry_run,
            "error": msg,
        }
        payload.update(extra)
        return payload

    if col < 0 or row < 0:
        return _fail(f"Invalid grid coordinates ({col}, {row}).")

    try:
        target = resolve_pane_at(
            resolved_session, col=col, row=row, pid=pid, title=title
        )
    except RuntimeError as exc:
        return _fail(str(exc))

    if target is None:
        return _fail(
            f"No pane found at cell ({col}, {row}) in session {resolved_session!r}."
        )

    pane, _raw_id, norm_id, term_id, state_entry, _state_key, pane_title = (
        _extract_target_fields(target, resolved_session)
    )
    if not term_id:
        return _fail(
            f"Resolved pane at ({col}, {row}) has no valid pane ID.",
            title=pane_title,
        )

    source_states = {norm_id: state_entry} if state_entry and norm_id else {}
    source = resolve_source_pane(
        resolved_session,
        term_id,
        panes=[pane],
        states=source_states,
    )
    cmd_agent, cmd_cwd, _ = _parse_pane_command_details(pane.get("terminal_command"))
    state_agent = str(state_entry.get("agent") or "").strip()
    if state_agent == "-":
        state_agent = ""
    inspected_agent = (
        state_agent
        or cmd_agent
        or _infer_direct_agent(pane.get("terminal_command"))
        or _infer_direct_agent(pane.get("pane_command"))
        or (source["agent"] if source else "agy")
    )
    chosen_agent = (
        agent.strip()
        if isinstance(agent, str) and agent.strip()
        else str(inspected_agent)
    )

    state_cwd = str(state_entry.get("cwd") or "").strip()
    pane_cwd = str(pane.get("cwd") or pane.get("pane_cwd") or "").strip()
    cwd = (
        state_cwd
        or cmd_cwd
        or pane_cwd
        or (str(source["cwd"]) if source else "")
        or os.getcwd()
    )

    try:
        all_panes = _call_zellij("list_panes", list_panes, _ORIG_LIST_PANES, resolved_session)
    except (RuntimeError, StopIteration):
        all_panes = [pane]
    if not all_panes:
        all_panes = [pane]
    slot = _next_slot_from_panes(all_panes, pane)

    resolved_bin = _resolve_panemog_bin_local(panemog_bin)
    cmd, pane_name = _build_pane_launch_spec(
        effective_cfg,
        panemog_bin=resolved_bin,
        agent=chosen_agent,
        slot=slot,
        cwd=cwd,
        config_arg=config_arg,
    )

    if dry_run:
        dry_cmd = _format_dry_run_new_pane_cmd(
            resolved_session,
            cmd,
            cwd=cwd,
            name=pane_name,
            floating=floating,
        )
        return {
            "ok": True,
            "action": "clone-at",
            "session": resolved_session,
            "col": col,
            "row": row,
            "pane_id": term_id,
            "source_pane_id": term_id,
            "cloned_pane_id": None,
            "new_pane_id": None,
            "title": pane_title,
            "agent": chosen_agent,
            "cwd": cwd,
            "slot": slot,
            "pane_name": pane_name,
            "command": cmd,
            "dry_run_command": dry_cmd,
            "floating": floating,
            "spawned": False,
            "dry_run": True,
        }

    ok, pane_id_or_err = _call_zellij(
        "new_pane",
        new_pane,
        _ORIG_NEW_PANE,
        resolved_session,
        cmd,
        cwd=cwd,
        name=pane_name,
        floating=floating,
    )
    if not ok:
        return _fail(
            f"Failed to clone pane {norm_id} as {chosen_agent} in session {resolved_session!r}: "
            f"{pane_id_or_err or 'new-pane failed'}",
            pane_id=term_id,
            source_pane_id=term_id,
            title=pane_title,
            agent=chosen_agent,
            cwd=cwd,
            slot=slot,
        )

    new_id = pane_id_or_err or None
    try:
        from panemog.atari_sfx import play_cue

        play_cue("pane_add", effective_cfg)
    except Exception:
        pass
    return {
        "ok": True,
        "action": "clone-at",
        "session": resolved_session,
        "col": col,
        "row": row,
        "pane_id": term_id,
        "source_pane_id": term_id,
        "cloned_pane_id": new_id,
        "new_pane_id": new_id,
        "title": pane_title,
        "agent": chosen_agent,
        "cwd": cwd,
        "slot": slot,
        "pane_name": pane_name,
        "command": cmd,
        "floating": floating,
        "spawned": True,
        "dry_run": False,
    }


def _parse_optional_pid(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _resolve_target_cell_from_args(
    args: argparse.Namespace,
) -> tuple[tuple[int, int] | None, str | None, int]:
    """Resolve ``(col, row)`` from ``--col/--row`` or ``--from-cursor`` CLI args."""
    from_cursor = bool(getattr(args, "from_cursor", False))
    raw_col = getattr(args, "col", None)
    raw_row = getattr(args, "row", None)

    if from_cursor and (raw_col is not None or raw_row is not None):
        return None, "Cannot combine --from-cursor with --col/--row.", 2

    if from_cursor:
        cols = getattr(args, "cols", None)
        rows = getattr(args, "rows", None)
        pane_wh = _parse_wh(getattr(args, "pane_px", None))
        win_wh = _parse_wh(getattr(args, "win_px", None))
        raw_dpi = getattr(args, "dpi", None)
        dpi = float(raw_dpi) if raw_dpi is not None else 72.0
        tab_bar = _parse_bool_flag(getattr(args, "tab_bar", "0"))
        tab_bar_bottom = _parse_bool_flag(getattr(args, "tab_bar_bottom", "0"))

        if cols is None or rows is None or pane_wh is None or win_wh is None:
            return (
                None,
                "--from-cursor requires --cols, --rows, --pane-px WxH, and --win-px WxH.",
                2,
            )

        cursor_info = _call_mouse_clear(
            "get_macos_mouse_and_window",
            get_macos_mouse_and_window,
            _ORIG_GET_MACOS_MOUSE,
        )
        if cursor_info is None:
            return None, "Could not query macOS cursor or WezTerm window bounds.", 1
        (mx, my), win_rect = cursor_info
        cell = _call_mouse_clear(
            "screen_point_to_cell",
            screen_point_to_cell,
            _ORIG_SCREEN_POINT_TO_CELL,
            mx,
            my,
            win_rect,
            cols=int(cols),
            rows=int(rows),
            pane_px_w=pane_wh[0],
            pane_px_h=pane_wh[1],
            win_px_w=win_wh[0],
            win_px_h=win_wh[1],
            dpi=dpi,
            tab_bar_visible=tab_bar,
            tab_bar_at_bottom=tab_bar_bottom,
        )
        if cell is None:
            return None, "Cursor position is outside terminal grid.", 1
        return cell, None, 0

    if raw_col is None or raw_row is None:
        return None, "Specify --col and --row, or use --from-cursor.", 2
    col = int(raw_col)
    row = int(raw_row)
    if col < 0 or row < 0:
        return None, f"Invalid grid coordinates ({col}, {row}).", 1
    return (col, row), None, 0


def _emit_zoom_result(payload: dict[str, Any], use_json: bool) -> None:
    if use_json:
        print(json.dumps(payload, indent=2))
        return
    if not payload.get("ok"):
        print(f"Error: {payload.get('error') or 'zoom-at failed'}", file=sys.stderr)
        return
    pid = payload.get("pane_id")
    title = payload.get("title")
    suffix = f" ({title})" if title else ""
    if payload.get("dry_run"):
        sess = payload.get("session")
        col = payload.get("col")
        row = payload.get("row")
        print(f"[dry-run] Would focus and toggle zoom on {pid} in {sess} @ ({col}, {row}){suffix}")
    else:
        verb = "Focused and zoomed" if payload.get("zoomed") else "Focused and unzoomed"
        print(f"{verb} {pid}{suffix}")


def _emit_clone_result(payload: dict[str, Any], use_json: bool) -> None:
    if use_json:
        print(json.dumps(payload, indent=2))
        return
    if not payload.get("ok"):
        print(f"Error: {payload.get('error') or 'clone-at failed'}", file=sys.stderr)
        return
    if payload.get("dry_run"):
        print(payload.get("dry_run_command") or "")
        return
    src = normalize_pane_id(str(payload.get("source_pane_id") or payload.get("pane_id") or ""))
    agent = payload.get("agent")
    cwd = payload.get("cwd")
    floating = bool(payload.get("floating", False))
    kind = "floating" if floating else f"slot {payload.get('slot')}"
    pane_desc = payload.get("cloned_pane_id") or kind
    print(f"Cloned pane {src} -> {agent} pane {pane_desc} ({kind}) in {cwd}")


def _parse_common_cli_context(
    args: argparse.Namespace,
) -> tuple[str | None, dict[str, Any], str, str, int | None, bool, bool]:
    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)
    explicit_session = (getattr(args, "session", None) or "").strip() or None
    title = str(getattr(args, "title", None) or "")
    pid = _parse_optional_pid(getattr(args, "pid", None))
    dry_run = bool(getattr(args, "dry_run", False))
    use_json = bool(getattr(args, "json", False))
    session = _resolve_session_name(explicit_session, title=title, cfg=cfg)
    return config_arg, cfg, session, title, pid, dry_run, use_json


def cmd_zoom_at(args: argparse.Namespace) -> int:
    """Execute the ``mog zoom-at`` CLI subcommand."""
    _config_arg, cfg, session, title, pid, dry_run, use_json = (
        _parse_common_cli_context(args)
    )

    cell, err_msg, err_rc = _resolve_target_cell_from_args(args)
    if cell is None:
        _emit_zoom_result(
            {
                "ok": False,
                "action": "zoom-at",
                "session": session,
                "focused": False,
                "toggled": False,
                "zoomed": False,
                "attention_cleared": False,
                "dry_run": dry_run,
                "error": err_msg or "Failed to resolve target cell.",
            },
            use_json,
        )
        return err_rc

    if not dry_run:
        try:
            from panemog.divergence_zoom import is_diverge_3d_active

            if is_diverge_3d_active():
                return 0
        except Exception:
            pass

    col, row = cell
    result = zoom_pane_at(
        cfg,
        session=session,
        col=col,
        row=row,
        pid=pid,
        title=title,
        dry_run=dry_run,
    )
    _emit_zoom_result(result, use_json)
    return 0 if result.get("ok") else 1


def cmd_clone_at(
    args: argparse.Namespace,
    *,
    panemog_bin: str | None = None,
    balance_fn: Callable[[argparse.Namespace], Any] | None = None,
) -> int:
    """Execute the ``mog clone-at`` CLI subcommand."""
    config_arg, cfg, session, title, pid, dry_run, use_json = (
        _parse_common_cli_context(args)
    )
    raw_agent = getattr(args, "agent", None)
    agent = raw_agent.strip() if isinstance(raw_agent, str) and raw_agent.strip() else None
    floating = bool(getattr(args, "floating", False))
    no_balance = bool(getattr(args, "no_balance", False))

    cell, err_msg, err_rc = _resolve_target_cell_from_args(args)
    if cell is None:
        _emit_clone_result(
            {
                "ok": False,
                "action": "clone-at",
                "session": session,
                "spawned": False,
                "dry_run": dry_run,
                "error": err_msg or "Failed to resolve target cell.",
            },
            use_json,
        )
        return err_rc

    col, row = cell
    result = clone_pane_at(
        cfg,
        session=session,
        col=col,
        row=row,
        pid=pid,
        title=title,
        dry_run=dry_run,
        agent=agent,
        floating=floating,
        panemog_bin=panemog_bin,
        config_arg=config_arg,
    )
    _emit_clone_result(result, use_json)
    if not result.get("ok"):
        return 1

    if not dry_run and not floating and not no_balance and balance_fn is not None:
        balance_args = argparse.Namespace(
            session=session,
            rows=None,
            cols=None,
            dry_run=False,
            config=config_arg,
        )
        rc = balance_fn(balance_args)
        return rc if isinstance(rc, int) and not isinstance(rc, bool) else 0

    return 0
