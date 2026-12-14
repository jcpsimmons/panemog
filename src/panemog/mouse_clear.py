"""Right-click `/clear` at screen/grid coordinates and WezTerm mouse binding setup."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from panemog.config import load_config
from panemog.harnesses import all_agent_executables
from panemog.sender import format_terminal_pane_id
from panemog.state import list_pane_states, load_pane_state, normalize_pane_id
from panemog.zellij import list_panes, list_tabs, write_bytes, write_chars

WEZTERM_BLOCK_START = "-- BEGIN PANEMOG RIGHT-CLICK CLEAR"
WEZTERM_BLOCK_END = "-- END PANEMOG RIGHT-CLICK CLEAR"

_AGENT_EXECUTABLES = frozenset(
    {"agy", "agy-censor", "claude", "codex", "opencode", "cursor-agent", "agent", "grok"}
)
_MOG_EXECUTABLES = frozenset({"mog", "panemog"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_PYTHON_EXE_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_LUA_RETURN_RE = re.compile(r"^\s*return\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:--.*)?$")
_TITLE_SESSION_RE = re.compile(r"^\s*([^\s|]+)\s+\|")


def _contains_cell(pane: dict[str, Any], col: int, row: int) -> bool:
    """Return True if cell ``(col, row)`` lies inside ``pane`` bounds."""
    raw_x = pane.get("pane_x")
    raw_y = pane.get("pane_y")
    raw_w = pane.get("pane_columns")
    raw_h = pane.get("pane_rows")
    if raw_x is None or raw_y is None or raw_w is None or raw_h is None:
        return False
    try:
        x = int(raw_x)
        y = int(raw_y)
        w = int(raw_w)
        h = int(raw_h)
    except (TypeError, ValueError):
        return False
    if w <= 0 or h <= 0:
        return False
    return x <= col < x + w and y <= row < y + h


def find_pane_at_cell(
    panes: list[dict[str, Any]],
    tabs: list[dict[str, Any]],
    col: int,
    row: int,
) -> dict[str, Any] | None:
    """Find the visible Zellij pane covering cell ``(col, row)`` in the active tab."""
    if not panes:
        return None

    active_tab = next((t for t in tabs if isinstance(t, dict) and t.get("active")), None)
    tab_id: Any = None
    tab_pos: Any = None
    floating_visible = False

    if active_tab is not None:
        tab_id = active_tab.get("tab_id")
        tab_pos = active_tab.get("position")
        floating_visible = bool(active_tab.get("are_floating_panes_visible", False))
    else:
        focused = next(
            (
                p
                for p in panes
                if not p.get("is_plugin")
                and not p.get("is_suppressed")
                and p.get("is_focused")
            ),
            None,
        ) or next((p for p in panes if p.get("is_focused")), None)
        if focused is not None:
            tab_id = focused.get("tab_id")
            tab_pos = focused.get("tab_position")
            floating_visible = bool(focused.get("is_floating", False))
        elif tabs:
            first_tab = tabs[0] if isinstance(tabs[0], dict) else None
            if first_tab is not None:
                tab_id = first_tab.get("tab_id")
                tab_pos = first_tab.get("position")
                floating_visible = bool(
                    first_tab.get("are_floating_panes_visible", False)
                )

    if tab_id is not None and any(p.get("tab_id") is not None for p in panes):
        tab_panes = [p for p in panes if p.get("tab_id") == tab_id]
    elif tab_pos is not None and any(p.get("tab_position") is not None for p in panes):
        tab_panes = [p for p in panes if p.get("tab_position") == tab_pos]
    else:
        tab_panes = list(panes)

    candidates = [
        p
        for p in tab_panes
        if not p.get("is_plugin") and not p.get("is_suppressed")
    ]
    if not candidates:
        return None

    if floating_visible:
        floating = sorted(
            (p for p in candidates if p.get("is_floating")),
            key=lambda p: not bool(p.get("is_focused")),
        )
        for pane in floating:
            if _contains_cell(pane, col, row):
                return pane

    tiled = [p for p in candidates if not p.get("is_floating")]
    fullscreen_tiled = [p for p in tiled if p.get("is_fullscreen")]
    if fullscreen_tiled:
        for pane in fullscreen_tiled:
            if _contains_cell(pane, col, row):
                return pane
        return None

    for pane in tiled:
        if _contains_cell(pane, col, row):
            return pane
    return None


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


def _command_runs_agent(raw_command: Any) -> bool:
    """Return True if a pane's launched command is panemog `_pane` or an agent CLI."""
    if not isinstance(raw_command, str):
        return False
    raw = raw_command.strip()
    if not raw:
        return False
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()
    tokens = _strip_env_prefix(tokens)
    if not tokens:
        return False

    exe = os.path.basename(tokens[0]).lower()
    if exe in (_AGENT_EXECUTABLES | all_agent_executables()):
        return True
    if exe in _MOG_EXECUTABLES:
        return len(tokens) >= 2 and tokens[1] == "_pane"
    if _PYTHON_EXE_RE.match(exe):
        for i in range(1, len(tokens) - 2):
            if tokens[i] == "-m" and tokens[i + 1] == "panemog":
                return tokens[i + 2] == "_pane"
    return False


