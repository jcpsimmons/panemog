"""Hover-to-focus and Wispr Flow dictation auto-enter daemon (`mog mouse`)."""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from panemog.attention import apply_attention_visual
from panemog.config import format_pane_title, load_config
from panemog.gitinfo import pane_title_with_git
from panemog.mouse_clear import (
    _CGPoint,
    _query_macos_cg,
    _query_macos_cg_detailed,
    find_pane_at_cell,
    is_agent_pane,
    parse_session_from_title,
    screen_point_to_cell,
)
from panemog.peek import strip_ansi
from panemog.sender import format_terminal_pane_id
from panemog.state import (
    _safe_segment,
    list_pane_states,
    load_pane_state,
    log,
    normalize_pane_id,
    save_pane_state,
    state_dir,
)
from panemog.timing import is_stalled
from panemog.zellij import (
    dump_screen,
    focus_pane_id,
    focused_client_pane_id,
    list_panes,
    list_sessions,
    list_tabs,
    rename_pane,
    write_bytes,
)

DEFAULT_WISPR_DB_PATH = "~/Library/Application Support/Wispr Flow/flow.sqlite"
DEFAULT_WISPR_APP_BUNDLE = "com.github.wez.wezterm"
_DEFAULT_WEZTERM_BIN = "/Applications/WezTerm.app/Contents/MacOS/wezterm"
_MOUSE_ACTIONS = (
    "status",
    "start",
    "stop",
    "on",
    "off",
    "hover-on",
    "hover-off",
    "wispr-on",
    "wispr-off",
)
_NUMERIC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_TZ_SPACE_RE = re.compile(r"\s+([+-]\d{2}:?\d{2})$")


def _select_frontmost_owner_window(
    windows: Sequence[tuple[int, str, tuple[float, float, float, float]]],
    owner_hint: str = "WezTerm",
) -> tuple[float, float, float, float] | None:
    """Return bounds of the frontmost real layer-0 window if owned by ``owner_hint``."""
    hint = owner_hint.lower()
    for layer, owner, rect in windows:
        if layer != 0:
            continue
        if len(rect) != 4:
            continue
        wx, wy, ww, wh = rect
        # Skip macOS fullscreen hidden 44pt titlebar windows and tiny helper overlays.
        if ww < 100 or wh < 100:
            continue
        if not hint or hint in owner.lower():
            return (float(wx), float(wy), float(ww), float(wh))
        return None
    return None


def _select_frontmost_owner_window_info(
    windows: Sequence[tuple[Any, ...]],
    owner_hint: str = "WezTerm",
) -> tuple[tuple[float, float, float, float], str] | None:
    """Return ``(bounds, title)`` of the frontmost real layer-0 window if owned by ``owner_hint``."""
    hint = owner_hint.lower()
    for entry in windows:
        if len(entry) < 3:
            continue
        layer = entry[0]
        owner = entry[1]
        rect = entry[2]
        title = str(entry[3]) if len(entry) >= 4 and entry[3] is not None else ""
        if layer != 0:
            continue
        if len(rect) != 4:
            continue
        wx, wy, ww, wh = rect
        # Skip macOS fullscreen hidden 44pt titlebar windows and tiny helper overlays.
        if ww < 100 or wh < 100:
            continue
        if not hint or hint in str(owner).lower():
            return ((float(wx), float(wy), float(ww), float(wh)), title)
        return None
    return None


def get_frontmost_window_if_owner(
    owner_hint: str = "WezTerm",
) -> tuple[float, float, float, float] | None:
    """Return frontmost window ``(x, y, w, h)`` if owned by ``owner_hint``, else ``None``."""
    if sys.platform != "darwin":
        return None
    try:
        res = _query_macos_cg()
    except Exception:
        return None
    if res is None:
        return None
    _pt, windows = res
    return _select_frontmost_owner_window(windows, owner_hint)


_ORIG_GET_FRONTMOST_WINDOW = get_frontmost_window_if_owner


def get_frontmost_window_info_if_owner(
    owner_hint: str = "WezTerm",
) -> tuple[tuple[float, float, float, float], str] | None:
    """Return ``((x, y, w, h), title)`` for frontmost window if owned by ``owner_hint``, else ``None``."""
    if sys.platform != "darwin":
        return None
    try:
        res = _query_macos_cg_detailed()
    except Exception:
        return None
    if res is None:
        return None
    _pt, windows = res
    return _select_frontmost_owner_window_info(windows, owner_hint)


def _load_cg_cf() -> tuple[Any, Any]:
    """Load CoreGraphics and CoreFoundation ctypes bindings for mouse queries."""
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = _CGPoint
    cg.CGEventSourceButtonState.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    cg.CGEventSourceButtonState.restype = ctypes.c_bool
    cg.CGEventSourceCounterForEventType.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    cg.CGEventSourceCounterForEventType.restype = ctypes.c_uint32
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    return cg, cf


def get_mouse_location() -> tuple[float, float] | None:
    """Return current macOS global mouse ``(x, y)`` coordinates, else ``None``."""
    if sys.platform != "darwin":
        return None
    try:
        cg, cf = _load_cg_cf()
        ev = cg.CGEventCreate(None)
        if not ev:
            return None
        try:
            pt = cg.CGEventGetLocation(ev)
            return (float(pt.x), float(pt.y))
        finally:
            try:
                cf.CFRelease(ev)
            except Exception:
                pass
    except Exception:
        return None


def is_mouse_button_down(button_index: int) -> bool:
    """Return True if macOS mouse button ``button_index`` is currently pressed."""
    if sys.platform != "darwin" or button_index < 0:
        return False
    try:
        cg, _cf = _load_cg_cf()
        return bool(cg.CGEventSourceButtonState(0, int(button_index)))
    except Exception:
        return False


def get_left_click_count() -> int | None:
    """Return the monotonic macOS left-mouse-down counter, or ``None`` if unavailable."""
    if sys.platform != "darwin":
        return None
    try:
        cg, _cf = _load_cg_cf()
        return int(cg.CGEventSourceCounterForEventType(0, 1))
    except Exception:
        return None