def is_agent_pane(
    pane: dict[str, Any],
    state_entry: dict[str, Any] | None = None,
) -> bool:
    """Return True if ``pane`` hosts a tracked or launched AI coding agent."""
    if pane.get("is_plugin"):
        return False
    if isinstance(state_entry, dict) and str(state_entry.get("agent") or "").strip():
        return True
    return _command_runs_agent(pane.get("terminal_command")) or _command_runs_agent(
        pane.get("pane_command")
    )


def screen_point_to_cell(
    mouse_x: float,
    mouse_y: float,
    win_rect: tuple[float, float, float, float],
    *,
    cols: int,
    rows: int,
    pane_px_w: float,
    pane_px_h: float,
    win_px_w: float,
    win_px_h: float,
    dpi: float,
    tab_bar_visible: bool = False,
    tab_bar_at_bottom: bool = False,
    pad_left_pt: float | None = None,
    pad_top_pt: float | None = None,
) -> tuple[int, int] | None:
    """Convert macOS global screen coordinates to 0-based ``(col, row)`` terminal cell."""
    if cols <= 0 or rows <= 0 or pane_px_w <= 0 or pane_px_h <= 0:
        return None
    if len(win_rect) != 4:
        return None

    scale = dpi / 72.0 if dpi > 0 else 1.0
    pane_w_pt = pane_px_w / scale
    pane_h_pt = pane_px_h / scale
    cell_w = pane_w_pt / cols
    cell_h = pane_h_pt / rows
    if cell_w <= 0 or cell_h <= 0:
        return None

    win_content_w = win_px_w / scale
    win_content_h = win_px_h / scale
    wx, wy, _ww, wh = win_rect
    titlebar_h = max(0.0, wh - win_content_h)
    tab_h = cell_h if (tab_bar_visible and not tab_bar_at_bottom) else 0.0
    left_pad = (
        pad_left_pt
        if pad_left_pt is not None
        else max(0.0, (win_content_w - pane_w_pt) / 2.0)
    )
    top_pad = (
        pad_top_pt
        if pad_top_pt is not None
        else max(
            0.0,
            (win_content_h - pane_h_pt - (cell_h if tab_bar_visible else 0.0)) / 2.0,
        )
    )

    col = int((mouse_x - (wx + left_pad)) // cell_w)
    row = int((mouse_y - (wy + titlebar_h + tab_h + top_pad)) // cell_h)
    if 0 <= col < cols and 0 <= row < rows:
        return (col, row)
    return None


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


def _select_matching_window(
    windows: Sequence[tuple[int, str, tuple[float, float, float, float]]],
    mx: float,
    my: float,
    owner_hint: str,
) -> tuple[float, float, float, float] | None:
    """Pick the frontmost layer-0 matching window containing ``(mx, my)``, or largest."""
    hint = owner_hint.lower()
    candidates: list[tuple[float, float, float, float]] = []
    for layer, owner, rect in windows:
        if layer != 0:
            continue
        if hint and hint not in owner.lower():
            continue
        _wx, _wy, ww, wh = rect
        if wh < 100 or ww <= 0:
            continue
        candidates.append(rect)

    if not candidates:
        return None

    for wx, wy, ww, wh in candidates:
        if wx <= mx < wx + ww and wy <= my < wy + wh:
            return (wx, wy, ww, wh)

    return max(candidates, key=lambda r: r[2] * r[3])


def _query_macos_cg_detailed() -> (
    tuple[
        tuple[float, float],
        list[tuple[int, str, tuple[float, float, float, float], str]],
    ]
    | None
):
    """Query global cursor position and on-screen windows (including titles) via CoreGraphics."""
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cf = ctypes.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )

    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = _CGPoint
    cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
    cg.CGRectMakeWithDictionaryRepresentation.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_CGRect),
    ]
    cg.CGRectMakeWithDictionaryRepresentation.restype = ctypes.c_bool

    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
    cf.CFArrayGetCount.restype = ctypes.c_long
    cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
    cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
    cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    cf.CFDictionaryGetValue.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringGetLength.argtypes = [ctypes.c_void_p]
    cf.CFStringGetLength.restype = ctypes.c_long
    cf.CFStringGetMaximumSizeForEncoding.argtypes = [ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_long
    cf.CFStringGetCString.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_long,
        ctypes.c_uint32,
    ]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFNumberGetValue.argtypes = [
        ctypes.c_void_p,
        ctypes.c_long,
        ctypes.c_void_p,
    ]
    cf.CFNumberGetValue.restype = ctypes.c_bool

    utf8_enc = 0x08000100
    cf_number_sint64 = 4

    def _make_cfstr(text: str) -> ctypes.c_void_p:
        return cf.CFStringCreateWithCString(None, text.encode("utf-8"), utf8_enc)

    def _read_cfstr(ptr: ctypes.c_void_p) -> str:
        if not ptr:
            return ""
        max_sz = cf.CFStringGetMaximumSizeForEncoding(
            cf.CFStringGetLength(ptr), utf8_enc
        ) + 1
        buf = ctypes.create_string_buffer(max(1, max_sz))
        if cf.CFStringGetCString(ptr, buf, max_sz, utf8_enc):
            return buf.value.decode("utf-8", errors="replace")
        return ""

    refs_to_release: list[ctypes.c_void_p] = []
    try:
        ev = cg.CGEventCreate(None)
        if not ev:
            return None
        refs_to_release.append(ev)
        pt = cg.CGEventGetLocation(ev)

        win_list = cg.CGWindowListCopyWindowInfo(1 | 16, 0)
        if not win_list:
            return None
        refs_to_release.append(win_list)

        k_layer = _make_cfstr("kCGWindowLayer")
        k_owner = _make_cfstr("kCGWindowOwnerName")
        k_name = _make_cfstr("kCGWindowName")
        k_bounds = _make_cfstr("kCGWindowBounds")
        for ref in (k_layer, k_owner, k_name, k_bounds):
            if ref:
                refs_to_release.append(ref)

        windows: list[tuple[int, str, tuple[float, float, float, float], str]] = []
        count = cf.CFArrayGetCount(win_list)
        for idx in range(count):
            entry = cf.CFArrayGetValueAtIndex(win_list, idx)
            if not entry:
                continue
            layer_val = ctypes.c_int64(-1)
            layer_ptr = cf.CFDictionaryGetValue(entry, k_layer)
            if not layer_ptr or not cf.CFNumberGetValue(
                layer_ptr, cf_number_sint64, ctypes.byref(layer_val)
            ):
                continue
            owner = _read_cfstr(cf.CFDictionaryGetValue(entry, k_owner))
            title = _read_cfstr(cf.CFDictionaryGetValue(entry, k_name))
            bounds_ptr = cf.CFDictionaryGetValue(entry, k_bounds)
            rect = _CGRect()
            if bounds_ptr and cg.CGRectMakeWithDictionaryRepresentation(
                bounds_ptr, ctypes.byref(rect)
            ):
                windows.append(
                    (
                        int(layer_val.value),
                        owner,
                        (
                            float(rect.origin.x),
                            float(rect.origin.y),
                            float(rect.size.width),
                            float(rect.size.height),
                        ),
                        title,
                    )
                )

        return (float(pt.x), float(pt.y)), windows
    finally:
        for ref in refs_to_release:
            try:
                cf.CFRelease(ref)
            except Exception:
                pass