def _find_wezterm_bin(wezterm_bin: str | None = None) -> str | None:
    if wezterm_bin and str(wezterm_bin).strip():
        return str(wezterm_bin).strip()
    found = shutil.which("wezterm")
    if found:
        return found
    if os.path.isfile(_DEFAULT_WEZTERM_BIN) and os.access(_DEFAULT_WEZTERM_BIN, os.X_OK):
        return _DEFAULT_WEZTERM_BIN
    return None


def query_wezterm_active_pane(wezterm_bin: str | None = None) -> dict[str, Any] | None:
    """Query ``wezterm cli list --format json`` and return the active pane dict."""
    binary = _find_wezterm_bin(wezterm_bin)
    if not binary:
        return None
    try:
        res = subprocess.run(
            [binary, "cli", "list", "--format", "json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout or "[]")
    except Exception:
        return None

    if not isinstance(data, list):
        return None
    panes = [item for item in data if isinstance(item, dict)]
    if not panes:
        return None
    for pane in panes:
        if pane.get("is_active"):
            return pane
    return panes[0]


@dataclass
class HoverFocusTracker:
    """Debounced hover-to-focus state machine that yields to keyboard jumps & drags."""

    last_mouse_pos: tuple[float, float] | None = None
    pending_pane_id: str | None = None
    pending_since: float = 0.0
    last_focused_pane_id: str | None = None

    def step(
        self,
        now: float,
        mouse_pos: tuple[float, float] | None,
        target_pane_id: str | None,
        current_focused_pane_id: str | None,
        *,
        floating_visible: bool = False,
        left_down: bool = False,
        extra_button_down: bool = False,
        dwell_sec: float = 0.06,
        move_threshold: float = 3.0,
    ) -> str | None:
        """Advance hover state and return a pane ID to focus, or ``None``."""
        if (
            floating_visible
            or left_down
            or mouse_pos is None
            or not target_pane_id
        ):
            self.pending_pane_id = None
            # Update anchor when floating UI moves the cursor (not while left-dragging),
            # so closing a popup over another pane does not trigger a surprise jump.
            if floating_visible and not left_down and mouse_pos is not None:
                if (
                    self.last_mouse_pos is None
                    or math.hypot(
                        mouse_pos[0] - self.last_mouse_pos[0],
                        mouse_pos[1] - self.last_mouse_pos[1],
                    )
                    >= move_threshold
                ):
                    self.last_mouse_pos = mouse_pos
            return None

        moved = (
            self.last_mouse_pos is None
            or math.hypot(
                mouse_pos[0] - self.last_mouse_pos[0],
                mouse_pos[1] - self.last_mouse_pos[1],
            )
            >= move_threshold
        )

        if not moved and not extra_button_down:
            self.last_focused_pane_id = current_focused_pane_id
            if (
                self.pending_pane_id is not None
                and target_pane_id == self.pending_pane_id
                and target_pane_id != current_focused_pane_id
                and (now - self.pending_since) >= dwell_sec
            ):
                self.pending_pane_id = None
                self.last_focused_pane_id = target_pane_id
                return target_pane_id
            return None

        self.last_mouse_pos = mouse_pos

        if extra_button_down:
            self.pending_pane_id = None
            if target_pane_id != current_focused_pane_id:
                self.last_focused_pane_id = target_pane_id
                return target_pane_id
            self.last_focused_pane_id = current_focused_pane_id
            return None

        if target_pane_id == current_focused_pane_id:
            self.pending_pane_id = None
            self.last_focused_pane_id = target_pane_id
            return None

        if dwell_sec <= 0:
            self.pending_pane_id = None
            self.last_focused_pane_id = target_pane_id
            return target_pane_id

        if self.pending_pane_id != target_pane_id:
            self.pending_pane_id = target_pane_id
            self.pending_since = now
            return None

        if (now - self.pending_since) >= dwell_sec:
            self.pending_pane_id = None
            self.last_focused_pane_id = target_pane_id
            return target_pane_id

        return None


def parse_wispr_timestamp(raw: Any) -> float | None:
    """Parse Wispr Flow timestamp (epoch or ISO/SQLite timestamp string) into UTC seconds."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            return None
        return val / 1000.0 if val > 1e11 else val

    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None

    if _NUMERIC_RE.match(s):
        try:
            val = float(s)
        except ValueError:
            return None
        if not math.isfinite(val):
            return None
        return val / 1000.0 if val > 1e11 else val

    norm = s
    if norm.endswith(("Z", "z")):
        norm = norm[:-1] + "+00:00"
    norm = _TZ_SPACE_RE.sub(r"\1", norm)

    dt: datetime | None = None
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        for fmt in (
            "%Y-%m-%d %H:%M:%S.%f %z",
            "%Y-%m-%d %H:%M:%S %z",
            "%Y-%m-%d %H:%M:%S.%f",
            "%Y-%m-%d %H:%M:%S",
        ):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


class WisprWatcher:
    """Read-only SQLite WAL watcher for new Wispr Flow dictations."""

    def __init__(self) -> None:
        self.last_rowid: int = 0
        self._last_stat: tuple[int, int, int, int] | None = None

    @staticmethod
    def _sqlite_ro_uri(db_path: Path) -> str:
        resolved = db_path.expanduser().resolve()
        return f"{resolved.as_uri()}?mode=ro"

    @staticmethod
    def _stat_signature(db_path: Path) -> tuple[int, int, int, int] | None:
        try:
            db_st = os.stat(db_path)
        except OSError:
            return None
        wal_path = Path(f"{db_path}-wal")
        try:
            wal_st = os.stat(wal_path)
            wal_mtime_ns = int(wal_st.st_mtime_ns)
            wal_size = int(wal_st.st_size)
        except OSError:
            wal_mtime_ns = 0
            wal_size = 0
        return (int(db_st.st_mtime_ns), int(db_st.st_size), wal_mtime_ns, wal_size)

    def init_cursor(self, db_path: Path) -> int:
        """Initialize cursor at the current ``MAX(rowid)`` so old rows never trigger."""
        path = Path(db_path).expanduser()
        self.last_rowid = 0
        self._last_stat = None
        if not path.is_file():
            return 0
        sig = self._stat_signature(path)
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(self._sqlite_ro_uri(path), uri=True, timeout=0.5)
            row = conn.execute("SELECT MAX(rowid) FROM History").fetchone()
            self.last_rowid = int(row[0]) if row and row[0] is not None else 0
            self._last_stat = sig
        except (OSError, sqlite3.Error) as exc:
            log(f"wispr init_cursor error: {exc!r}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        return self.last_rowid

    def poll_new_dictations(
        self,
        db_path: Path,
        *,
        app_bundle: str = DEFAULT_WISPR_APP_BUNDLE,
        max_age_seconds: float = 15.0,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Return newly inserted Wispr Flow dictation rows matching ``app_bundle``."""
        path = Path(db_path).expanduser()
        sig = self._stat_signature(path)
        if sig is None:
            return []
        if self._last_stat is not None and sig == self._last_stat:
            return []

        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(self._sqlite_ro_uri(path), uri=True, timeout=0.5)
            rows = conn.execute(
                "SELECT rowid, timestamp, app, status, pastedText, formattedText, "
                "transcriptCommand FROM History WHERE rowid > ? ORDER BY rowid ASC",
                (self.last_rowid,),
            ).fetchall()
            self._last_stat = sig
        except (OSError, sqlite3.Error) as exc:
            log(f"wispr poll error: {exc!r}")
            return []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

        cur_now = time.time() if now is None else float(now)
        results: list[dict[str, Any]] = []
        for rowid, timestamp, app, status, pasted_text, formatted_text, transcript_cmd in rows:
            try:
                rowid_int = int(rowid)
            except (TypeError, ValueError):
                continue
            if rowid_int > self.last_rowid:
                self.last_rowid = rowid_int

            app_str = str(app or "")
            if app_bundle and app_str != app_bundle:
                continue
            pasted_str = str(pasted_text or "")
            if not pasted_str.strip():
                continue

            ts = parse_wispr_timestamp(timestamp)
            if ts is not None and (cur_now - ts) > max_age_seconds:
                continue

            results.append(
                {
                    "rowid": rowid_int,
                    "timestamp": timestamp,
                    "parsed_ts": ts,
                    "app": app_str,
                    "status": status,
                    "pastedText": pasted_str,
                    "formattedText": str(formatted_text or ""),
                    "transcriptCommand": transcript_cmd,
                }
            )
        return results


def _extract_pasted_tail(pasted_text: str) -> str:
    """Extract a normalized tail snippet (up to 3 words or <= 24 chars) for matching."""
    cleaned = " ".join(strip_ansi(str(pasted_text or "")).split()).lower()
    if not cleaned:
        return ""
    tokens = [tok for tok in cleaned.split() if tok]
    if len(tokens) == 1 and len(tokens[0]) > 24:
        return cleaned[-24:].strip()

    # Keep word tokens >= 2 chars when adjacent at tail; preserve short connector words
    # inside the trailing 3-token window so phrases like "fix a bug" still match.
    tail_tokens = tokens[-3:]
    candidate = " ".join(tail_tokens).strip(".,!?;:\"'()[]{}").strip()
    if len(candidate) >= 2:
        return candidate

    long_tokens = [tok.strip(".,!?;:\"'()[]{}") for tok in tokens]
    long_tokens = [tok for tok in long_tokens if len(tok) >= 2]
    if long_tokens:
        return " ".join(long_tokens[-3:])

    return cleaned[-24:].strip()


def screen_contains_pasted_tail(screen_text: str, pasted_text: str) -> bool:
    """Return True if the normalized tail of ``pasted_text`` appears in ``screen_text``."""
    tail = _extract_pasted_tail(pasted_text)
    if not tail:
        return False
    clean_screen = " ".join(strip_ansi(str(screen_text or "")).split()).lower()
    if not clean_screen:
        return False
    if tail in clean_screen:
        return True
    if " " not in tail and not tail.isascii():
        return tail in clean_screen.replace(" ", "")
    return False


def _filter_active_tab_panes(
    panes: list[dict[str, Any]],
    tabs: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Return ``(active_tab_panes, floating_visible)`` for ``panes`` and ``tabs``."""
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
                if not p.get("is_plugin") and not p.get("is_suppressed") and p.get("is_focused")
            ),
            None,
        )
        if focused is not None:
            tab_id = focused.get("tab_id")
            tab_pos = focused.get("tab_position")
            floating_visible = bool(focused.get("is_floating", False))
        elif tabs:
            first_tab = tabs[0] if isinstance(tabs[0], dict) else None
            if first_tab is not None:
                tab_id = first_tab.get("tab_id")
                tab_pos = first_tab.get("position")
                floating_visible = bool(first_tab.get("are_floating_panes_visible", False))

    if tab_id is not None and any(p.get("tab_id") is not None for p in panes):
        tab_panes = [p for p in panes if p.get("tab_id") == tab_id]
    elif tab_pos is not None and any(p.get("tab_position") is not None for p in panes):
        tab_panes = [p for p in panes if p.get("tab_position") == tab_pos]
    else:
        tab_panes = list(panes)

    return tab_panes, floating_visible


def _build_state_map(states: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    state_map: dict[str, dict[str, Any]] = {}
    for st in states:
        if not isinstance(st, dict):
            continue
        raw_id = st.get("pane_id")
        norm = normalize_pane_id(raw_id) if raw_id is not None else ""
        if norm:
            state_map[norm] = st
    return state_map


def _count_focused_tiled_panes(
    panes: list[dict[str, Any]],
    tabs: list[dict[str, Any]],
) -> int:
    """Return number of active-tab non-plugin tiled panes marked ``is_focused``."""
    tab_panes, _floating_visible = _filter_active_tab_panes(panes, tabs)
    return sum(
        1
        for p in tab_panes
        if not p.get("is_plugin")
        and not p.get("is_suppressed")
        and not p.get("is_floating")
        and p.get("is_focused")
    )


def _find_focused_tiled_pane(
    panes: list[dict[str, Any]],
    tabs: list[dict[str, Any]],
    *,
    preferred_pane_id: str | None = None,
    client_pane_id: str | None = None,
) -> dict[str, Any] | None:
    if not panes:
        return None
    tab_panes, floating_visible = _filter_active_tab_panes(panes, tabs)
    if floating_visible and any(
        not p.get("is_plugin")
        and not p.get("is_suppressed")
        and p.get("is_floating")
        and p.get("is_focused")
        for p in tab_panes
    ):
        return None
    focused_tiled = [
        pane
        for pane in tab_panes
        if not pane.get("is_plugin")
        and not pane.get("is_suppressed")
        and not pane.get("is_floating")
        and pane.get("is_focused")
    ]
    if not focused_tiled:
        return None
    if len(focused_tiled) == 1:
        return focused_tiled[0]
    for hint in (client_pane_id, preferred_pane_id):
        norm_hint = normalize_pane_id(hint) if hint is not None else ""
        if norm_hint:
            for pane in focused_tiled:
                raw_id = pane.get("id")
                if raw_id is not None and normalize_pane_id(raw_id) == norm_hint:
                    return pane
    return focused_tiled[0]


def deliver_wispr_enter(
    session: str,
    pasted_text: str,
    *,
    delay_ms: int = 200,
    max_wait_ms: int = 900,
    cfg: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Wait briefly for Wispr pasted text in the focused agent pane and send Enter."""
    start = time.monotonic()
    effective_max_ms = max(0, int(max_wait_ms))
    effective_delay_ms = max(0, int(delay_ms))
    initial_ms = min(effective_delay_ms, effective_max_ms)
    if initial_ms > 0:
        time.sleep(initial_ms / 1000.0)

    panes = list_panes(session)
    tabs = list_tabs(session)
    state_map = _build_state_map(list_pane_states(session))

    client_pane_id = (
        focused_client_pane_id(session)
        if _count_focused_tiled_panes(panes, tabs) > 1
        else None
    )
    focused = _find_focused_tiled_pane(panes, tabs, client_pane_id=client_pane_id)
    if focused is None:
        return False, "no focused pane"

    raw_id = focused.get("id")
    norm_id = normalize_pane_id(raw_id) if raw_id is not None else ""
    term_id = format_terminal_pane_id(raw_id)
    if not norm_id or not term_id:
        return False, "invalid pane id"

    state_entry = state_map.get(norm_id)
    if not is_agent_pane(focused, state_entry):
        return False, "not an agent pane"

    deadline = start + (effective_max_ms / 1000.0)
    remaining_budget = max(0.0, (effective_max_ms - initial_ms) / 1000.0)
    step_sec = 0.06
    max_polls = max(1, int(math.ceil(remaining_budget / step_sec)) + 1)

    for attempt in range(max_polls):
        screen = dump_screen(session, term_id)
        if screen_contains_pasted_tail(screen, pasted_text):
            break
        if attempt + 1 >= max_polls:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(step_sec, remaining))

    ok = bool(write_bytes(session, term_id, 13))
    if ok:
        try:
            from panemog.atari_sfx import play_cue

            play_cue("wispr", cfg)
        except Exception:
            pass
    return ok, term_id


def mouse_lock_path(session: str) -> Path:
    """Return the flock lock file path for the ``mog mouse`` daemon."""
    return state_dir() / f"mouse-{_safe_segment(session)}.lock"


def mouse_flags_path(session: str) -> Path:
    """Return the runtime toggle JSON file path for ``mog mouse``."""
    return state_dir() / f"mouse-flags-{_safe_segment(session)}.json"


def _acquire_mouse_lock(session: str):
    """Acquire an exclusive non-blocking flock for ``session``; return open file or None."""
    lock_path = mouse_lock_path(session)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    try:
        f.seek(0)
        f.truncate()
        f.write(f"{os.getpid()}\n")
        f.flush()
    except OSError:
        pass
    return f


def _probe_lock(session: str) -> tuple[bool, int | None]:
    """Return ``(is_running, pid)`` by probing the non-blocking daemon flock."""
    lock_path = mouse_lock_path(session)
    if not lock_path.exists():
        return False, None
    try:
        with lock_path.open("a+", encoding="utf-8") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                pid: int | None = None
                try:
                    f.seek(0)
                    raw = f.read().strip()
                    if raw.isdigit():
                        pid = int(raw)
                except OSError:
                    pid = None
                return True, pid
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            return False, None
    except OSError:
        return False, None


def load_mouse_flags(
    session: str,
    cfg: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """Return effective ``(hover_focus, wispr_auto_enter)`` from config + runtime flags."""
    effective_cfg = cfg if cfg is not None else load_config()
    mouse_cfg = effective_cfg.get("mouse", {}) if isinstance(effective_cfg, dict) else {}
    hover_focus = bool(mouse_cfg.get("hover_focus", False))
    wispr_auto_enter = bool(mouse_cfg.get("wispr_auto_enter", False))

    flags_path = mouse_flags_path(session)
    if flags_path.is_file():
        try:
            data = json.loads(flags_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if isinstance(data.get("hover_focus"), bool):
                    hover_focus = data["hover_focus"]
                if isinstance(data.get("wispr_auto_enter"), bool):
                    wispr_auto_enter = data["wispr_auto_enter"]
        except (OSError, ValueError):
            pass
    return hover_focus, wispr_auto_enter


def save_mouse_flags(
    session: str,
    hover_focus: bool | None = None,
    wispr_auto_enter: bool | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, bool]:
    """Atomically save runtime mouse daemon feature overrides for ``session``."""
    cur_hover, cur_wispr = load_mouse_flags(session, cfg)
    if hover_focus is not None:
        cur_hover = bool(hover_focus)
    if wispr_auto_enter is not None:
        cur_wispr = bool(wispr_auto_enter)

    payload = {
        "hover_focus": cur_hover,
        "wispr_auto_enter": cur_wispr,
    }
    path = mouse_flags_path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-mouse-flags-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return payload


def ensure_mouse_daemon(
    session: str,
    *,
    config_path: str | Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Ensure a single detached ``mog _mouse <session>`` daemon is running on macOS."""
    if sys.platform != "darwin" or os.environ.get("PANEMOG_NO_MOUSE_DAEMON"):
        return False
    effective_cfg = cfg if cfg is not None else load_config(config_path)
    hover_focus, wispr_auto_enter = load_mouse_flags(session, effective_cfg)
    if not hover_focus and not wispr_auto_enter:
        return False

    running, _pid = _probe_lock(session)
    if running:
        return True

    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    cmd = [sys.executable, "-m", "panemog", "_mouse", session]
    if config_path:
        cmd.extend(["--config", str(config_path)])
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=env,
    )
    return True


def stop_mouse_daemon(session: str) -> bool:
    """Stop a running mouse daemon for ``session`` via SIGTERM."""
    running, pid = _probe_lock(session)
    if not running or pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False

    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        still_running, _ = _probe_lock(session)
        if not still_running:
            return True
        time.sleep(0.02)

    still_running, _ = _probe_lock(session)
    return not still_running


def is_eye_focus_active(session: str) -> bool:
    """Return True when eye-tracking focus mode is on and the ``mog _eye`` daemon is running."""
    eye_path = state_dir() / "pet" / f"{_safe_segment(session)}.eye.json"
    if not eye_path.is_file():
        return False
    try:
        raw = json.loads(eye_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(raw, dict) or str(raw.get("mode") or "off").strip().lower() != "focus":
        return False
    lock_path = state_dir() / f"eye-{_safe_segment(session)}.lock"
    if not lock_path.exists():
        return False
    try:
        with lock_path.open("a+", encoding="utf-8") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            return False
    except OSError:
        return False


def mouse_daemon_status(
    session: str,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return structured status dict for ``mog mouse status``."""
    effective_cfg = cfg if cfg is not None else load_config()
    running, pid = _probe_lock(session)
    hover_focus, wispr_auto_enter = load_mouse_flags(session, effective_cfg)
    eye_focus_active = is_eye_focus_active(session)
    mouse_cfg = effective_cfg.get("mouse", {}) if isinstance(effective_cfg, dict) else {}
    raw_db = str(mouse_cfg.get("wispr_db_path") or DEFAULT_WISPR_DB_PATH)
    db_path = Path(raw_db).expanduser()
    return {
        "session": session,
        "running": running,
        "pid": pid,
        "hover_focus": hover_focus,
        "eye_focus_active": eye_focus_active,
        "wispr_auto_enter": wispr_auto_enter,
        "wispr_db_path": str(db_path),
        "wispr_db_exists": db_path.is_file(),
        "platform_supported": sys.platform == "darwin",
    }


def _resolve_cell_from_wezterm(
    mouse_pos: tuple[float, float],
    win_rect: tuple[float, float, float, float],
    wt_pane: dict[str, Any] | None,
    tab_panes: list[dict[str, Any]],
) -> tuple[int, int] | None:
    """Map global screen ``mouse_pos`` to a Zellij ``(col, row)`` terminal cell."""
    mx, my = mouse_pos
    _wx, _wy, ww, wh = win_rect

    cols = 0
    rows = 0
    pane_px_w = 0.0
    pane_px_h = 0.0
    win_px_w = 0.0
    win_px_h = 0.0
    dpi = 72.0
    tab_bar_visible = False
    tab_bar_at_bottom = False

    if isinstance(wt_pane, dict):
        size = wt_pane.get("size") if isinstance(wt_pane.get("size"), dict) else wt_pane
        try:
            cols = int(size.get("cols") or 0)
            rows = int(size.get("rows") or 0)
            pane_px_w = float(size.get("pixel_width") or 0.0)
            pane_px_h = float(size.get("pixel_height") or 0.0)
            dpi = float(size.get("dpi") or 72.0)
        except (TypeError, ValueError):
            cols = 0
            rows = 0

        if cols > 0 and rows > 0 and pane_px_w > 0 and pane_px_h > 0:
            scale = dpi / 72.0 if dpi > 0 else 1.0
            pane_h_pt = pane_px_h / scale
            titlebar_h = 28.0 if (wh - pane_h_pt) >= 24.0 else 0.0
            raw_win_w = size.get("win_pixel_width") or wt_pane.get("win_px_w")
            raw_win_h = size.get("win_pixel_height") or wt_pane.get("win_px_h")
            win_px_w = float(raw_win_w) if raw_win_w else (ww * scale)
            win_px_h = float(raw_win_h) if raw_win_h else (max(pane_h_pt, wh - titlebar_h) * scale)
            tab_bar_visible = bool(wt_pane.get("tab_bar_visible", False))
            tab_bar_at_bottom = bool(wt_pane.get("tab_bar_at_bottom", False))

    if cols <= 0 or rows <= 0 or pane_px_w <= 0 or pane_px_h <= 0:
        max_col = max(
            (int(p.get("pane_x") or 0) + int(p.get("pane_columns") or 0) for p in tab_panes),
            default=0,
        )
        max_row = max(
            (int(p.get("pane_y") or 0) + int(p.get("pane_rows") or 0) for p in tab_panes),
            default=0,
        )
        if max_col <= 0 or max_row <= 0 or ww <= 0 or wh <= 0:
            return None
        cols = max_col
        rows = max_row
        dpi = 72.0
        pane_px_w = ww
        pane_px_h = wh
        win_px_w = ww
        win_px_h = wh

    return screen_point_to_cell(
        mx,
        my,
        win_rect,
        cols=cols,
        rows=rows,
        pane_px_w=pane_px_w,
        pane_px_h=pane_px_h,
        win_px_w=win_px_w,
        win_px_h=win_px_h,
        dpi=dpi,
        tab_bar_visible=tab_bar_visible,
        tab_bar_at_bottom=tab_bar_at_bottom,
    )


def _mark_local_focus(panes: list[dict[str, Any]], target_norm_id: str) -> None:
    """Update cached pane ``is_focused`` flags immediately after a focus command."""
    for p in panes:
        if p.get("is_plugin") or p.get("is_suppressed"):
            continue
        raw_id = p.get("id")
        if raw_id is None:
            continue
        p["is_focused"] = normalize_pane_id(raw_id) == target_norm_id


def _mark_hover_focus(session: str, pane_id: str) -> None:
    """Tag pane state as hover-focused so any active or starting ``done`` flash waits for click."""
    st = load_pane_state(session, pane_id)
    if st and st.get("focus_source") != "hover":
        st["focus_source"] = "hover"
        try:
            save_pane_state(session, pane_id, st)
        except OSError:
            pass


def _acknowledge_pane_click(session: str, pane_id: str, cfg: dict[str, Any]) -> bool:
    """Clear an active ``done`` highlight immediately when the user clicks the pane."""
    st = load_pane_state(session, pane_id)
    if not st or not st.get("flash_token"):
        return False
    if st.get("flash_mode") != "done" and st.get("focus_source") != "hover":
        return False

    agent = str(st.get("agent") or "claude")
    status = str(st.get("status") or "idle")
    title = str(st.get("title") or "")
    cwd = str(st.get("cwd") or "")

    st.pop("flash_token", None)
    st.pop("flash_mode", None)
    st.pop("focus_source", None)
    try:
        save_pane_state(session, pane_id, st)
    except OSError:
        pass

    apply_attention_visual(
        cfg,
        session,
        pane_id,
        "done",
        active=False,
        agent_name=agent,
        status=status,
    )
    display_title = pane_title_with_git(cfg, title, cwd)
    resting = format_pane_title(
        cfg, agent, status, display_title, stalled=is_stalled(cfg, st)
    )
    rename_pane(session, pane_id, resting)
    try:
        from panemog.atari_sfx import play_cue, record_ack_combo

        combo = record_ack_combo(session)
        play_cue("ack_combo", cfg, combo=combo)
    except Exception:
        pass
    try:
        from panemog.retro_fx import record_streak_clear
        from panemog.scores import record_score_event

        streak_info = record_streak_clear(session, cfg, trigger_sfx=False)
        streak_n = int(streak_info.get("streak") or 0)
        record_score_event("click_ack", cfg=cfg, session=session, pane_id=pane_id, streak=streak_n)
    except Exception:
        pass
    return True


def run_mouse_daemon(
    session: str,
    cfg: dict[str, Any],
    *,
    max_iterations: int | None = None,
    session_check_interval: float = 5.0,
) -> int:
    """Run the hover-to-focus and Wispr Flow auto-enter polling loop."""
    lock_file = _acquire_mouse_lock(session)
    if lock_file is None:
        return 0

    stop_requested = False

    def _on_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    prev_sigterm = None
    prev_sigint = None
    installed_signals = False
    try:
        prev_sigterm = signal.signal(signal.SIGTERM, _on_signal)
        prev_sigint = signal.signal(signal.SIGINT, _on_signal)
        installed_signals = True
    except ValueError:
        # Not in main interpreter thread (e.g. unit test thread).
        pass

    mouse_cfg = cfg.get("mouse", {}) if isinstance(cfg, dict) else {}
    raw_db = str(mouse_cfg.get("wispr_db_path") or DEFAULT_WISPR_DB_PATH)
    db_path = Path(raw_db).expanduser()
    app_bundle = str(mouse_cfg.get("wispr_app_bundle") or DEFAULT_WISPR_APP_BUNDLE)
    dwell_sec = max(0.0, float(mouse_cfg.get("hover_dwell_ms", 120)) / 1000.0)
    enter_delay_ms = int(mouse_cfg.get("wispr_enter_delay_ms", 200))

    tracker = HoverFocusTracker()
    wispr = WisprWatcher()
    wispr.init_cursor(db_path)

    cached_panes: list[dict[str, Any]] = []
    cached_tabs: list[dict[str, Any]] = []
    cached_states: dict[str, dict[str, Any]] = {}
    cached_wt_pane: dict[str, Any] | None = None
    cached_client_pane_id: str | None = None
    last_hover_sound_pane_id: str | None = None
    last_hover_focus_ts = -1.0

    last_flags_ts = -1.0
    last_panes_ts = -1.0
    last_wt_ts = -1.0
    last_session_ts = time.monotonic()
    consecutive_session_misses = 0
    prev_left_down = False
    last_left_clicks = get_left_click_count()
    hover_focus = bool(mouse_cfg.get("hover_focus", False))
    wispr_auto_enter = bool(mouse_cfg.get("wispr_auto_enter", False))
    eye_focus_active = False

    iterations = 0
    try:
        while not stop_requested:
            if max_iterations is not None and iterations >= max_iterations:
                break

            now = time.monotonic()
            if last_flags_ts < 0 or (now - last_flags_ts) >= 0.25:
                hover_focus, wispr_auto_enter = load_mouse_flags(session, cfg)
                eye_focus_active = is_eye_focus_active(session)
                last_flags_ts = now

            if iterations > 0 and (now - last_session_ts) >= session_check_interval:
                last_session_ts = now
                try:
                    sessions = dict(list_sessions())
                    if session in sessions and not sessions[session]:
                        consecutive_session_misses = 0
                    else:
                        consecutive_session_misses += 1
                except Exception:
                    consecutive_session_misses += 1
                if consecutive_session_misses >= 3:
                    log(f"[{session}] mouse daemon stopping: session gone")
                    break

            if get_frontmost_window_if_owner is _ORIG_GET_FRONTMOST_WINDOW:
                front_info = get_frontmost_window_info_if_owner("WezTerm")
                if front_info is None:
                    front_rect = None
                    front_title = ""
                else:
                    front_rect, front_title = front_info
            else:
                front_rect = get_frontmost_window_if_owner("WezTerm")
                front_title = ""

            if hover_focus and front_rect is not None and not eye_focus_active:
                try:
                    mouse_pos = get_mouse_location()
                    if mouse_pos is None:
                        tracker.step(now, None, None, None)
                    else:
                        session_mismatch = False
                        if front_title.strip():
                            session_mismatch = parse_session_from_title(front_title) != session
                            if not session_mismatch and (last_wt_ts < 0 or (now - last_wt_ts) >= 1.5):
                                cached_wt_pane = query_wezterm_active_pane()
                                last_wt_ts = now
                        else:
                            if last_wt_ts < 0 or (now - last_wt_ts) >= 1.5:
                                cached_wt_pane = query_wezterm_active_pane()
                                last_wt_ts = now

                            if isinstance(cached_wt_pane, dict):
                                wt_title = str(
                                    cached_wt_pane.get("title")
                                    or cached_wt_pane.get("window_title")
                                    or ""
                                ).strip()
                                if wt_title and parse_session_from_title(wt_title) != session:
                                    session_mismatch = True

                        if session_mismatch:
                            tracker.step(now, None, None, None)
                        else:
                            if last_panes_ts < 0 or (now - last_panes_ts) >= 0.4:
                                cached_panes = list_panes(session)
                                cached_tabs = list_tabs(session)
                                cached_states = _build_state_map(list_pane_states(session))
                                if _count_focused_tiled_panes(cached_panes, cached_tabs) > 1:
                                    cached_client_pane_id = focused_client_pane_id(session)
                                else:
                                    cached_client_pane_id = None
                                last_panes_ts = now

                            tab_panes, floating_visible = _filter_active_tab_panes(
                                cached_panes, cached_tabs
                            )
                            focused_pane = _find_focused_tiled_pane(
                                cached_panes,
                                cached_tabs,
                                preferred_pane_id=tracker.last_focused_pane_id,
                                client_pane_id=cached_client_pane_id,
                            )
                            current_focused_id = (
                                normalize_pane_id(focused_pane.get("id"))
                                if focused_pane and focused_pane.get("id") is not None
                                else None
                            )
                            if current_focused_id is not None and (
                                last_hover_focus_ts < 0 or (now - last_hover_focus_ts) >= 0.6
                            ):
                                last_hover_sound_pane_id = current_focused_id

                            target_pane_id: str | None = None
                            if not floating_visible and cached_panes:
                                cell = _resolve_cell_from_wezterm(
                                    mouse_pos, front_rect, cached_wt_pane, tab_panes
                                )
                                if cell is not None:
                                    hit = find_pane_at_cell(
                                        cached_panes, cached_tabs, cell[0], cell[1]
                                    )
                                    if (
                                        hit is not None
                                        and not hit.get("is_plugin")
                                        and not hit.get("is_floating")
                                        and not hit.get("is_suppressed")
                                    ):
                                        norm_id = normalize_pane_id(hit.get("id"))
                                        if norm_id and is_agent_pane(
                                            hit, cached_states.get(norm_id)
                                        ):
                                            target_pane_id = norm_id

                            left_down = is_mouse_button_down(0)
                            cur_clicks = get_left_click_count()
                            counter_clicked = (
                                cur_clicks is not None
                                and last_left_clicks is not None
                                and cur_clicks != last_left_clicks
                            )
                            clicked_edge = (left_down and not prev_left_down) or counter_clicked
                            prev_left_down = left_down
                            if cur_clicks is not None:
                                last_left_clicks = cur_clicks
                            if clicked_edge:
                                clicked_id = target_pane_id or current_focused_id
                                if clicked_id:
                                    _acknowledge_pane_click(session, clicked_id, cfg)
                            extra_down = any(
                                is_mouse_button_down(btn) for btn in (2, 3, 4, 5)
                            )
                            next_id = tracker.step(
                                now,
                                mouse_pos,
                                target_pane_id,
                                current_focused_id,
                                floating_visible=floating_visible,
                                left_down=left_down,
                                extra_button_down=extra_down,
                                dwell_sec=dwell_sec,
                            )
                            if next_id:
                                term_id = format_terminal_pane_id(next_id)
                                _mark_hover_focus(session, next_id)
                                if term_id and focus_pane_id(session, term_id):
                                    _mark_local_focus(cached_panes, next_id)
                                    cached_client_pane_id = next_id
                                    last_hover_focus_ts = now
                                    if (
                                        bool((cfg.get("sound") or {}).get("hover_ticks", True))
                                        and next_id != last_hover_sound_pane_id
                                    ):
                                        try:
                                            from panemog.atari_sfx import play_cue

                                            tiled = sorted(
                                                (
                                                    normalize_pane_id(p.get("id"))
                                                    for p in tab_panes
                                                    if not p.get("is_plugin")
                                                    and not p.get("is_floating")
                                                    and not p.get("is_suppressed")
                                                    and p.get("id") is not None
                                                ),
                                                key=lambda pid_s: (0, int(pid_s)) if pid_s.isdigit() else (1, pid_s),
                                            )
                                            slot = (tiled.index(next_id) + 1) if next_id in tiled else 1
                                            play_cue("hover", cfg, slot=slot)
                                        except Exception:
                                            pass
                                    last_hover_sound_pane_id = next_id
                except Exception as exc:
                    log(f"[{session}] hover focus tick error: {exc!r}")
            elif hover_focus and front_rect is not None and eye_focus_active:
                prev_left_down = False
                cur_clicks = get_left_click_count()
                if cur_clicks is not None:
                    last_left_clicks = cur_clicks
                tracker.pending_pane_id = None
                mouse_pos = get_mouse_location()
                if mouse_pos is not None:
                    tracker.last_mouse_pos = mouse_pos
            elif hover_focus and front_rect is None:
                prev_left_down = False
                cur_clicks = get_left_click_count()
                if cur_clicks is not None:
                    last_left_clicks = cur_clicks
                tracker.step(now, None, None, None)
            else:
                prev_left_down = False
                cur_clicks = get_left_click_count()
                if cur_clicks is not None:
                    last_left_clicks = cur_clicks

            if wispr_auto_enter:
                try:
                    dictations = wispr.poll_new_dictations(
                        db_path,
                        app_bundle=app_bundle,
                    )
                    for item in dictations:
                        deliver_wispr_enter(
                            session,
                            item["pastedText"],
                            delay_ms=enter_delay_ms,
                            cfg=cfg,
                        )
                except Exception as exc:
                    log(f"[{session}] wispr auto-enter error: {exc!r}")

            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if stop_requested:
                break

            sleep_sec = 0.05 if front_rect is not None else 0.25
            time.sleep(sleep_sec)
    finally:
        if installed_signals:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
                signal.signal(signal.SIGINT, prev_sigint)
            except (ValueError, TypeError):
                pass
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            lock_file.close()
        except OSError:
            pass

    return 0


def _emit_mouse_status(payload: dict[str, Any], use_json: bool, message: str | None = None) -> None:
    if use_json:
        print(json.dumps(payload, indent=2))
        return
    if message:
        print(message)
        return
    state = "running" if payload.get("running") else "stopped"
    pid_part = f" (pid {payload['pid']})" if payload.get("pid") else ""
    hover_str = "on" if payload.get("hover_focus") else "off"
    if payload.get("hover_focus") and payload.get("eye_focus_active"):
        hover_str = "on (paused: eye focus active)"
    wispr_str = "on" if payload.get("wispr_auto_enter") else "off"
    db_state = "found" if payload.get("wispr_db_exists") else "missing"
    print(f"Mouse daemon ({payload.get('session')}): {state}{pid_part}")
    print(f"  hover-focus:      {hover_str}")
    print(f"  wispr-auto-enter: {wispr_str} (db {db_state}: {payload.get('wispr_db_path')})")
    if not payload.get("platform_supported"):
        print("  note: macOS only")


def cmd_mouse(args: argparse.Namespace) -> int:
    """Execute the ``mog mouse`` CLI subcommand."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )
    action = str(getattr(args, "action", None) or "status").strip().lower()
    use_json = bool(getattr(args, "json", False))

    if action not in _MOUSE_ACTIONS:
        msg = f"Unknown mouse action {action!r}."
        if use_json:
            print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
        else:
            print(msg, file=sys.stderr)
        return 2

    if action == "status":
        status = mouse_daemon_status(session, cfg)
        _emit_mouse_status(status, use_json)
        return 0

    if action == "start":
        if sys.platform != "darwin":
            status = mouse_daemon_status(session, cfg)
            payload = {"ok": False, "action": "start", "error": "macOS only", **status}
            if use_json:
                print(json.dumps(payload, indent=2))
            else:
                print("Mouse daemon requires macOS.", file=sys.stderr)
            return 1
        hover_focus, wispr_auto_enter = load_mouse_flags(session, cfg)
        if not hover_focus and not wispr_auto_enter:
            status = mouse_daemon_status(session, cfg)
            payload = {
                "ok": False,
                "action": "start",
                "error": "Both hover_focus and wispr_auto_enter are disabled (run 'mog mouse on').",
                **status,
            }
            if use_json:
                print(json.dumps(payload, indent=2))
            else:
                print(payload["error"], file=sys.stderr)
            return 1
        started = ensure_mouse_daemon(session, config_path=config_override, cfg=cfg)
        status = mouse_daemon_status(session, cfg)
        payload = {"ok": bool(started), "action": "start", **status}
        _emit_mouse_status(
            payload,
            use_json,
            f"Mouse daemon {'started' if started else 'failed to start'} for session {session!r}",
        )
        return 0 if started else 1

    if action == "stop":
        stopped = stop_mouse_daemon(session)
        status = mouse_daemon_status(session, cfg)
        payload = {"ok": True, "action": "stop", "stopped": stopped, **status}
        msg = (
            f"Stopped mouse daemon for session {session!r}"
            if stopped
            else f"Mouse daemon was not running for session {session!r}"
        )
        _emit_mouse_status(payload, use_json, msg)
        return 0

    if action == "on":
        flags = save_mouse_flags(session, hover_focus=True, wispr_auto_enter=True, cfg=cfg)
        started = ensure_mouse_daemon(session, config_path=config_override, cfg=cfg)
        status = mouse_daemon_status(session, cfg)
        payload = {"ok": True, "action": "on", "started": started, **status, **flags}
        _emit_mouse_status(payload, use_json, f"Enabled hover-focus & wispr-auto-enter for {session!r}")
        return 0

    if action == "off":
        flags = save_mouse_flags(session, hover_focus=False, wispr_auto_enter=False, cfg=cfg)
        stopped = stop_mouse_daemon(session)
        status = mouse_daemon_status(session, cfg)
        payload = {"ok": True, "action": "off", "stopped": stopped, **status, **flags}
        _emit_mouse_status(payload, use_json, f"Disabled hover-focus & wispr-auto-enter for {session!r}")
        return 0

    if action == "hover-on":
        flags = save_mouse_flags(session, hover_focus=True, cfg=cfg)
        started = ensure_mouse_daemon(session, config_path=config_override, cfg=cfg)
        status = mouse_daemon_status(session, cfg)
        payload = {"ok": True, "action": "hover-on", "started": started, **status, **flags}
        _emit_mouse_status(payload, use_json, f"Enabled hover-focus for {session!r}")
        return 0

    if action == "hover-off":
        flags = save_mouse_flags(session, hover_focus=False, cfg=cfg)
        stopped = False
        if not flags["hover_focus"] and not flags["wispr_auto_enter"]:
            stopped = stop_mouse_daemon(session)
        status = mouse_daemon_status(session, cfg)
        payload = {"ok": True, "action": "hover-off", "stopped": stopped, **status, **flags}
        _emit_mouse_status(payload, use_json, f"Disabled hover-focus for {session!r}")
        return 0

    if action == "wispr-on":
        flags = save_mouse_flags(session, wispr_auto_enter=True, cfg=cfg)
        started = ensure_mouse_daemon(session, config_path=config_override, cfg=cfg)
        status = mouse_daemon_status(session, cfg)
        payload = {"ok": True, "action": "wispr-on", "started": started, **status, **flags}
        _emit_mouse_status(payload, use_json, f"Enabled wispr-auto-enter for {session!r}")
        return 0

    # action == "wispr-off"
    flags = save_mouse_flags(session, wispr_auto_enter=False, cfg=cfg)
    stopped = False
    if not flags["hover_focus"] and not flags["wispr_auto_enter"]:
        stopped = stop_mouse_daemon(session)
    status = mouse_daemon_status(session, cfg)
    payload = {"ok": True, "action": "wispr-off", "stopped": stopped, **status, **flags}
    _emit_mouse_status(payload, use_json, f"Disabled wispr-auto-enter for {session!r}")
    return 0


def cmd__mouse(args: argparse.Namespace) -> int:
    """Execute the hidden ``mog _mouse`` daemon entry point."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = str(getattr(args, "session", "") or "").strip() or str(cfg["grid"]["session"])
    return run_mouse_daemon(session, cfg)