def _query_macos_cg() -> (
    tuple[
        tuple[float, float],
        list[tuple[int, str, tuple[float, float, float, float]]],
    ]
    | None
):
    """Query global cursor position and on-screen windows via macOS CoreGraphics."""
    res = _query_macos_cg_detailed()
    if res is None:
        return None
    pt, windows = res
    return pt, [(layer, owner, rect) for layer, owner, rect, _title in windows]


def get_macos_mouse_and_window(
    owner_hint: str = "WezTerm",
) -> tuple[tuple[float, float], tuple[float, float, float, float]] | None:
    """Return ``((mouse_x, mouse_y), (wx, wy, ww, wh))`` on macOS, else ``None``."""
    if sys.platform != "darwin":
        return None
    try:
        res = _query_macos_cg()
    except Exception:
        return None
    if res is None:
        return None
    (mx, my), windows = res
    rect = _select_matching_window(windows, mx, my, owner_hint)
    if rect is None:
        return None
    return (mx, my), rect


def parse_session_from_title(title: str | None) -> str | None:
    """Extract the Zellij session name from a ``<session> | ...`` terminal title."""
    if not title or not isinstance(title, str):
        return None
    # WezTerm prefixes window titles with a tab counter ("[1/2] ") once a window has
    # more than one tab; strip it before matching "<session> | ...".
    title = re.sub(r"^\s*\[\d+/\d+\]\s*", "", title)
    match = _TITLE_SESSION_RE.match(title)
    if not match:
        return None
    session = match.group(1).strip()
    return session or None


def clear_pane_by_id(
    session: str,
    pane_id: int | str,
    *,
    command: str = "/clear",
    delay: float = 0.08,
    clear_line: bool = True,
) -> bool:
    """Clear any draft input and send ``command`` + Enter to ``pane_id``."""
    target_id = format_terminal_pane_id(pane_id)
    if not target_id:
        return False
    try:
        if clear_line and not write_bytes(session, target_id, 21):
            return False
        if command and not write_chars(session, target_id, command):
            return False
        if delay > 0:
            time.sleep(delay)
        if not write_bytes(session, target_id, 13):
            return False
        return True
    except RuntimeError:
        return False


def _parse_wh(raw: str | None) -> tuple[int, int] | None:
    """Parse ``WxH`` pixel dimensions into ``(width, height)``."""
    if not raw or not isinstance(raw, str):
        return None
    parts = raw.strip().lower().split("x")
    if len(parts) != 2:
        return None
    try:
        w = int(parts[0].strip())
        h = int(parts[1].strip())
    except ValueError:
        return None
    if w <= 0 or h <= 0:
        return None
    return w, h


def _parse_bool_flag(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _emit_clear_result(payload: dict[str, Any], use_json: bool) -> None:
    if use_json:
        print(json.dumps(payload, indent=2))
        return
    if payload.get("ok"):
        cmd = payload.get("command")
        pid = payload.get("pane_id")
        title = payload.get("title")
        if payload.get("sent"):
            suffix = f" ({title})" if title else ""
            print(f"Sent {cmd!r} to {pid}{suffix}")
        else:
            sess = payload.get("session")
            col = payload.get("col")
            row = payload.get("row")
            suffix = f" - {title}" if title else ""
            print(f"[dry-run] Would send {cmd!r} to {pid} in {sess} @ ({col}, {row}){suffix}")
    else:
        print(f"Error: {payload.get('error') or 'clear-at failed'}", file=sys.stderr)


def cmd_clear_at(args: argparse.Namespace) -> int:
    """Execute the ``mog clear-at`` CLI subcommand."""
    cfg = load_config(getattr(args, "config", None))
    explicit_session = (getattr(args, "session", None) or "").strip()
    title_session = parse_session_from_title(getattr(args, "title", None))
    session = explicit_session or title_session or str(cfg["grid"]["session"])

    use_json = bool(getattr(args, "json", False))
    command = str(getattr(args, "command", "/clear") or "/clear")
    allow_any = bool(getattr(args, "any", False))
    clear_line = not bool(getattr(args, "no_clear_line", False))
    dry_run = bool(getattr(args, "dry_run", False))

    from_cursor = bool(getattr(args, "from_cursor", False))
    raw_col = getattr(args, "col", None)
    raw_row = getattr(args, "row", None)

    def _fail(msg: str, rc: int = 1, **extra: Any) -> int:
        payload: dict[str, Any] = {
            "ok": False,
            "session": session,
            "command": command,
            "sent": False,
            "error": msg,
        }
        payload.update(extra)
        _emit_clear_result(payload, use_json)
        return rc

    if from_cursor and (raw_col is not None or raw_row is not None):
        return _fail("Cannot combine --from-cursor with --col/--row.", rc=2)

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
            return _fail(
                "--from-cursor requires --cols, --rows, --pane-px WxH, and --win-px WxH.",
                rc=2,
            )

        cursor_info = get_macos_mouse_and_window()
        if cursor_info is None:
            return _fail("Could not query macOS cursor or WezTerm window bounds.")
        (mx, my), win_rect = cursor_info
        cell = screen_point_to_cell(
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
            return _fail("Cursor position is outside terminal grid.")
        col, row = cell
    else:
        if raw_col is None or raw_row is None:
            return _fail("Specify --col and --row, or use --from-cursor.", rc=2)
        col = int(raw_col)
        row = int(raw_row)
        if col < 0 or row < 0:
            return _fail(f"Invalid grid coordinates ({col}, {row}).", col=col, row=row)

    try:
        panes = list_panes(session)
    except RuntimeError as exc:
        return _fail(str(exc), col=col, row=row)
    tabs = list_tabs(session)

    pane = find_pane_at_cell(panes, tabs, col, row)
    if pane is None:
        return _fail(
            f"No pane found at cell ({col}, {row}) in session {session!r}.",
            col=col,
            row=row,
        )

    raw_id = pane.get("id")
    term_id = format_terminal_pane_id(raw_id)
    norm_id = normalize_pane_id(raw_id)

    state_map: dict[str, dict[str, Any]] = {}
    for st in list_pane_states(session):
        if not isinstance(st, dict):
            continue
        st_id = st.get("pane_id")
        st_norm = normalize_pane_id(st_id)
        if st_norm:
            state_map[st_norm] = st
        if st_id is not None:
            state_map[str(st_id)] = st

    state_entry = state_map.get(norm_id) or state_map.get(str(raw_id))
    if not state_entry:
        state_entry = (
            load_pane_state(session, norm_id)
            or load_pane_state(session, term_id)
            or None
        )
    title = str((state_entry or {}).get("title") or pane.get("title") or "")
    agent_ok = is_agent_pane(pane, state_entry)

    if not agent_ok and not allow_any:
        return _fail(
            f"Target pane {term_id} is not an agent pane (pass --any to override).",
            col=col,
            row=row,
            pane_id=term_id,
            title=title,
            is_agent=False,
        )

    if dry_run:
        _emit_clear_result(
            {
                "ok": True,
                "session": session,
                "col": col,
                "row": row,
                "pane_id": term_id,
                "title": title,
                "is_agent": agent_ok,
                "command": command,
                "sent": False,
            },
            use_json,
        )
        return 0

    if not clear_pane_by_id(session, term_id, command=command, clear_line=clear_line):
        return _fail(
            f"Failed to send {command!r} to {term_id}.",
            col=col,
            row=row,
            pane_id=term_id,
            title=title,
            is_agent=agent_ok,
        )

    try:
        from panemog.atari_sfx import play_cue

        play_cue("clear", cfg)
    except Exception:
        pass
    try:
        from panemog.retro_fx import play_crt_clear_fx
        from panemog.scores import record_score_event

        play_crt_clear_fx(session, term_id, cfg)
        record_score_event("clear_pane", cfg=cfg, session=session, pane_id=term_id)
    except Exception:
        pass

    _emit_clear_result(
        {
            "ok": True,
            "session": session,
            "col": col,
            "row": row,
            "pane_id": term_id,
            "title": title,
            "is_agent": agent_ok,
            "command": command,
            "sent": True,
        },
        use_json,
    )
    return 0


def _resolve_default_mog_bin(explicit: str | None = None) -> str:
    """Resolve `mog` binary path for WezTerm config generation."""
    if explicit and explicit.strip():
        return explicit.strip()
    local_bin = Path.home() / ".local" / "bin" / "mog"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    found = shutil.which("mog")
    if found:
        return found
    return "mog"


def _lua_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


_WEZTERM_MOUSE_BINDINGS: tuple[tuple[str, str, str], ...] = (
    ("Right", "NONE", "clear-at"),
    ("Middle", "NONE", "zoom-at"),
    ("Right", "SHIFT", "clone-at"),
)


_WEZTERM_DIV_KEYS: tuple[tuple[str, str], ...] = (
    ("K", "prune"),
    ("Y", "split"),
    ("W", "crown"),
    ("L", "pause"),
    ("V", "zoom-out"),
)


_WEZTERM_ENTER_KEYS: tuple[tuple[str, str], ...] = (
    ("CTRL", r"\x1b[13;5u"),
    ("SHIFT", r"\x1b[13;2u"),
)


def render_wezterm_block(varname: str = "config", mog_bin: str | None = None) -> str:
    """Render the managed WezTerm Lua mouse-shortcuts block."""
    var = varname.strip() or "config"
    resolved_bin = _lua_escape(_resolve_default_mog_bin(mog_bin))
    lines = [
        f"{WEZTERM_BLOCK_START}",
        "-- Mouse-first & Arcade hotkey shortcuts inside Zellij:",
        "--   Right-Click       -> mog clear-at",
        "--   Middle-Click      -> mog zoom-at",
        "--   Shift+Right-Click -> mog clone-at",
        "--   Cmd+Shift+G       -> mog pet game toggle",
        "--   Cmd+E             -> mog eye off (when eye tracking active)",
        "--   Cmd+R             -> mog eye calibrate --if-active (when eye tracking active)",
        "--   Cmd+Shift+M       -> mog eye voice toggle (when eye tracking active)",
        "--   Cmd+Shift+K/Y/W/L/V & Cmd+WheelDown -> mog diverge actions",
        "--   Ctrl+Enter/Shift+Enter -> CSI u passthrough inside Zellij",
        f"{var}.enable_kitty_graphics = true",
        f"{var}.enable_kitty_keyboard = true",
        f"{var}.mouse_bindings = {var}.mouse_bindings or {{}}",
        f"{var}.keys = {var}.keys or {{}}",
    ]
    for mods, seq in _WEZTERM_ENTER_KEYS:
        lines.extend(
            [
                f"table.insert({var}.keys, {{",
                '  key = "Enter",',
                f'  mods = "{mods}",',
                "  action = wezterm.action_callback(function(window, pane)",
                '    if (pane:get_foreground_process_name() or ""):match("zellij$") then',
                f'      window:perform_action(wezterm.action.SendString("{seq}"), pane)',
                "    else",
                f'      window:perform_action(wezterm.action.SendKey({{ key = "Enter", mods = "{mods}" }}), pane)',
                "    end",
                "  end),",
                "})",
            ]
        )
    lines.extend(
        [
            f"table.insert({var}.keys, {{",
        '  key = "G",',
        '  mods = "SUPER|SHIFT",',
        "  action = wezterm.action_callback(function(_window, pane)",
        '    local title = pane:get_title() or ""',
        '    local sess = title:match("^%s*([^%s|]+)%s+|")',
        f'    local cmd = {{ "{resolved_bin}", "pet", "game", "toggle" }}',
        '    if sess and sess ~= "" then',
        '      table.insert(cmd, "-s")',
        "      table.insert(cmd, sess)",
        "    end",
        "    wezterm.background_child_process(cmd)",
        "  end),",
        "})",
        "local function _panemog_eye_active(sess)",
        '  if not sess or sess == "" then',
        "    return false",
        "  end",
        '  local safe = sess:gsub("[^%w%-%_%.]", "")',
        '  if safe == "" then safe = "default" end',
        '  local base = os.getenv("PANEMOG_STATE_DIR") or ((os.getenv("HOME") or "") .. "/.cache/panemog")',
        '  local f = io.open(base .. "/pet/" .. safe .. ".eye.json", "r")',
        "  if not f then return false end",
        '  local txt = f:read("*a") or ""',
        "  f:close()",
        '  local m = txt:match(\'"mode"%s*:%s*"([^"]+)"\')',
        '  return m ~= nil and m ~= "off"',
        "end",
        f"table.insert({var}.keys, {{",
        '  key = "e",',
        '  mods = "SUPER",',
        "  action = wezterm.action_callback(function(window, pane)",
        '    local title = pane:get_title() or ""',
        '    local sess = title:match("^%s*([^%s|]+)%s+|")',
        "    if _panemog_eye_active(sess) then",
        f'      wezterm.background_child_process({{ "{resolved_bin}", "eye", "off", "-s", sess }})',
        "    else",
        '      window:perform_action(wezterm.action.SendKey { key = "e", mods = "SUPER" }, pane)',
        "    end",
        "  end),",
        "})",
        f"table.insert({var}.keys, {{",
        '  key = "r",',
        '  mods = "SUPER",',
        "  action = wezterm.action_callback(function(window, pane)",
        '    local title = pane:get_title() or ""',
        '    local sess = title:match("^%s*([^%s|]+)%s+|")',
        "    if _panemog_eye_active(sess) then",
        f'      wezterm.background_child_process({{ "{resolved_bin}", "eye", "calibrate", "--if-active", "-s", sess }})',
        "    else",
        "      window:perform_action(wezterm.action.ReloadConfiguration, pane)",
        "    end",
        "  end),",
        "})",
        ]
    )
    lines.extend(
        [
            f"table.insert({var}.keys, {{",
            '  key = "M",',
            '  mods = "SUPER|SHIFT",',
            "  action = wezterm.action_callback(function(window, pane)",
            '    local title = pane:get_title() or ""',
            '    local sess = title:match("^%s*([^%s|]+)%s+|")',
            "    if _panemog_eye_active(sess) then",
            f'      wezterm.background_child_process({{ "{resolved_bin}", "eye", "voice", "toggle", "--if-active", "-s", sess }})',
            "    else",
            '      window:perform_action(wezterm.action.SendKey { key = "M", mods = "SUPER|SHIFT" }, pane)',
            "    end",
            "  end),",
            "})",
        ]
    )
    for div_key, div_action in _WEZTERM_DIV_KEYS:
        lines.extend(
            [
                f"table.insert({var}.keys, {{",
                f'  key = "{div_key}",',
                '  mods = "SUPER|SHIFT",',
                "  action = wezterm.action_callback(function(_window, pane)",
                '    local title = pane:get_title() or ""',
                '    local sess = title:match("^%s*([^%s|]+)%s+|")',
                f'    local cmd = {{ "{resolved_bin}", "diverge", "{div_action}" }}',
                '    if sess and sess ~= "" then',
                '      table.insert(cmd, "-s")',
                "      table.insert(cmd, sess)",
                "    end",
                "    wezterm.background_child_process(cmd)",
                "  end),",
                "})",
            ]
        )
    lines.extend(
        [
            f"table.insert({var}.mouse_bindings, {{",
            '  event = { Down = { streak = 1, button = { WheelDown = 1 } } },',
            '  mods = "SUPER",',
            "  mouse_reporting = true,",
            "  action = wezterm.action_callback(function(window, pane)",
            '    local title = pane:get_title() or ""',
            '    local sess = title:match("^%s*([^%s|]+)%s+|")',
            '    if sess and sess:match("^diverge") then',
            f'      wezterm.background_child_process({{ "{resolved_bin}", "diverge", "zoom-out", "-s", sess }})',
            "    else",
            "      window:perform_action(wezterm.action.ScrollByCurrentEventWheelDelta, pane)",
            "    end",
            "  end),",
            "})",
            "local function _panemog_mouse_action(subcmd)",
        "  return wezterm.action_callback(function(window, pane)",
        '    if not ((pane:get_foreground_process_name() or ""):match("zellij$")) then',
        "      return",
        "    end",
        "    local pdims = pane:get_dimensions()",
        "    local wdims = window:get_dimensions()",
        "    local eff = window:effective_config()",
        '    local tab_bar = (eff.enable_tab_bar ~= false) and "1" or "0"',
        '    local tab_bottom = eff.tab_bar_at_bottom and "1" or "0"',
        '    local title = pane:get_title() or ""',
        '    if subcmd == "zoom-at" and title:match("^%s*diverge") then',
        "      return",
        "    end",
        "    wezterm.background_child_process({",
        f'      "{resolved_bin}",',
        "      subcmd,",
        '      "--from-cursor",',
        '      "--title", title,',
        '      "--cols", tostring(pdims.cols),',
        '      "--rows", tostring(pdims.viewport_rows),',
        '      "--pane-px", string.format("%dx%d", pdims.pixel_width, pdims.pixel_height),',
        '      "--win-px", string.format("%dx%d", wdims.pixel_width, wdims.pixel_height),',
        '      "--dpi", tostring(wdims.dpi),',
        '      "--tab-bar", tab_bar,',
        '      "--tab-bar-bottom", tab_bottom,',
        "    })",
        "  end)",
        "end",
        "local function _panemog_mouse_nop()",
        "  return wezterm.action_callback(function(window, pane)",
        '    if (pane:get_foreground_process_name() or ""):match("zellij$") then',
        "      window:perform_action(wezterm.action.Nop, pane)",
        "    end",
        "  end)",
        "end",
        ]
    )
    for button, mods, subcmd in _WEZTERM_MOUSE_BINDINGS:
        lines.extend(
            [
                f"table.insert({var}.mouse_bindings, {{",
                f'  event = {{ Down = {{ streak = 1, button = "{button}" }} }},',
                f'  mods = "{mods}",',
                "  mouse_reporting = true,",
                f'  action = _panemog_mouse_action("{subcmd}"),',
                "})",
                f"table.insert({var}.mouse_bindings, {{",
                f'  event = {{ Up = {{ streak = 1, button = "{button}" }} }},',
                f'  mods = "{mods}",',
                "  mouse_reporting = true,",
                "  action = _panemog_mouse_nop(),",
                "})",
            ]
        )
    lines.append(f"{WEZTERM_BLOCK_END}")
    return "\n".join(lines) + "\n"


def _strip_wezterm_block(content: str) -> tuple[str, bool]:
    """Remove ``WEZTERM_BLOCK_START ... WEZTERM_BLOCK_END`` sections."""
    lines = content.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []
    start_idx: int | None = None

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if start_idx is None:
            if stripped == WEZTERM_BLOCK_START:
                start_idx = idx
        elif stripped == WEZTERM_BLOCK_END:
            spans.append((start_idx, idx))
            start_idx = None

    if not spans:
        return content, False

    result = list(lines)
    for start, end in reversed(spans):
        before = result[:start]
        after = result[end + 1 :]
        if not before:
            while after and not after[0].strip():
                after.pop(0)
        elif not after:
            while before and not before[-1].strip():
                before.pop()
        elif before[-1].strip() == "" and after[0].strip() == "":
            after.pop(0)
        result = before + after

    cleaned = "".join(result)
    if cleaned and not cleaned.endswith("\n"):
        cleaned += "\n"
    return cleaned, True


def _find_return_var_line(content: str) -> tuple[int | None, str]:
    """Find trailing ``return <varname>`` line index and identifier (default ``'config'``)."""
    lines = content.splitlines(keepends=True)
    for idx in range(len(lines) - 1, -1, -1):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("--"):
            continue
        match = _LUA_RETURN_RE.match(lines[idx])
        if match:
            return idx, match.group(1)
        break
    return None, "config"


def _atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    """Atomically write UTF-8 text to ``path`` via a same-directory temp file."""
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


def setup_wezterm_config(
    path: Path,
    *,
    mog_bin: str | None = None,
    dry_run: bool = False,
    remove: bool = False,
) -> tuple[bool, str]:
    """Idempotently install or remove the panemog right-click block in ``~/.wezterm.lua``."""
    target = Path(path).expanduser()
    existed = target.is_file()
    existing = target.read_text(encoding="utf-8") if existed else ""
    existing_mode = stat.S_IMODE(target.stat().st_mode) if existed else None

    if remove:
        if not existed:
            return False, f"No WezTerm config found at {target}"
        cleaned, removed = _strip_wezterm_block(existing)
        if not removed:
            return False, f"No panemog right-click block found in {target}"
        if dry_run:
            return True, f"[dry-run] Would remove panemog right-click block from {target}"
        _atomic_write_text(target, cleaned, mode=existing_mode)
        return True, f"Removed panemog right-click block from {target}"

    base_text, _ = _strip_wezterm_block(existing)
    if not base_text.strip():
        block = render_wezterm_block("config", mog_bin=mog_bin)
        updated = (
            'local wezterm = require("wezterm")\n'
            "local config = wezterm.config_builder and wezterm.config_builder() or {}\n\n"
            + block
            + "\nreturn config\n"
        )
    else:
        lines = base_text.splitlines(keepends=True)
        ret_idx, varname = _find_return_var_line(base_text)
        block = render_wezterm_block(varname, mog_bin=mog_bin)
        if ret_idx is not None:
            before = "".join(lines[:ret_idx]).rstrip("\n")
            after = "".join(lines[ret_idx:])
            if before:
                updated = f"{before}\n\n{block}\n{after}"
            else:
                updated = f"{block}\n{after}"
        else:
            updated = base_text.rstrip("\n") + "\n\n" + block
        if updated and not updated.endswith("\n"):
            updated += "\n"

    if existed and updated == existing:
        return False, f"WezTerm config already up to date -> {target}"

    if dry_run:
        return True, f"[dry-run] Would update {target}\n\n{updated}"

    if existed:
        backup = target.with_name(f"{target.name}.bak-panemog")
        if not backup.exists():
            shutil.copy2(target, backup)
    _atomic_write_text(target, updated, mode=existing_mode)
    return True, f"Configured WezTerm mouse shortcuts (clear-at, zoom-at, clone-at) -> {target}"


def cmd_setup_wezterm(args: argparse.Namespace) -> int:
    """Execute the ``mog setup-wezterm`` CLI subcommand."""
    if bool(getattr(args, "print_block", False)):
        sys.stdout.write(render_wezterm_block("config"))
        return 0

    raw_path = getattr(args, "path", None)
    target = Path(raw_path).expanduser() if raw_path else (Path.home() / ".wezterm.lua")
    dry_run = bool(getattr(args, "dry_run", False))
    remove = bool(getattr(args, "remove", False))

    _changed, message = setup_wezterm_config(
        target,
        dry_run=dry_run,
        remove=remove,
    )
    print(message)
    return 0
