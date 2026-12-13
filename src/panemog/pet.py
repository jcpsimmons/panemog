"""Synthwave pixel cyber-pet overlay daemon and ASCII mascot (`mog pet`)."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import math
import os
import random
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from panemog.config import load_config
from panemog.mouse_clear import parse_session_from_title
from panemog.mouse_daemon import (
    _acknowledge_pane_click,
    _build_state_map,
    _filter_active_tab_panes,
    get_frontmost_window_if_owner,
    get_frontmost_window_info_if_owner,
    get_left_click_count,
    get_mouse_location,
    is_mouse_button_down,
    query_wezterm_active_pane,
)

_DICTATION_HOLD_BUTTONS: tuple[int, ...] = (2, 3, 4, 5, 6, 7)

_ORIG_GET_FRONTMOST_WINDOW = get_frontmost_window_if_owner
from panemog.pet_brain import (
    BEHAVIOR_CHAPTERS,
    CHATTER_MODES,
    PET_ANIMATION_GROUPS,
    PET_ANIMATIONS,
    PET_SKIN_CHOICES,
    PET_SNACKS,
    PET_TOYS,
    PetBrain,
    SNACK_REACTIONS,
    build_pane_cities,
    compute_collectibles,
    load_pet_brain_state,
    load_pet_memory,
    render_pet_journal,
    resolve_companion_tier,
    sanitize_pet_name,
    save_pet_memory,
)
from panemog.pet_quips import (
    QUIP_CATEGORIES,
    compose_window_quip,
    pick_quip,
    total_quip_count,
)
from panemog.pet_eye import (
    GazeCursorFilter,
    run_eye_boot_tui,
    write_eye_boot_status,
    eye_is_calibrated,
    EYE_CALIBRATION_DISCLAIMER,
    EYE_MODES,
    EXPORT_FORMATS,
    EyeTrackRecorder,
    GazePaneFocusTracker,
    GazeStabilizer,
    OnlineClickCalibrator,
    _atomic_write_text as _eye_atomic_write,
    apply_calibration,
    build_layout_calibration_targets,
    compute_calibration_offset,
    export_eye_track,
    list_cameras,
    list_eye_tracks,
    load_pet_eye_config,
    locate_gaze_pane,
    resolve_eye_track_path,
    resolve_eye_tracker_cmd,
    run_eye_calibration_tui,
    run_eye_pursuit_calibration_tui,
    run_eye_topbar_tui,
    save_pet_eye_config,
    setup_sota_eye_runtime,
    sota_runtime_status,
    EyeSetupProgress,
    UNIGAZE_MODELS,
    eye_download_plan,
)
from panemog.state import (
    _safe_segment,
    list_pane_states,
    log,
    normalize_pane_id,
    state_dir,
)
from panemog.eye_voice import CLOSED_EAR as VOICE_CLOSED_EAR
from panemog.eye_voice import VoiceFollower, agent_status_from_title
from panemog.zellij import (
    close_pane,
    dump_screen,
    write_bytes,
    focus_pane_id,
    list_panes,
    list_sessions,
    list_tabs,
    new_pane,
    set_pane_border_style,
    set_session_theme_mode,
)

_PET_ACTIONS = (
    "status",
    "on",
    "off",
    "toggle",
    "once",
    "tricks",
    "trick",
    "feed",
    "play",
    "say",
    "quip",
    "talk",
    "game",
    "pat",
    "skin",
    "mood",
    "name",
    "journal",
    "eye",
)
_DEFAULT_SWIFTC = "/usr/bin/swiftc"
# Seconds the overlay may stay hidden before the eye tracker (and camera) is stopped.
EYE_HIDE_GRACE_S = 120.0
PET_BINARY_NAME = "panemog-pet-overlay"
PET_SOURCE_PATH = Path(__file__).resolve().parent / "assets" / "pet_overlay.swift"


def _find_swiftc() -> str | None:
    """Locate the Swift compiler binary on macOS."""
    if os.path.isfile(_DEFAULT_SWIFTC) and os.access(_DEFAULT_SWIFTC, os.X_OK):
        return _DEFAULT_SWIFTC
    return shutil.which("swiftc")


def pet_binary_path(cache_dir: Path | str | None = None) -> Path:
    """Return the cached compiled overlay binary path."""
    base = Path(cache_dir).expanduser() if cache_dir is not None else state_dir()
    return base / "bin" / PET_BINARY_NAME


def _atomic_write_text(path: Path, text: str, prefix: str) -> None:
    """Write ``text`` atomically to ``path`` via a sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=prefix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def ensure_pet_binary(
    cache_dir: Path | str | None = None,
    *,
    force: bool = False,
    source_path: Path | str | None = None,
) -> Path | None:
    """Compile ``pet_overlay.swift`` into ``cache_dir/bin/panemog-pet-overlay`` if needed.

    Recompiles only when the cached executable is missing, older than the Swift
    source, its SHA-256 stamp mismatches, or ``force`` is True. Returns ``None``
    quietly on non-macOS systems, missing ``swiftc``, or compile errors.
    """
    if sys.platform != "darwin":
        return None

    src = Path(source_path) if source_path is not None else PET_SOURCE_PATH
    try:
        if not src.is_file():
            log(f"pet overlay skipped: source missing at {src}")
            return None
        src_stat = src.stat()
        source_hash = hashlib.sha256(src.read_bytes()).hexdigest()
    except OSError as exc:
        log(f"pet overlay source read failed: {exc!r}")
        return None

    bin_path = pet_binary_path(cache_dir)
    stamp_path = bin_path.with_suffix(".sha256")

    if not force and bin_path.is_file() and os.access(bin_path, os.X_OK):
        try:
            bin_stat = bin_path.stat()
            stamp_hash = (
                stamp_path.read_text(encoding="utf-8").strip()
                if stamp_path.is_file()
                else None
            )
            hash_ok = stamp_hash is None or stamp_hash == source_hash
            if hash_ok and bin_stat.st_mtime_ns >= src_stat.st_mtime_ns:
                return bin_path
        except OSError:
            pass

    swiftc = _find_swiftc()
    if not swiftc:
        log("pet overlay skipped: swiftc not found")
        return None

    tmp_path = ""
    try:
        bin_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=bin_path.parent, prefix=".tmp-pet-bin-")
        os.close(fd)
        res = subprocess.run(
            [swiftc, "-O", str(src), "-o", tmp_path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode != 0 or not os.path.isfile(tmp_path):
            err = (res.stderr or res.stdout or "").strip()[:300]
            log(f"pet overlay compile failed (rc={res.returncode}): {err}")
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            return None

        os.chmod(tmp_path, 0o755)
        os.replace(tmp_path, bin_path)
        _atomic_write_text(stamp_path, f"{source_hash}\n", ".tmp-pet-stamp-")
        return bin_path
    except Exception as exc:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        log(f"pet overlay compile error: {exc!r}")
        return None


def _pane_id(pane: dict[str, Any]) -> str:
    """Extract and normalize a pane's ID without dropping integer ``0``."""
    raw = pane.get("id")
    return normalize_pane_id(raw) if raw is not None else ""


def _coerce_state_map(
    states: dict[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """Normalize pane states (dict or sequence) into ``{norm_pane_id: state}``."""
    if not states:
        return {}
    if isinstance(states, dict):
        out: dict[str, dict[str, Any]] = {}
        for key, value in states.items():
            if not isinstance(value, dict):
                continue
            raw_id = value.get("pane_id")
            norm = normalize_pane_id(raw_id if raw_id is not None else key)
            if norm:
                out[norm] = value
        return out
    return _build_state_map(states)


def _grid_dimensions(panes: Sequence[dict[str, Any]]) -> tuple[int, int]:
    """Return total ``(max_col, max_row)`` spanned by Zellij pane coordinates."""
    max_col = 0
    max_row = 0
    for pane in panes:
        try:
            px = int(pane.get("pane_x") or 0)
            py = int(pane.get("pane_y") or 0)
            pw = int(pane.get("pane_columns") or 0)
            ph = int(pane.get("pane_rows") or 0)
        except (TypeError, ValueError):
            continue
        max_col = max(max_col, px + max(0, pw))
        max_row = max(max_row, py + max(0, ph))
    return max_col, max_row


def _pane_screen_rect(
    pane: dict[str, Any],
    win_rect: tuple[float, float, float, float],
    max_col: int,
    max_row: int,
) -> tuple[float, float, float, float]:
    """Map one Zellij pane's grid geometry into global screen ``(l, t, r, b)``."""
    wx, wy, ww, wh = (
        float(win_rect[0]),
        float(win_rect[1]),
        float(win_rect[2]),
        float(win_rect[3]),
    )
    if max_col <= 0 or max_row <= 0:
        return (wx, wy, wx + ww, wy + wh)
    try:
        px = float(pane.get("pane_x") or 0)
        py = float(pane.get("pane_y") or 0)
        pw = float(pane.get("pane_columns") or 0)
        ph = float(pane.get("pane_rows") or 0)
    except (TypeError, ValueError):
        return (wx, wy, wx + ww, wy + wh)
    if pw <= 0 or ph <= 0:
        return (wx, wy, wx + ww, wy + wh)

    left = wx + (px / max_col) * ww
    right = wx + ((px + pw) / max_col) * ww
    top = wy + (py / max_row) * wh
    bottom = wy + ((py + ph) / max_row) * wh
    return (left, top, right, bottom)


def _clamp_to_window(
    x: float,
    y: float,
    win_rect: tuple[float, float, float, float],
) -> tuple[float, float]:
    """Keep the pet sprite center comfortably inside the WezTerm window."""
    wx, wy, ww, wh = (
        float(win_rect[0]),
        float(win_rect[1]),
        float(win_rect[2]),
        float(win_rect[3]),
    )
    pad_x = min(36.0, max(0.0, ww * 0.25))
    pad_top = min(40.0, max(0.0, wh * 0.25))
    pad_bot = min(28.0, max(0.0, wh * 0.25))
    cx = min(max(x, wx + pad_x), wx + ww - pad_x)
    cy = min(max(y, wy + pad_top), wy + wh - pad_bot)
    return (round(cx, 1), round(cy, 1))


def _pane_sort_key(pane: dict[str, Any]) -> tuple[int, int, int, str]:
    """Deterministic top-to-bottom, left-to-right pane ordering."""
    try:
        py = int(pane.get("pane_y") or 0)
    except (TypeError, ValueError):
        py = 0
    try:
        px = int(pane.get("pane_x") or 0)
    except (TypeError, ValueError):
        px = 0
    norm = _pane_id(pane)
    return (py, px, 0 if norm.isdigit() else 1, norm.zfill(8) if norm.isdigit() else norm)


def select_pet_target(
    panes: Sequence[dict[str, Any]],
    states: dict[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
    front_win_rect: tuple[float, float, float, float] | None,
    now: float = 0.0,
    *,
    tabs: Sequence[dict[str, Any]] | None = None,
    celebrate_until: float = 0.0,
    celebrate_pane_id: str | None = None,
    last_x: float | None = None,
) -> dict[str, Any]:
    """Compute the cyber-pet target coordinates, mood, label, and visibility.

    Priority order:
      1. Unfocused ``waiting`` pane -> top-right edge inside pane (``alert``, ``"!"``)
      2. Unfocused ``done`` flash pane -> top-right edge inside pane (``alert``, ``"READY"``)
      3. Active ``celebrate`` window -> cheer above acknowledged pane (``celebrate``, ``"★"``)
      4. Active ``working`` pane -> gentle patrol along border (``working``)
      5. All idle/fresh -> curl up quietly in bottom-right corner (``idle``)
      6. WezTerm not frontmost (``front_win_rect is None``) -> ``{"hide": True}``
    """
    if (
        front_win_rect is None
        or len(front_win_rect) != 4
        or float(front_win_rect[2]) <= 0
        or float(front_win_rect[3]) <= 0
    ):
        return {
            "x": 0.0,
            "y": 0.0,
            "mood": "idle",
            "label": "",
            "flip": False,
            "hide": True,
            "pane_id": None,
        }

    win_rect = (
        float(front_win_rect[0]),
        float(front_win_rect[1]),
        float(front_win_rect[2]),
        float(front_win_rect[3]),
    )
    state_map = _coerce_state_map(states)
    pane_list = [p for p in panes if isinstance(p, dict)]
    tab_list = [t for t in (tabs or []) if isinstance(t, dict)]
    tab_panes, _floating = _filter_active_tab_panes(pane_list, tab_list)

    max_col, max_row = _grid_dimensions(tab_panes or pane_list)
    candidates = sorted(
        (
            p
            for p in tab_panes
            if not p.get("is_plugin") and not p.get("is_suppressed")
        ),
        key=_pane_sort_key,
    )

    def _alert_for_pane(pane: dict[str, Any], label: str) -> dict[str, Any]:
        left, top, right, bottom = _pane_screen_rect(pane, win_rect, max_col, max_row)
        raw_x = right - min(38.0, max(12.0, (right - left) * 0.2))
        raw_y = top + min(42.0, max(12.0, (bottom - top) * 0.25))
        tx, ty = _clamp_to_window(raw_x, raw_y, win_rect)
        flip = (tx < last_x) if last_x is not None else False
        return {
            "x": tx,
            "y": ty,
            "mood": "alert",
            "label": label,
            "flip": bool(flip),
            "hide": False,
            "pane_id": _pane_id(pane) or None,
        }

    # 1. Unfocused waiting pane
    for pane in candidates:
        if pane.get("is_focused"):
            continue
        pid = _pane_id(pane)
        st = state_map.get(pid, {})
        if st.get("status") == "waiting":
            return _alert_for_pane(pane, "!")

    # 2. Unfocused done flash pane
    for pane in candidates:
        if pane.get("is_focused"):
            continue
        pid = _pane_id(pane)
        st = state_map.get(pid, {})
        if st.get("flash_mode") == "done":
            return _alert_for_pane(pane, "READY")

    # Optional brief celebration after clearing / completing an alert
    if now < celebrate_until:
        norm_celebrate = normalize_pane_id(celebrate_pane_id) if celebrate_pane_id else ""
        target_pane = next(
            (
                p
                for p in candidates
                if norm_celebrate and _pane_id(p) == norm_celebrate
            ),
            None,
        )
        if target_pane is not None:
            left, top, right, bottom = _pane_screen_rect(
                target_pane, win_rect, max_col, max_row
            )
            raw_x = (left + right) * 0.5
            raw_y = top + min(44.0, max(14.0, (bottom - top) * 0.28))
            pid_out: str | None = norm_celebrate
        else:
            wx, wy, ww, wh = win_rect
            raw_x = wx + ww - min(48.0, ww * 0.2)
            raw_y = wy + wh - min(36.0, wh * 0.2)
            pid_out = None
        tx, ty = _clamp_to_window(raw_x, raw_y, win_rect)
        return {
            "x": tx,
            "y": ty,
            "mood": "celebrate",
            "label": "★",
            "flip": False,
            "hide": False,
            "pane_id": pid_out,
        }

    # 3. Active working pane -> patrol gently along the bottom border
    working = [
        p
        for p in candidates
        if state_map.get(_pane_id(p), {}).get("status") == "working"
    ]
    if working:
        chosen = next((p for p in working if p.get("is_focused")), working[0])
        left, top, right, bottom = _pane_screen_rect(chosen, win_rect, max_col, max_row)
        span = max(0.0, (right - left) - 72.0)
        cx = (left + right) * 0.5
        wave = math.sin(now * 1.4)
        vel = math.cos(now * 1.4)
        raw_x = cx + wave * (span * 0.38)
        raw_y = bottom - min(28.0, max(10.0, (bottom - top) * 0.2))
        tx, ty = _clamp_to_window(raw_x, raw_y, win_rect)
        return {
            "x": tx,
            "y": ty,
            "mood": "working",
            "label": "",
            "flip": bool(vel < 0.0),
            "hide": False,
            "pane_id": _pane_id(chosen) or None,
        }

    # 4. All idle/fresh -> curl up quietly in bottom-right corner
    wx, wy, ww, wh = win_rect
    tx, ty = _clamp_to_window(
        wx + ww - min(44.0, ww * 0.15),
        wy + wh - min(34.0, wh * 0.15),
        win_rect,
    )
    return {
        "x": tx,
        "y": ty,
        "mood": "idle",
        "label": "",
        "flip": False,
        "hide": False,
        "pane_id": None,
    }


def render_ascii_pet(
    states: dict[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
    tick: int = 0,
    *,
    celebrate: bool = False,
) -> list[str]:
    """Render a compact 3-line (<= 14 chars wide) ASCII/pixel mascot for ``mog top``."""
    state_map = _coerce_state_map(states)
    values = list(state_map.values())
    frame = int(tick) % 4

    if celebrate or any(st.get("status") == "celebrate" for st in values):
        if frame == 0:
            return [
                " ★ /\\__/\\ ★ ",
                "  ★(^ω^)★   ",
                "   /    \\   ",
            ]
        if frame == 1:
            return [
                " * /\\__/\\ * ",
                "  ★(^ω^)★   ",
                "   \\    /   ",
            ]
        if frame == 2:
            return [
                " ✦ /\\__/\\ ✦ ",
                "  (^ω^) ♪   ",
                "   /|  |\\   ",
            ]
        return [
            " + /\\__/\\ + ",
            "  ★(^▽^)★   ",
            "   \\    /   ",
        ]

    if any(
        st.get("status") == "waiting" or st.get("flash_mode") == "done"
        for st in values
    ):
        if frame % 2 == 0:
            return [
                "  /\\__/\\ !  ",
                " ( o.o  )   ",
                "  d    b    ",
            ]
        return [
            "  /\\__/\\ !! ",
            " ( O.O  )   ",
            "   b  d     ",
        ]

    if any(st.get("status") == "working" for st in values):
        if frame == 0:
            return [
                "   /\\__/\\   ",
                "  [^.^] ♪   ",
                "   >    <   ",
            ]
        if frame == 1:
            return [
                "   /\\__/\\   ",
                "  [^.^] ♪♪  ",
                "   <    >   ",
            ]
        if frame == 2:
            return [
                "   /\\__/\\   ",
                "  [o.o] ~_  ",
                "   d____b   ",
            ]
        return [
            "   /\\__/\\   ",
            "  [^-^] ♫   ",
            "   >____<   ",
        ]

    if frame == 0:
        return [
            "   /\\__/\\   ",
            "  (-.-) zZ  ",
            "  (______)  ",
        ]
    if frame == 1:
        return [
            "   /\\__/\\   ",
            "  (-.-) zZ  ",
            "   (____)   ",
        ]
    if frame == 2:
        return [
            "   /\\__/\\   ",
            "  (o.o) ·   ",
            "  (______)  ",
        ]
    return [
        "   /\\__/\\   ",
        "  (-ω-) ~   ",
        "  (______)  ",
    ]


def pet_lock_path(session: str) -> Path:
    """Return the flock lock file path for the ``mog pet`` daemon."""
    return state_dir() / f"pet-{_safe_segment(session)}.lock"


def pet_flags_path(session: str) -> Path:
    """Return the runtime toggle JSON file path for ``mog pet``."""
    return state_dir() / f"pet-flags-{_safe_segment(session)}.json"


def pet_trick_path(session: str) -> Path:
    """Return the one-shot trick trigger JSON file path for ``mog pet trick``."""
    return state_dir() / f"pet-trick-{_safe_segment(session)}.json"


def pet_actions_path(session: str) -> Path:
    """Return the queued interactive actions JSON file path for ``mog pet``."""
    return state_dir() / f"pet-actions-{_safe_segment(session)}.json"


def queue_pet_action(
    session: str,
    action: dict[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Append an interactive CyberPet action for the running ``mog _pet`` daemon."""
    ts = float(now if now is not None else time.time())
    entry = {**action, "ts": ts}
    path = pet_actions_path(session)
    existing: list[dict[str, Any]] = []
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                existing = [item for item in raw if isinstance(item, dict)]
        except (OSError, ValueError):
            existing = []
    existing.append(entry)
    if len(existing) > 20:
        existing = existing[-20:]
    _atomic_write_text(path, json.dumps(existing), ".tmp-pet-act-")
    return entry


def _consume_pet_actions(session: str, *, max_age_sec: float = 15.0) -> list[dict[str, Any]]:
    """Read and remove queued interactive CyberPet actions if fresh."""
    path = pet_actions_path(session)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        try:
            path.unlink()
        except OSError:
            pass
        if not isinstance(raw, list):
            return []
        now_val = time.time()
        out: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            ts = float(item.get("ts") or 0.0)
            if (now_val - ts) <= max_age_sec:
                out.append(item)
        return out
    except (OSError, ValueError, TypeError):
        return []


_VALID_GAME_MODES: frozenset[str] = frozenset({"off", "missile", "missile-auto", "breakout", "auto"})


def pet_game_state_path(session: str) -> Path:
    """Return active game mode JSON file path for ``session``."""
    return state_dir() / f"pet-game-{_safe_segment(session)}.json"


def load_pet_game_mode(session: str) -> str:
    """Return currently active game mode for ``session`` (``off`` when inactive)."""
    path = pet_game_state_path(session)
    if not path.is_file():
        return "off"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            mode = str(raw.get("mode") or "off").strip().lower()
            if mode in _VALID_GAME_MODES:
                return mode
    except (OSError, ValueError):
        pass
    return "off"


def save_pet_game_mode(session: str, mode: str) -> dict[str, Any]:
    """Persist active CyberPet game mode atomically."""
    cleaned = str(mode or "off").strip().lower()
    if cleaned not in _VALID_GAME_MODES:
        cleaned = "off"
    payload = {"mode": cleaned, "ts": round(time.time(), 1)}
    _atomic_write_text(pet_game_state_path(session), json.dumps(payload), ".tmp-pet-game-")
    return payload


def trigger_pet_trick(
    session: str,
    trick_name: str = "random",
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Queue a one-shot animation trick for the running ``mog _pet`` daemon."""
    cleaned = str(trick_name or "random").strip().lower()
    if cleaned == "random" or not cleaned:
        chosen = random.choice(PET_ANIMATIONS)
    elif cleaned in PET_ANIMATIONS:
        chosen = cleaned
    else:
        raise ValueError(
            f"Unknown pet trick {trick_name!r}. Run 'mog pet tricks' to list all {len(PET_ANIMATIONS)}."
        )
    ts = float(now if now is not None else time.time())
    payload = {"trick": chosen, "ts": ts}
    _atomic_write_text(pet_trick_path(session), json.dumps(payload), ".tmp-pet-trick-")
    return payload


def _consume_pet_trick(session: str, *, max_age_sec: float = 15.0) -> str | None:
    """Read and remove a queued one-shot trick if fresh."""
    path = pet_trick_path(session)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        try:
            path.unlink()
        except OSError:
            pass
        if not isinstance(raw, dict):
            return None
        trick = str(raw.get("trick") or "").strip()
        ts = float(raw.get("ts") or 0.0)
        if trick in PET_ANIMATIONS and (time.time() - ts) <= max_age_sec:
            return trick
    except (OSError, ValueError, TypeError):
        pass
    return None


def _acquire_pet_lock(session: str):
    """Acquire an exclusive non-blocking flock for ``session``; return open file or None."""
    lock_path = pet_lock_path(session)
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


def _probe_pet_lock(session: str) -> tuple[bool, int | None]:
    """Return ``(is_running, pid)`` by probing the non-blocking pet daemon flock."""
    lock_path = pet_lock_path(session)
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


def load_pet_enabled(session: str, cfg: dict[str, Any] | None = None) -> bool:
    """Return effective ``pet_enabled`` flag from config + runtime overrides."""
    effective_cfg = cfg if cfg is not None else load_config()
    pet_cfg = effective_cfg.get("pet", {}) if isinstance(effective_cfg, dict) else {}
    enabled = bool(pet_cfg.get("enabled", False)) if isinstance(pet_cfg, dict) else False

    flags_path = pet_flags_path(session)
    if flags_path.is_file():
        try:
            data = json.loads(flags_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("pet_enabled"), bool):
                enabled = data["pet_enabled"]
        except (OSError, ValueError):
            pass
    return enabled


def save_pet_enabled(
    session: str,
    enabled: bool,
    cfg: dict[str, Any] | None = None,
) -> dict[str, bool]:
    """Atomically save runtime ``pet_enabled`` flag for ``session``."""
    _ = cfg
    payload = {"pet_enabled": bool(enabled)}
    path = pet_flags_path(session)
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False), ".tmp-pet-flags-")
    return payload


def ensure_pet_daemon(
    session: str,
    *,
    config_path: str | Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Ensure a single detached ``mog _pet <session>`` daemon is running on macOS."""
    if sys.platform != "darwin" or os.environ.get("PANEMOG_NO_PET_DAEMON"):
        return False
    effective_cfg = cfg if cfg is not None else load_config(config_path)
    if not load_pet_enabled(session, effective_cfg):
        return False

    running, _pid = _probe_pet_lock(session)
    if running:
        return True

    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    cmd = [sys.executable, "-m", "panemog", "_pet", session]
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


def stop_pet_daemon(session: str) -> bool:
    """Stop a running pet daemon for ``session`` via SIGTERM."""
    running, pid = _probe_pet_lock(session)
    if not running or pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False

    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        still_running, _ = _probe_pet_lock(session)
        if not still_running:
            return True
        time.sleep(0.02)

    still_running, _ = _probe_pet_lock(session)
    return not still_running


def pet_status(
    session: str,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return structured status dict for ``mog pet status``."""
    effective_cfg = cfg if cfg is not None else load_config()
    running, pid = _probe_pet_lock(session)
    enabled = load_pet_enabled(session, effective_cfg)
    bin_path = pet_binary_path()
    mem = load_pet_memory()
    live = load_pet_brain_state(session) or {}
    tier = int(live.get("tier", resolve_companion_tier(mem)))
    collectibles = compute_collectibles(mem, tier=tier)
    return {
        "session": session,
        "name": mem.get("name", "MOG"),
        "skin": live.get("skin", mem.get("skin", "synth")),
        "chatter": live.get("chatter", mem.get("chatter", "normal")),
        "quips_spoken": mem.get("quips_spoken", 0),
        "quip_corpus_size": total_quip_count(),
        "running": running,
        "pid": pid,
        "enabled": enabled,
        "pet_enabled": enabled,
        "binary_path": str(bin_path),
        "binary_exists": bin_path.is_file() and os.access(bin_path, os.X_OK),
        "platform_supported": sys.platform == "darwin",
        "animation_count": len(PET_ANIMATIONS),
        "chapter": live.get("chapter"),
        "anim": live.get("anim"),
        "circadian": live.get("circadian"),
        "idle_stage": live.get("idle_stage"),
        "energy": live.get("energy"),
        "overdrive": live.get("overdrive", False),
        "tier": tier,
        "daily_vibe": live.get("daily_vibe", mem.get("daily_vibe")),
        "days_seen": len(mem.get("days_seen", ())),
        "alerts_resolved": mem.get("alerts_resolved", 0),
        "turns_witnessed": mem.get("turns_witnessed", 0),
        "pets_given": mem.get("pets_given", 0),
        "snacks_eaten": mem.get("snacks_eaten", 0),
        "toys_played": mem.get("toys_played", 0),
        "breakout_high_score": mem.get("breakout_high_score", 0),
        "missile_high_score": mem.get("missile_high_score", 0),
        "active_game": load_pet_game_mode(session),
        "eye": load_pet_eye_config(session),
        "collectibles": collectibles,
    }


def _spawn_overlay(binary_path: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [str(binary_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )


def _spawn_eye_tracker(cmd_or_bin: Path | Sequence[str], eye_cfg: dict[str, Any]) -> subprocess.Popen[str]:
    if isinstance(cmd_or_bin, (list, tuple)):
        cmd = [str(x) for x in cmd_or_bin]
    else:
        cmd = [str(cmd_or_bin)]
    cmd.extend(["--fps", str(float(eye_cfg.get("fps") or 15.0))])
    cam = str(eye_cfg.get("camera") or "").strip()
    if cam:
        cmd.extend(["--camera", cam])
    for key, flag in (
        ("hfov", "--hfov"),
        ("screen_w_mm", "--screen-w-mm"),
        ("screen_h_mm", "--screen-h-mm"),
        ("cam_offset_mm", "--cam-offset-mm"),
    ):
        val = eye_cfg.get(key)
        if val:
            cmd.extend([flag, str(float(val))])
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )


def _close_eye_tracker(proc: Any) -> None:
    if proc is None:
        return
    try:
        if getattr(proc, "poll", lambda: None)() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
                proc.wait(timeout=1.0)
        else:
            proc.wait(timeout=0.5)
    except Exception:
        pass
    stdout = getattr(proc, "stdout", None)
    if stdout is not None:
        try:
            stdout.close()
        except Exception:
            pass


def _poll_overlay_events(proc: Any, buf_holder: list[str]) -> list[dict[str, Any]]:
    """Non-blocking read of JSON event lines emitted by a child process."""
    stdout = getattr(proc, "stdout", None)
    if stdout is None:
        return []
    events: list[dict[str, Any]] = []
    try:
        fd = stdout.fileno()
    except (AttributeError, OSError, ValueError, io.UnsupportedOperation):
        try:
            text = stdout.read()
        except Exception:
            return []
        if not text:
            return []
        buf_holder[0] += text
        while "\n" in buf_holder[0]:
            line, rest = buf_holder[0].split("\n", 1)
            buf_holder[0] = rest
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    events.append(parsed)
            except ValueError:
                pass
        return events
    try:
        while True:
            ready, _, _ = select.select([fd], [], [], 0.0)
            if not ready:
                break
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            buf_holder[0] += chunk.decode("utf-8", errors="replace")
            while "\n" in buf_holder[0]:
                line, rest = buf_holder[0].split("\n", 1)
                buf_holder[0] = rest
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        events.append(parsed)
                except ValueError:
                    pass
    except (OSError, ValueError):
        pass
    return events


def _play_pet_sfx(cue: str, *, volume: float = 0.30) -> None:
    """Trigger subtle non-blocking Atari SFX if sound mode is active."""
    try:
        from panemog.atari_sfx import is_sound_enabled, play_cue

        if is_sound_enabled():
            play_cue(cue, volume=volume)
    except Exception:
        pass


def _send_overlay_cmd(proc: Any, payload: dict[str, Any]) -> bool:
    stdin = getattr(proc, "stdin", None)
    if stdin is None:
        return False
    try:
        stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
        stdin.flush()
        return True
    except OSError:
        return False


def _close_overlay(proc: Any) -> None:
    if proc is None:
        return
    stdin = getattr(proc, "stdin", None)
    if stdin is not None:
        try:
            stdin.close()
        except OSError:
            pass
    try:
        proc.wait(timeout=1.0)
        return
    except Exception:
        pass
    try:
        proc.terminate()
        proc.wait(timeout=0.5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _window_for_session(
    session: str,
    owner_hint: str,
    cached_wt_pane: dict[str, Any] | None,
    last_wt_ts: float,
    now: float,
) -> tuple[tuple[float, float, float, float] | None, dict[str, Any] | None, float]:
    """Return frontmost window rect only if WezTerm is active on ``session``."""
    if get_frontmost_window_if_owner is _ORIG_GET_FRONTMOST_WINDOW:
        info = get_frontmost_window_info_if_owner(owner_hint)
        if info is None:
            return None, cached_wt_pane, last_wt_ts
        front_rect, front_title = info
    else:
        front_rect = get_frontmost_window_if_owner(owner_hint)
        if front_rect is None:
            return None, cached_wt_pane, last_wt_ts
        front_title = ""

    if front_title.strip():
        if parse_session_from_title(front_title) != session:
            return None, cached_wt_pane, last_wt_ts
        return front_rect, cached_wt_pane, last_wt_ts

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
            return None, cached_wt_pane, last_wt_ts

    return front_rect, cached_wt_pane, last_wt_ts


def run_pet_daemon(
    session: str,
    cfg: dict[str, Any],
    *,
    max_iterations: int | None = None,
    session_check_interval: float = 5.0,
    spawn_overlay_fn: Callable[[Path], Any] | None = None,
    binary_path: Path | None = None,
    spawn_eye_fn: Callable[[Path, dict[str, Any]], Any] | None = None,
    eye_binary_path: Path | None = None,
) -> int:
    """Run the cyber-pet overlay coordinate feeder daemon loop."""
    lock_file = _acquire_pet_lock(session)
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
        pass

    pet_cfg = cfg.get("pet", {}) if isinstance(cfg, dict) else {}
    owner_hint = str(
        pet_cfg.get("window_owner", "WezTerm") if isinstance(pet_cfg, dict) else "WezTerm"
    )
    spawner = spawn_overlay_fn or _spawn_overlay
    overlay_proc: Any = None
    last_spawn_ts = -10.0

    cached_panes: list[dict[str, Any]] = []
    cached_tabs: list[dict[str, Any]] = []
    cached_states: dict[str, dict[str, Any]] = {}
    cached_wt_pane: dict[str, Any] | None = None

    last_flags_ts = -1.0
    last_panes_ts = -1.0
    last_wt_ts = -1.0
    last_session_ts = time.monotonic()
    last_send_ts = -1.0
    consecutive_session_misses = 0

    prev_alert_panes: set[str] = set()
    prev_working_panes: set[str] = set()
    celebrate_until = 0.0
    celebrate_pane_id: str | None = None
    last_x: float | None = None
    last_payload: dict[str, Any] | None = None
    stdout_buf = [""]
    brain = PetBrain(session=session)

    eye_spawner = spawn_eye_fn or _spawn_eye_tracker
    eye_cfg: dict[str, Any] = load_pet_eye_config(session)
    eye_proc: Any = None
    eye_buf = [""]
    eye_recorder: EyeTrackRecorder | None = None
    eye_bin_cache: list[str] | Path | None = eye_binary_path
    last_eye_spawn_ts = -10.0
    latest_eye: dict[str, Any] | None = None
    recent_raw_eye: list[dict[str, Any]] = []
    calibrating_started_at = -1.0
    calibrating_until = -1.0
    calibrating_duration = 2.0
    calibrating_settle = 0.35
    calibrating_samples: list[dict[str, Any]] = []
    cal_stream_path: Path | None = None
    cal_stream_until = -1.0
    gaze_stabilizer = GazeStabilizer(
        deadband_radius=0.052,
        ivt_vel_thresh=0.65,
        process_noise=0.22,
        meas_noise=0.025,
        saccade_jump=0.18,
    )
    # Reticle gets its own light 1-Euro filter on the calibrated point: the stabilizer's
    # deadband (good for steady pane focus) makes a cursor move in visible steps.
    reticle_filter = GazeCursorFilter()
    click_calibrator = OnlineClickCalibrator()
    click_calibrator.seed_anchors(eye_cfg.get("cal_anchors"))
    latest_raw_features: list[float] | None = None
    latest_raw_features_at = -10.0
    latest_raw_blink = False
    latest_raw_ears: tuple[float, float] = (0.3, 0.3)
    last_click_count: int | None = None
    gaze_focus_tracker = GazePaneFocusTracker(dwell_seconds=0.28, cooldown_seconds=0.22)
    styled_focus_pane: str | None = None
    last_focus_center: tuple[float, float] | None = None
    eye_theme_active = False
    last_theme_retry_ts = -10.0
    eye_topbar_pane_id: str | None = None
    last_eye_topbar_ts = -10.0
    # GPU warm-up gate: eye control stays off until the tracker's CoreML session is live.
    eye_boot: dict[str, Any] = {"pending": False}
    eye_boot_written: tuple[Any, ...] | None = None
    eye_boot_pane_id: str | None = None
    eye_hidden_since: float | None = None
    # Voice follows gaze: real daemon only (tests inject a fake tracker).
    voice_follower: VoiceFollower | None = (
        VoiceFollower(
            session,
            write_bytes_fn=write_bytes,
            dump_screen_fn=lambda sess, pane: dump_screen(sess, pane),
        )
        if spawn_eye_fn is None
        else None
    )
    voice_focus_pane: str | None = None
    voice_dbg_last: tuple[Any, ...] | None = None
    last_eye_boot_pane_ts = -10.0
    eye_boot_prev_focus: list[str | None] = [None]
    eye_spawned_fps: float | None = None
    eye_error_whispered = False

    def _set_focus_border(pane_norm: str | None) -> None:
        nonlocal styled_focus_pane
        if pane_norm == styled_focus_pane:
            return
        if styled_focus_pane is not None:
            set_pane_border_style(session, f"terminal_{styled_focus_pane}", "single")
        if pane_norm is not None:
            set_pane_border_style(session, f"terminal_{pane_norm}", "double")
        styled_focus_pane = pane_norm

    def _set_eye_theme(active: bool) -> None:
        nonlocal eye_theme_active, last_theme_retry_ts
        if active == eye_theme_active:
            return
        if active:
            if spawn_eye_fn is None and (now - last_theme_retry_ts) < 5.0:
                return
            last_theme_retry_ts = now
            if set_session_theme_mode(session, "light"):
                eye_theme_active = True
        else:
            set_session_theme_mode(session, "dark")
            eye_theme_active = False

    def _sync_eye_boot_pane(show: bool) -> None:
        nonlocal eye_boot_pane_id, last_eye_boot_pane_ts
        if not show:
            if eye_boot_pane_id is not None:
                close_pane(session, eye_boot_pane_id)
                eye_boot_pane_id = None
                if eye_boot_prev_focus[0]:
                    focus_pane_id(session, f"terminal_{eye_boot_prev_focus[0]}")
                    eye_boot_prev_focus[0] = None
            return
        if spawn_eye_fn is not None or eye_boot_pane_id is not None:
            return
        if (now - last_eye_boot_pane_ts) < 3.0:
            return
        last_eye_boot_pane_ts = now
        for p in cached_panes:
            if p.get("is_focused") and not p.get("is_plugin") and not p.get("is_floating"):
                eye_boot_prev_focus[0] = normalize_pane_id(p.get("id"))
                break
        mog_bin = shutil.which("mog")
        if not mog_bin and sys.argv and os.path.isfile(sys.argv[0]) and os.access(sys.argv[0], os.X_OK):
            mog_bin = os.path.abspath(sys.argv[0])
        boot_cmd = [mog_bin] if mog_bin else [sys.executable, "-m", "panemog"]
        boot_cmd.extend(["pet", "eye", "boot", "-s", session])
        ok, pane_res = new_pane(
            session,
            boot_cmd,
            name="eye-warmup",
            floating=True,
            close_on_exit=True,
            x="30%",
            y="35%",
            width="40%",
            height=12,
            pinned=True,
        )
        if ok:
            norm = normalize_pane_id(pane_res)
            eye_boot_pane_id = f"terminal_{norm}" if norm else (pane_res.strip() or None)

    def _sync_eye_topbar(show: bool) -> None:
        nonlocal eye_topbar_pane_id, last_eye_topbar_ts, last_panes_ts
        if not show:
            if eye_topbar_pane_id is not None:
                close_pane(session, eye_topbar_pane_id)
                eye_topbar_pane_id = None
            return
        if spawn_eye_fn is not None or eye_topbar_pane_id is not None:
            return
        if (now - last_eye_topbar_ts) < 3.0:
            return
        last_eye_topbar_ts = now
        prev_focused: str | None = None
        for p in cached_panes:
            if p.get("is_focused") and not p.get("is_plugin") and not p.get("is_floating"):
                prev_focused = normalize_pane_id(p.get("id"))
                break
        if prev_focused is None:
            for p in cached_panes:
                if not p.get("is_plugin") and not p.get("is_floating"):
                    prev_focused = normalize_pane_id(p.get("id"))
                    break
        mog_bin = shutil.which("mog")
        if not mog_bin and sys.argv and os.path.isfile(sys.argv[0]) and os.access(sys.argv[0], os.X_OK):
            mog_bin = os.path.abspath(sys.argv[0])
        bar_cmd = [mog_bin] if mog_bin else [sys.executable, "-m", "panemog"]
        bar_cmd.extend(["pet", "eye", "topbar", "-s", session])
        ok, pane_res = new_pane(
            session,
            bar_cmd,
            name="eye-topbar",
            floating=True,
            close_on_exit=True,
            x=0,
            y=0,
            width="100%",
            height=1,
            borderless=True,
            pinned=True,
        )
        if ok:
            norm_bar = normalize_pane_id(pane_res)
            eye_topbar_pane_id = f"terminal_{norm_bar}" if norm_bar else (pane_res.strip() or None)
            last_panes_ts = -1.0
        if prev_focused:
            focus_pane_id(session, f"terminal_{prev_focused}")
    eye_follow_x: float | None = None
    eye_follow_y: float | None = None

    iterations = 0
    try:
        resolved_bin = binary_path if binary_path is not None else ensure_pet_binary()
        if resolved_bin is None and spawn_overlay_fn is None:
            return 1
        while not stop_requested:
            if max_iterations is not None and iterations >= max_iterations:
                break

            now = time.monotonic()
            if last_flags_ts < 0 or (now - last_flags_ts) >= 0.5:
                if not load_pet_enabled(session, cfg):
                    break
                eye_cfg = load_pet_eye_config(session)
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
                    log(f"[{session}] pet daemon stopping: session gone")
                    break

            if overlay_proc is None or overlay_proc.poll() is not None:
                if overlay_proc is not None:
                    _close_overlay(overlay_proc)
                    overlay_proc = None
                if (now - last_spawn_ts) >= 2.0:
                    try:
                        overlay_proc = spawner(resolved_bin)
                        last_spawn_ts = now
                        last_payload = None
                        stdout_buf = [""]
                    except Exception as exc:
                        log(f"[{session}] pet overlay spawn failed: {exc!r}")
                        last_spawn_ts = now
                        overlay_proc = None

            if overlay_proc is not None:
                for ev in _poll_overlay_events(overlay_proc, stdout_buf):
                    ev_type = str(ev.get("event") or "").strip().lower()
                    if ev_type == "petted":
                        brain.record_petted()
                        if str(brain.memory.get("chatter") or "normal") != "off":
                            line = brain.next_quip("petted")
                            brain.queue_whisper(line, brain.quip_ttl_for(line))
                        _play_pet_sfx("hover", volume=0.30)
                    elif ev_type == "snack_eaten":
                        brain.record_snack(str(ev.get("snack") or "ramen"))
                        _play_pet_sfx("ack", volume=0.30)
                    elif ev_type == "toy_done":
                        brain.record_toy(str(ev.get("toy") or "ball"))
                    elif ev_type == "game_over":
                        gname = str(ev.get("game") or "breakout").strip().lower()
                        sc = int(ev.get("score") or 0)
                        wv = int(ev.get("wave") or 1)
                        br = int(ev.get("bricks") or 0)
                        ic = int(ev.get("intercepts") or 0)
                        gres = brain.record_game_result(
                            game=gname,
                            score=sc,
                            wave=wv,
                            bricks=br,
                            intercepts=ic,
                        )
                        save_pet_game_mode(session, "off")
                        if gres.get("is_new_high"):
                            tag = "MISSILE" if gname.startswith("missile") else "BREAKOUT"
                            brain.queue_whisper(f"NEW {tag} HI: {sc}!", 4.8)
                        _play_pet_sfx("overdrive", volume=0.35)

            front_rect, cached_wt_pane, last_wt_ts = _window_for_session(
                session, owner_hint, cached_wt_pane, last_wt_ts, now
            )

            if front_rect is not None:
                prev_states_snapshot = dict(cached_states)
                if last_panes_ts < 0 or (now - last_panes_ts) >= 0.35:
                    cached_panes = list_panes(session)
                    cached_tabs = list_tabs(session)
                    cached_states = _build_state_map(list_pane_states(session))
                    last_panes_ts = now

                cur_alerts = {
                    pid
                    for pid, st in cached_states.items()
                    if st.get("status") == "waiting" or st.get("flash_mode") == "done"
                }
                cur_working = {
                    pid
                    for pid, st in cached_states.items()
                    if st.get("status") == "working"
                }
                cleared = prev_alert_panes - cur_alerts
                if cleared:
                    celebrate_until = now + 2.5
                    celebrate_pane_id = sorted(cleared)[0]
                    brain.record_alert_resolved()
                    if len(prev_alert_panes) >= 2 and not cur_alerts:
                        brain.queue_whisper("ALL CLEAR ★", 4.0)
                finished_work = prev_working_panes - cur_working
                if finished_work:
                    brain.record_turn_witnessed()
                    wall_now = time.time()
                    for fpid in finished_work:
                        since = prev_states_snapshot.get(fpid, {}).get("status_since")
                        if isinstance(since, (int, float)) and (wall_now - float(since)) >= 480.0:
                            brain.queue_whisper("SHIPPED ★", 4.0)
                            break
                prev_alert_panes = cur_alerts
                prev_working_panes = cur_working

                target = select_pet_target(
                    cached_panes,
                    cached_states,
                    front_rect,
                    now,
                    tabs=cached_tabs,
                    celebrate_until=celebrate_until,
                    celebrate_pane_id=celebrate_pane_id,
                    last_x=last_x,
                )
                target = brain.step(
                    target,
                    panes=cached_panes,
                    states=cached_states,
                    win_rect=front_rect,
                    now_mono=now,
                )
                if not target.get("hide"):
                    last_x = float(target["x"])
            else:
                target = select_pet_target([], {}, None, now)

            payload: dict[str, Any] = {
                "x": target["x"],
                "y": target["y"],
                "mood": target["mood"],
                "label": target["label"],
                "flip": bool(target["flip"]),
                "hide": bool(target["hide"]),
            }
            if front_rect is not None and not target.get("hide"):
                payload["win_x"] = round(float(front_rect[0]), 1)
                payload["win_y"] = round(float(front_rect[1]), 1)
                payload["win_w"] = round(float(front_rect[2]), 1)
                payload["win_h"] = round(float(front_rect[3]), 1)
                payload["cities"] = build_pane_cities(cached_panes, cached_states)

            for opt_key in (
                "anim",
                "chapter",
                "energy",
                "tier",
                "accent",
                "skin",
                "whisper",
                "whisper_ttl",
                "overdrive",
                "working_count",
                "scout_x",
                "scout_y",
                "scout_mode",
                "scout_label",
                "props",
                "travel",
            ):
                if opt_key in target:
                    payload[opt_key] = target[opt_key]

            queued_trick = _consume_pet_trick(session)
            if queued_trick is not None:
                payload["trick"] = queued_trick
                brain.record_trick()

            queued_actions = _consume_pet_actions(session)
            for act in queued_actions:
                kind = str(act.get("action") or "").strip().lower()
                if kind == "feed":
                    sn = str(act.get("snack") or "ramen")
                    payload["snack"] = sn
                    reaction, _boost = SNACK_REACTIONS.get(sn, ("NOM ♥", 0.14))
                    if str(brain.memory.get("chatter") or "normal") != "off" and brain.rng.random() < 0.5:
                        q_sn = brain.next_quip("snack")
                        payload["whisper"] = q_sn
                        payload["whisper_ttl"] = brain.quip_ttl_for(q_sn)
                    else:
                        payload["whisper"] = reaction
                        payload["whisper_ttl"] = 3.5
                    _play_pet_sfx("popup_open", volume=0.30)
                    if overlay_proc is None:
                        brain.record_snack(sn)
                elif kind == "play":
                    payload["toy"] = str(act.get("toy") or "ball")
                    _play_pet_sfx("working", volume=0.28)
                elif kind == "say":
                    text = str(act.get("text") or "").strip()
                    if text:
                        payload["whisper"] = text[:88]
                        payload["whisper_ttl"] = float(act.get("ttl") or 6.0)
                elif kind == "quip":
                    cat = str(act.get("category") or "window").strip().lower()
                    pre = str(act.get("text") or "").strip()
                    if pre:
                        line = pre[:88]
                        brain.memory["quips_spoken"] = int(brain.memory.get("quips_spoken", 0)) + 1
                        brain._memory_dirty = True
                    elif cat in ("window", "any"):
                        line = compose_window_quip(
                            cached_states,
                            panes=cached_panes,
                            mood=str(target.get("mood") or "idle"),
                            overdrive=bool(target.get("overdrive")),
                            rng=brain.rng,
                            recent=brain.recent_quips,
                        )
                        brain.recent_quips.append(line)
                        if len(brain.recent_quips) > 48:
                            del brain.recent_quips[:-48]
                        brain.memory["quips_spoken"] = int(brain.memory.get("quips_spoken", 0)) + 1
                        brain._memory_dirty = True
                    else:
                        try:
                            line = brain.next_quip(cat)
                        except ValueError:
                            line = brain.next_quip("any")
                    payload["whisper"] = line
                    payload["whisper_ttl"] = brain.quip_ttl_for(line)
                elif kind == "game":
                    gmode = str(act.get("mode") or "missile").strip().lower()
                    payload["game"] = gmode
                    hi_key = "missile_high_score" if gmode.startswith("missile") else "breakout_high_score"
                    payload["game_high_score"] = int(brain.memory.get(hi_key, 0) or 0)
                    save_pet_game_mode(session, gmode)
                    _play_pet_sfx("boot" if gmode != "off" else "popup_close", volume=0.32)
                elif kind == "talk":
                    try:
                        mode = brain.set_chatter(str(act.get("mode") or "normal"), now_mono=now)
                        label = "SILENT MODE" if mode == "off" else f"TALK: {mode.upper()}"
                        payload["whisper"] = label
                        payload["whisper_ttl"] = 3.2
                    except ValueError:
                        pass
                elif kind == "pat":
                    brain.record_petted()
                    if str(brain.memory.get("chatter") or "normal") != "off":
                        q_pat = brain.next_quip("petted")
                        payload["whisper"] = q_pat
                        payload["whisper_ttl"] = brain.quip_ttl_for(q_pat)
                    else:
                        payload["whisper"] = "PURR ♥"
                        payload["whisper_ttl"] = 3.0
                    payload.setdefault("trick", "groom_paw")
                    _play_pet_sfx("hover", volume=0.30)
                elif kind == "skin":
                    try:
                        brain.set_skin(str(act.get("skin") or "synth"))
                        payload["skin"] = str(act.get("skin") or "synth")
                        if payload["skin"] == "auto":
                            from panemog.pet_brain import circadian_period, resolve_effective_skin
                            from datetime import datetime
                            payload["skin"] = resolve_effective_skin("auto", circadian_period(datetime.now().hour))
                        payload["whisper"] = f"SKIN:{payload['skin'].upper()}"
                        payload["whisper_ttl"] = 2.8
                    except ValueError:
                        pass
                elif kind == "mood":
                    try:
                        ch = str(act.get("chapter") or "cozy")
                        brain.set_chapter(ch, now_mono=now)
                        payload["chapter"] = brain.chapter
                        payload["whisper"] = brain.chapter.upper()
                        payload["whisper_ttl"] = 3.0
                    except ValueError:
                        pass
                elif kind == "name":
                    new_name = brain.set_name(str(act.get("name") or "MOG"))
                    payload["whisper"] = f"HI! {new_name}"
                    payload["whisper_ttl"] = 3.5
                elif kind == "eye":
                    eye_cfg = load_pet_eye_config(session)
                    eye_error_whispered = False
                    sub = str(act.get("sub") or "status").strip().lower()
                    if sub == "calibrate":
                        dur = max(0.35, min(10.0, float(act.get("duration") or 2.0)))
                        calibrating_duration = dur
                        calibrating_settle = min(0.35, dur * 0.2)
                        calibrating_started_at = now
                        calibrating_until = now + dur
                        calibrating_samples = []
                        payload["whisper"] = "CALIBRATING..."
                        payload["whisper_ttl"] = dur + 1.0
                    elif sub == "cal_stream_start":
                        raw_sp = str(act.get("path") or "").strip()
                        if raw_sp:
                            cal_stream_path = Path(raw_sp)
                            cal_stream_until = now + 60.0
                    elif sub == "cal_stream_stop":
                        cal_stream_path = None
                        cal_stream_until = -1.0
                        eye_cfg = load_pet_eye_config(session)
                        click_calibrator.seed_anchors(eye_cfg.get("cal_anchors"))
                        eye_follow_x = None
                        eye_follow_y = None
                        gaze_stabilizer.reset()
                        gaze_focus_tracker.reset()
                        payload["whisper"] = "EYE CALIBRATED ★"
                        payload["whisper_ttl"] = 3.0
                    elif sub == "reload":
                        click_calibrator.seed_anchors(eye_cfg.get("cal_anchors"))
                        gaze_stabilizer.reset()
                        gaze_focus_tracker.reset()
                        if spawn_eye_fn is None:
                            eye_bin_cache = None
                            if eye_proc is not None:
                                _close_eye_tracker(eye_proc)
                                eye_proc = None
                                eye_spawned_fps = None
                                eye_buf = [""]
                    elif sub == "reload_cfg":
                        payload["whisper"] = "VOICE ON" if eye_cfg.get("voice", True) else "VOICE OFF"
                        payload["whisper_ttl"] = 2.0
                    elif sub in ("on", "eyes", "follow", "focus", "reticle", "off"):
                        label_map = {
                            "on": "EYE TRACK ON",
                            "eyes": "EYE TRACK ON",
                            "follow": "EYE FOLLOW ON",
                            "focus": "EYE FOCUS ON",
                            "reticle": "EYE FOCUS ON",
                            "off": "EYE TRACK OFF",
                        }
                        payload["whisper"] = label_map.get(sub, "EYE MODE")
                        payload["whisper_ttl"] = 2.5

            if cal_stream_path is not None and now > cal_stream_until:
                cal_stream_path = None
                cal_stream_until = -1.0

            eye_mode = str(eye_cfg.get("mode") or "off")
            # Keep the tracker alive through brief hides (app switch, pane churn): a restart
            # costs a fresh ~20 s GPU warm-up. Only stop after a sustained hide.
            if target.get("hide"):
                if eye_hidden_since is None:
                    eye_hidden_since = now
            else:
                eye_hidden_since = None
            hide_grace_over = eye_hidden_since is not None and (now - eye_hidden_since) >= EYE_HIDE_GRACE_S
            need_eye_proc = (
                (eye_mode != "off" and not hide_grace_over)
                or calibrating_until > now
                or (cal_stream_path is not None and cal_stream_until > now)
            )
            if not need_eye_proc:
                if eye_recorder is not None:
                    eye_recorder.finish()
                    eye_recorder = None
                if eye_proc is not None:
                    _close_eye_tracker(eye_proc)
                    eye_proc = None
                    eye_spawned_fps = None
                    eye_buf = [""]
                if eye_mode == "off":
                    latest_eye = None
                    latest_raw_features = None
                    last_click_count = None
                    eye_follow_x = None
                    eye_follow_y = None
                    last_focus_center = None
                    gaze_stabilizer.reset()
                    gaze_focus_tracker.reset()
                    _set_focus_border(None)
            else:
                target_fps = float(eye_cfg.get("fps") or 24.0)
                if eye_proc is not None and (
                    getattr(eye_proc, "poll", lambda: None)() is not None
                    or (eye_spawned_fps is not None and abs(eye_spawned_fps - target_fps) > 0.1)
                ):
                    _close_eye_tracker(eye_proc)
                    eye_proc = None
                    eye_spawned_fps = None
                if eye_proc is None and (now - last_eye_spawn_ts) >= 2.0:
                    last_eye_spawn_ts = now
                    if eye_bin_cache is None and spawn_eye_fn is None:
                        cmd_prefix, eff_eng = resolve_eye_tracker_cmd(eye_cfg)
                        if cmd_prefix:
                            eye_bin_cache = cmd_prefix
                            log(f"[{session}] resolved eye tracker engine={eff_eng}")
                        elif not eye_error_whispered:
                            payload["whisper"] = "EYE: run mog pet eye setup"
                            payload["whisper_ttl"] = 5.0
                            eye_error_whispered = True
                    if eye_bin_cache is not None or spawn_eye_fn is not None:
                        try:
                            target_spawn = eye_bin_cache if eye_bin_cache is not None else Path("panemog-eye-tracker")
                            eye_proc = eye_spawner(target_spawn, eye_cfg)
                            eye_spawned_fps = target_fps
                            eye_buf = [""]
                            if spawn_eye_fn is None:
                                eye_boot = {"pending": True, "remaining": None, "eta": None}
                        except Exception as exc:
                            log(f"eye tracker spawn failed: {exc!r}")
                            eye_proc = None

                if eye_mode != "off" and eye_cfg.get("record", True) and eye_recorder is None:
                    eye_recorder = EyeTrackRecorder(
                        session,
                        camera=str(eye_cfg.get("camera") or ""),
                        fps=float(eye_cfg.get("fps") or 15.0),
                    )
                    eye_recorder.start()
                elif (eye_mode == "off" or not eye_cfg.get("record", True)) and eye_recorder is not None:
                    eye_recorder.finish()
                    eye_recorder = None

            if eye_proc is not None:
                for sample in _poll_overlay_events(eye_proc, eye_buf):
                    if sample.get("error"):
                        err_code = str(sample.get("error"))
                        if not eye_error_whispered:
                            payload["whisper"] = f"EYE ERR: {err_code[:24]}"
                            payload["whisper_ttl"] = 4.5
                            eye_error_whispered = True
                        if err_code in ("camera_permission_denied", "no_camera_found"):
                            eye_cfg["mode"] = "off"
                            save_pet_eye_config(session, eye_cfg)
                        continue
                    if "gaze_x" not in sample:
                        continue
                    boot = sample.get("boot")
                    eye_boot = boot if isinstance(boot, dict) else {"pending": False}
                    raw_gx = float(sample.get("gaze_x") or 0.0)
                    raw_gy = float(sample.get("gaze_y") or 0.0)
                    raw_rec = dict(sample)
                    raw_rec["raw_gaze_x"] = raw_gx
                    raw_rec["raw_gaze_y"] = raw_gy
                    recent_raw_eye.append(raw_rec)
                    if len(recent_raw_eye) > 20:
                        del recent_raw_eye[:-20]
                    if (
                        calibrating_until > 0
                        and now <= calibrating_until
                        and (now - calibrating_started_at) >= calibrating_settle
                        and sample.get("detected")
                    ):
                        calibrating_samples.append(raw_rec)
                    if cal_stream_path is not None and now <= cal_stream_until and sample.get("detected"):
                        try:
                            cal_stream_path.parent.mkdir(parents=True, exist_ok=True)
                            with cal_stream_path.open("a", encoding="utf-8") as csf:
                                row_out: dict[str, Any] = {
                                    "ts": sample.get("ts") or time.time(),
                                    "detected": True,
                                    "raw_gaze_x": raw_gx,
                                    "raw_gaze_y": raw_gy,
                                    "blink": bool(sample.get("blink", False)),
                                    "left_ear": sample.get("left_ear", 0.3),
                                    "right_ear": sample.get("right_ear", 0.3),
                                }
                                if isinstance(sample.get("features"), list):
                                    row_out["features"] = sample["features"]
                                csf.write(json.dumps(row_out) + "\n")
                        except OSError:
                            pass

                    gx, gy, nx, ny = apply_calibration(
                        raw_gx,
                        raw_gy,
                        eye_cfg,
                        features=sample.get("features") if isinstance(sample.get("features"), (list, tuple)) else None,
                    )
                    reticle_nx, reticle_ny = nx, ny
                    if sample.get("detected"):
                        if isinstance(sample.get("features"), (list, tuple)) and len(sample["features"]) >= 6:
                            latest_raw_features = [float(v) for v in sample["features"]]
                            latest_raw_features_at = now
                            latest_raw_blink = bool(sample.get("blink", False))
                            latest_raw_ears = (
                                float(sample.get("left_ear", 0.3) or 0.3),
                                float(sample.get("right_ear", 0.3) or 0.3),
                            )
                        sample_t = float(sample.get("ts") or time.time())
                        reticle_nx, reticle_ny = reticle_filter.step(float(nx), float(ny), sample_t)
                        nx, ny = gaze_stabilizer.step(nx, ny, sample_t)
                        gx = max(-1.0, min(1.0, nx * 2.0 - 1.0))
                        gy = max(-1.0, min(1.0, 1.0 - ny * 2.0))
                    calibrated = dict(sample)
                    calibrated["gaze_x"] = gx
                    calibrated["gaze_y"] = gy
                    calibrated["nx"] = nx
                    calibrated["ny"] = ny
                    calibrated["reticle_nx"] = reticle_nx
                    calibrated["reticle_ny"] = reticle_ny
                    if sample.get("detected"):
                        latest_eye = calibrated
                    if eye_recorder is not None and eye_mode != "off":
                        eye_recorder.record(calibrated)

            # Implicit click self-calibration while looking at the active WezTerm grid
            if (
                eye_mode != "off"
                and front_rect is not None
                and not payload.get("hide")
                and cal_stream_path is None
                and calibrating_until <= now
            ):
                cur_clicks = get_left_click_count()
                if cur_clicks is not None:
                    if (
                        last_click_count is not None
                        and cur_clicks != last_click_count
                        and latest_raw_features is not None
                        and not latest_raw_blink
                        and (now - latest_raw_features_at) <= 0.25
                    ):
                        mpos = get_mouse_location()
                        if mpos is not None:
                            wx_c, wy_c, ww_c, wh_c = (
                                float(front_rect[0]),
                                float(front_rect[1]),
                                float(front_rect[2]),
                                float(front_rect[3]),
                            )
                            if (
                                ww_c > 10.0
                                and wh_c > 10.0
                                and wx_c <= mpos[0] <= wx_c + ww_c
                                and wy_c <= mpos[1] <= wy_c + wh_c
                            ):
                                click_nx = (mpos[0] - wx_c) / ww_c
                                click_ny = (mpos[1] - wy_c) / wh_c
                                new_model = click_calibrator.record_click(
                                    latest_raw_features,
                                    click_nx,
                                    click_ny,
                                    flip_x=bool(eye_cfg.get("flip_x")),
                                    flip_y=bool(eye_cfg.get("flip_y")),
                                )
                                if new_model is not None:
                                    eye_cfg["cal_model"] = new_model
                                    save_pet_eye_config(session, eye_cfg)
                    last_click_count = cur_clicks

            if calibrating_until > 0 and now >= calibrating_until:
                cal_source = calibrating_samples or [s for s in recent_raw_eye if s.get("detected")]
                cal_x, cal_y = compute_calibration_offset(
                    cal_source,
                    flip_x=bool(eye_cfg.get("flip_x")),
                    flip_y=bool(eye_cfg.get("flip_y")),
                )
                eye_cfg["cal_x"] = cal_x
                eye_cfg["cal_y"] = cal_y
                eye_cfg["cal_affine"] = None
                eye_cfg["cal_model"] = None
                eye_cfg["cal_anchors"] = []
                save_pet_eye_config(session, eye_cfg)
                click_calibrator.seed_anchors([])
                gaze_stabilizer.reset()
                payload["whisper"] = "EYE CALIBRATED ★"
                payload["whisper_ttl"] = 3.0
                calibrating_started_at = -1.0
                calibrating_until = -1.0
                calibrating_samples = []

            if eye_mode != "off":
                payload["eye_mode"] = eye_mode
                payload["eye_rec"] = bool(eye_recorder is not None)
                # Track from the first frame on CPU (identical accuracy); the GPU only makes
                # frames faster once it has loaded, shown as a progress bar in the top bar.
                eye_warming = False
                payload["eye_reticle"] = eye_mode == "focus" and not eye_warming
                if eye_mode != "focus" or eye_warming:
                    gaze_focus_tracker.reset()
                    last_focus_center = None
                    _set_focus_border(None)
                if latest_eye is not None:
                    payload["eye_gaze_x"] = round(float(latest_eye.get("gaze_x", 0.0)), 4)
                    payload["eye_gaze_y"] = round(float(latest_eye.get("gaze_y", 0.0)), 4)
                    payload["eye_blink"] = bool(latest_eye.get("blink", False))
                    if latest_eye.get("wink"):
                        payload["eye_wink"] = str(latest_eye["wink"])
                    if (
                        eye_mode == "focus"
                        and not eye_warming
                        and front_rect is not None
                        and not payload.get("hide")
                    ):
                        wx, wy, ww, wh = (
                            float(front_rect[0]),
                            float(front_rect[1]),
                            float(front_rect[2]),
                            float(front_rect[3]),
                        )
                        # Hit-test with the fixation/saccade-aware point: steady on a pane,
                        # switches within ~2 samples of a real jump (lower latency than the
                        # deadband stabilizer).
                        raw_fx = wx + float(latest_eye.get("reticle_nx", latest_eye.get("nx", 0.5))) * ww
                        raw_fy = wy + float(latest_eye.get("reticle_ny", latest_eye.get("ny", 0.5))) * wh
                        target_fx, target_fy = _clamp_to_window(raw_fx, raw_fy, (wx, wy, ww, wh))
                        hit_id, hit_rect = locate_gaze_pane(
                            target_fx,
                            target_fy,
                            cached_panes,
                            front_rect,
                            tabs=cached_tabs,
                        )
                        cur_focused = None
                        for p in cached_panes:
                            if p.get("is_focused") and not p.get("is_plugin"):
                                cur_focused = normalize_pane_id(p.get("id"))
                                break
                        dictation_hold = any(
                            is_mouse_button_down(btn) for btn in _DICTATION_HOLD_BUTTONS
                        )
                        if dictation_hold:
                            gaze_focus_tracker.reset()
                            focus_id, dwell = None, 0.0
                            if last_focus_center is not None:
                                target_fx, target_fy = last_focus_center
                            elif hit_rect is not None:
                                target_fx = round(hit_rect[0] + hit_rect[2] * 0.5, 1)
                                target_fy = round(hit_rect[1] + hit_rect[3] * 0.5, 1)
                                last_focus_center = (target_fx, target_fy)
                        else:
                            focus_id, dwell = gaze_focus_tracker.step(
                                now,
                                hit_id,
                                current_focused_id=cur_focused,
                            )
                            # Reticle snaps to the center of the pane being looked at.
                            if hit_rect is not None:
                                target_fx = round(hit_rect[0] + hit_rect[2] * 0.5, 1)
                                target_fy = round(hit_rect[1] + hit_rect[3] * 0.5, 1)
                                last_focus_center = (target_fx, target_fy)
                            elif last_focus_center is not None:
                                target_fx, target_fy = last_focus_center
                        payload["x"] = target_fx
                        payload["y"] = target_fy
                        payload["eye_dwell"] = round(dwell, 3)
                        voice_focus_pane = cur_focused
                        if focus_id:
                            if focus_pane_id(session, f"terminal_{focus_id}"):
                                _acknowledge_pane_click(session, focus_id, cfg)
                                _set_focus_border(focus_id)
                                last_panes_ts = -1.0
                                voice_focus_pane = focus_id
                        elif cur_focused is not None:
                            _set_focus_border(cur_focused)
                    elif (
                        eye_mode == "follow"
                        and front_rect is not None
                        and not payload.get("hide")
                    ):
                        wx, wy, ww, wh = (
                            float(front_rect[0]),
                            float(front_rect[1]),
                            float(front_rect[2]),
                            float(front_rect[3]),
                        )
                        raw_fx = wx + float(latest_eye.get("nx", 0.5)) * ww
                        raw_fy = wy + float(latest_eye.get("ny", 0.5)) * wh
                        target_fx, target_fy = _clamp_to_window(raw_fx, raw_fy, (wx, wy, ww, wh))
                        if eye_follow_x is None or eye_follow_y is None:
                            eye_follow_x, eye_follow_y = float(payload["x"]), float(payload["y"])
                        prev_fx = eye_follow_x
                        eye_follow_x = round(eye_follow_x + (target_fx - eye_follow_x) * 0.65, 1)
                        eye_follow_y = round(eye_follow_y + (target_fy - eye_follow_y) * 0.65, 1)
                        payload["x"] = eye_follow_x
                        payload["y"] = eye_follow_y
                        payload["flip"] = bool(eye_follow_x < prev_fx)
                        last_x = eye_follow_x
            else:
                payload["eye_mode"] = "off"
                payload["eye_rec"] = False
                payload["eye_reticle"] = False
                gaze_focus_tracker.reset()
                last_focus_center = None
                _set_focus_border(None)

            if (cal_stream_path is not None and now <= cal_stream_until) or calibrating_until > now:
                payload["hide"] = True

            if voice_follower is not None:
                v_dbg = (
                    eye_mode,
                    bool(eye_cfg.get("voice", True)),
                    bool(eye_boot.get("pending")),
                    front_rect is not None,
                    bool(payload.get("hide")),
                )
                if v_dbg != voice_dbg_last:
                    voice_dbg_last = v_dbg
                    log(f"[{session}] voice gate mode={v_dbg[0]} voice={v_dbg[1]} warming={v_dbg[2]} front={v_dbg[3]} hide={v_dbg[4]}")
                voice_on = (
                    eye_mode == "focus"
                    and bool(eye_cfg.get("voice", True))
                    and front_rect is not None
                    and not payload.get("hide")
                )
                v_agent: dict[str, str] = {}
                v_status: dict[str, str] = {}
                for vp in cached_panes:
                    if vp.get("is_plugin") or vp.get("is_floating"):
                        continue
                    vid = normalize_pane_id(vp.get("id"))
                    if not vid:
                        continue
                    t_agent, t_status = agent_status_from_title(str(vp.get("title") or ""))
                    m_agent = re.search(r"--agent\s+(\S+)", str(vp.get("terminal_command") or ""))
                    st = cached_states.get(vid) or {}
                    # Title badge first: it tracks hot-swaps, while the launch command and
                    # saved state can be stale (a swapped pane keeps its original --agent).
                    v_agent[vid] = t_agent or str(st.get("agent") or "") or (m_agent.group(1) if m_agent else "")
                    v_status[vid] = str(st.get("status") or t_status)
                try:
                    voice_follower.tick(
                        enabled=voice_on,
                        focused_pane=voice_focus_pane if voice_on else None,
                        pane_agent=v_agent,
                        pane_status=v_status,
                        eyes_closed=bool(
                            latest_raw_blink
                            and (now - latest_raw_features_at) <= 0.25
                            and max(latest_raw_ears) <= VOICE_CLOSED_EAR
                        ),
                    )
                except Exception as exc:
                    log(f"voice follower error: {exc!r}")
                if voice_follower.hint:
                    payload["whisper"] = voice_follower.hint
                    payload["whisper_ttl"] = 4.0
                    voice_follower.hint = None

            boot_key = (
                eye_mode != "off" and bool(eye_boot.get("pending")),
                None if eye_boot.get("remaining") is None else int(math.ceil(float(eye_boot["remaining"]))),
            )
            if boot_key != eye_boot_written:
                eye_boot_written = boot_key
                write_eye_boot_status(
                    session,
                    {
                        "pending": boot_key[0],
                        "remaining": boot_key[1],
                        "eta": eye_boot.get("eta"),
                        "ts": round(time.time(), 2),
                    },
                )

            calibrating_now = (cal_stream_path is not None and now <= cal_stream_until) or calibrating_until > now
            _set_eye_theme(
                eye_mode == "focus"
                and front_rect is not None
                and not payload.get("hide")
                and not calibrating_now
            )
            _sync_eye_topbar(
                eye_mode != "off"
                and front_rect is not None
                and not payload.get("hide")
                and not calibrating_now
            )
            # No front_rect condition: a window-focus flicker must not close and reopen it.
            _sync_eye_boot_pane(False)  # warm-up now shows in the top bar instead

            has_oneshot = bool(
                queued_trick is not None
                or queued_actions
                or "whisper" in payload
                or "snack" in payload
                or "toy" in payload
                or "game" in payload
            )
            state_only = {
                k: v
                for k, v in payload.items()
                if k not in ("trick", "snack", "toy", "game", "game_high_score", "whisper", "whisper_ttl", "travel")
            }

            if overlay_proc is not None and (
                has_oneshot
                or state_only != last_payload
                or (now - last_send_ts) >= 0.4
            ):
                if _send_overlay_cmd(overlay_proc, payload):
                    last_payload = state_only
                    last_send_ts = now
                else:
                    _close_overlay(overlay_proc)
                    overlay_proc = None

            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if stop_requested:
                break

            if cal_stream_path is not None or calibrating_until > now:
                time.sleep(0.06)
            elif eye_mode in ("follow", "focus") and front_rect is not None:
                time.sleep(0.03)
            else:
                time.sleep(0.1 if front_rect is not None else 0.3)
    finally:
        _set_focus_border(None)
        _set_eye_theme(False)
        _sync_eye_topbar(False)
        _sync_eye_boot_pane(False)
        if voice_follower is not None:
            try:
                voice_follower.stop()
            except Exception:
                pass
        if eye_recorder is not None:
            try:
                eye_recorder.finish()
            except Exception:
                pass
        _close_eye_tracker(eye_proc)
        _close_overlay(overlay_proc)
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


def _emit_pet_status(
    payload: dict[str, Any],
    use_json: bool,
    message: str | None = None,
) -> None:
    if use_json:
        print(json.dumps(payload, indent=2))
        return
    if message:
        print(message)
        return
    state = "running" if payload.get("running") else "stopped"
    pid_part = f" (pid {payload['pid']})" if payload.get("pid") else ""
    enabled_str = "on" if payload.get("enabled") else "off"
    bin_state = "cached" if payload.get("binary_exists") else "uncompiled"
    print(f"Pet daemon ({payload.get('session')}): {state}{pid_part}")
    print(f"  enabled: {enabled_str}  name={payload.get('name', 'MOG')}  skin={payload.get('skin', 'synth')}")
    if payload.get("chapter"):
        stage = f" ({payload['idle_stage']})" if payload.get("idle_stage") else ""
        print(
            f"  brain: chapter={payload.get('chapter')}{stage}  "
            f"anim={payload.get('anim')}  vibe={payload.get('daily_vibe')}  "
            f"tier={payload.get('tier')}  days={payload.get('days_seen')}"
        )
    else:
        print(
            f"  brain: vibe={payload.get('daily_vibe')}  tier={payload.get('tier')}  "
            f"days={payload.get('days_seen')}  anims={payload.get('animation_count')}"
        )
    print(
        f"  bonds: pets={payload.get('pets_given', 0)}  "
        f"snacks={payload.get('snacks_eaten', 0)}  "
        f"toys={payload.get('toys_played', 0)}  "
        f"collectibles={len(payload.get('collectibles', ()))}"
    )
    print(
        f"  talk: chatter={payload.get('chatter', 'normal')}  "
        f"quips={payload.get('quips_spoken', 0)}/{payload.get('quip_corpus_size', 0)}"
    )
    print(f"  overlay: {bin_state} ({payload.get('binary_path')})")
    eye = payload.get("eye")
    if isinstance(eye, dict):
        rec_flag = "rec" if eye.get("record", True) else "no-rec"
        print(f"  eye: [experimental] mode={eye.get('mode', 'off')} ({rec_flag}, fps={eye.get('fps', 24.0)})")
    if not payload.get("platform_supported"):
        print("  note: overlay requires macOS")


def _target_tokens(args: argparse.Namespace) -> list[str]:
    raw = getattr(args, "target", None)
    if raw is None:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else []
    return [str(x) for x in raw if str(x).strip()]


def _handle_pet_eye(
    args: argparse.Namespace,
    session: str,
    cfg: dict[str, Any],
    config_override: str | None,
    use_json: bool,
) -> int:
    """Handle ``mog pet eye <subcommand>`` CLI operations."""
    tokens = _target_tokens(args)
    sub = (tokens[0] if tokens else "status").strip().lower()
    eye_cfg = load_pet_eye_config(session)

    if sub in ("setup", "install"):
        force_setup = any(t.lower() in ("force", "--force") for t in tokens[1:])
        model_req = next((t.lower() for t in tokens[1:] if t.lower() in UNIGAZE_MODELS), None)
        model_req = model_req or str(getattr(args, "model", None) or eye_cfg.get("model") or "").lower() or None
        if not use_json and not _confirm_eye_download(model_req, assume_yes=bool(getattr(args, "yes", False)), force=force_setup):
            print("Eye gaze setup cancelled; nothing downloaded.")
            return 1
        res = _run_eye_setup(eye_cfg, session, model_req, force=force_setup, use_json=use_json)
        if use_json:
            print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    if sub in ("engine", "model"):
        req = (tokens[1].strip().lower() if len(tokens) >= 2 else "") or str(getattr(args, "model", None) or "").lower()
        st = sota_runtime_status(model=eye_cfg.get("model"))
        if not req:
            info = {
                "ok": True,
                "session": session,
                "engine": "unigaze",
                "model": eye_cfg["model"],
                "ready": st["ready"],
                "choices": list(UNIGAZE_MODELS),
            }
            if use_json:
                print(json.dumps(info, indent=2))
            else:
                print(
                    f"Eye engine ({session}): UniGaze model={eye_cfg['model']} installed={st['ready']} "
                    f"(choices: {', '.join(UNIGAZE_MODELS)})"
                )
            return 0
        if req in ("auto", "sota", "unigaze", "vision"):
            req = eye_cfg["model"]
        if req not in UNIGAZE_MODELS:
            msg = f"Unknown model {req!r}. Valid: {', '.join(UNIGAZE_MODELS)}"
            if use_json:
                print(json.dumps({"ok": False, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        if not sota_runtime_status(model=req)["ready"]:
            if use_json:
                print(json.dumps({"ok": False, "error": f"{req} not installed; run `mog pet eye setup {req}`"}, indent=2))
                return 2
            if not _confirm_eye_download(req, assume_yes=bool(getattr(args, "yes", False))):
                print("Cancelled; model unchanged.")
                return 1
            res = _run_eye_setup(eye_cfg, session, req, force=False, use_json=False)
            if not res.get("ok"):
                return 1
            eye_cfg = load_pet_eye_config(session)
        eye_cfg["model"] = req
        for key, val in (("cal_x", 0.0), ("cal_y", 0.0), ("cal_affine", None), ("cal_model", None), ("cal_anchors", [])):
            eye_cfg[key] = val
        save_pet_eye_config(session, eye_cfg)
        queue_pet_action(session, {"action": "eye", "sub": "reload"})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "model": req}, indent=2))
        else:
            print(f"CyberPet eye model ({session}) -> {req} (calibration reset; Cmd+R to calibrate)")
        return 0

    if sub == "cameras":
        cams = list_cameras()
        if use_json:
            print(json.dumps({"ok": True, "cameras": cams}, indent=2))
        elif not cams:
            print("No cameras found (or eye runtime not installed: run `mog pet eye setup`).")
        else:
            print(f"Cameras ({len(cams)}):")
            for cam in cams:
                mark = " [default]" if cam.get("default") else ""
                print(f"  - {cam.get('name')} ({cam.get('device_type')}){mark} id={cam.get('id')}")
        return 0

    if sub == "tracks":
        tracks = list_eye_tracks(session=None, limit=25)
        if use_json:
            print(json.dumps({"ok": True, "tracks": tracks}, indent=2))
        elif not tracks:
            print("No recorded eye tracks yet.")
        else:
            print(f"Recorded eye tracks ({len(tracks)}):")
            for tr in tracks:
                print(
                    f"  - {tr.get('name')} session={tr.get('session') or '-'} "
                    f"dur={tr.get('duration', 0):.1f}s samples={tr.get('sample_count', 0)} "
                    f"blinks={tr.get('blink_count', 0)} winks={tr.get('wink_count', 0)}"
                )
        return 0

    if sub == "export":
        target_track = tokens[1] if len(tokens) >= 2 else "latest"
        fmt = str(getattr(args, "format", None) or "all").strip().lower()
        if fmt not in EXPORT_FORMATS:
            msg = f"Unknown format {fmt!r}. Valid: {', '.join(EXPORT_FORMATS)}"
            if use_json:
                print(json.dumps({"ok": False, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        resolved = resolve_eye_track_path(target_track, session=session)
        if resolved is None:
            msg = f"No eye track found matching {target_track!r}"
            if use_json:
                print(json.dumps({"ok": False, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        out_dir_arg = getattr(args, "out", None)
        fps_arg = getattr(args, "fps", None)
        width = int(getattr(args, "width", 1920) or 1920)
        height = int(getattr(args, "height", 1080) or 1080)
        written = export_eye_track(
            resolved,
            fmt=fmt,
            out_dir=out_dir_arg,
            fps=fps_arg,
            width=width,
            height=height,
        )
        out_paths = [str(p) for p in written]
        if use_json:
            print(json.dumps({"ok": True, "track": str(resolved), "format": fmt, "files": out_paths}, indent=2))
        else:
            print(f"Exported {resolved.name} ({fmt}):")
            for p in out_paths:
                print(f"  {p}")
        return 0

    if sub == "topbar":
        return run_eye_topbar_tui(session)

    if sub == "voice":
        if getattr(args, "if_active", False) and str(eye_cfg.get("mode") or "off") == "off":
            return 0
        arg = tokens[1].strip().lower() if len(tokens) >= 2 else "status"
        cur = bool(eye_cfg.get("voice", True))
        if arg in ("on", "off", "toggle"):
            new = (not cur) if arg == "toggle" else (arg == "on")
            eye_cfg["voice"] = new
            save_pet_eye_config(session, eye_cfg)
            queue_pet_action(session, {"action": "eye", "sub": "reload_cfg"})
            _voice_cue("on" if new else "off")
            cur = new
        elif arg != "status":
            print("Usage: mog pet eye voice [on|off|toggle|status]", file=sys.stderr)
            return 2
        if use_json:
            print(json.dumps({"ok": True, "session": session, "voice": cur}, indent=2))
        else:
            print(
                f"Voice follows gaze ({session}): {'on' if cur else 'off'}  "
                "(Claude Code + Antigravity; close eyes ~0.6 s or say \"send it\" to submit)"
            )
        return 0

    if sub == "boot":

        def _bail(target: str) -> None:
            cfg_now = load_pet_eye_config(target)
            cfg_now["mode"] = "off"
            save_pet_eye_config(target, cfg_now)
            queue_pet_action(target, {"action": "eye", "sub": "off"})

        return run_eye_boot_tui(session, turn_off_fn=_bail)

    if sub == "calibrate":
        opt = tokens[1].strip().lower() if len(tokens) >= 2 else ""
        static_mode = bool(getattr(args, "static", False)) or opt in ("static", "center")
        if getattr(args, "if_active", False) and str(eye_cfg.get("mode") or "off") == "off":
            if use_json:
                print(json.dumps({"ok": True, "session": session, "skipped": True, "reason": "eye_mode_off"}, indent=2))
            return 0
        if opt == "reset":
            eye_cfg["cal_x"] = 0.0
            eye_cfg["cal_y"] = 0.0
            eye_cfg["cal_affine"] = None
            eye_cfg["cal_model"] = None
            eye_cfg["cal_anchors"] = []
            save_pet_eye_config(session, eye_cfg)
            queue_pet_action(session, {"action": "eye", "sub": "reload"})
            msg = f"Reset eye calibration for {session!r}"
            if use_json:
                print(json.dumps({"ok": True, "session": session, "eye": eye_cfg, "message": msg}, indent=2))
            else:
                print(msg)
            return 0

        def _queue_cal(target_session: str, dur_sec: float = 2.0) -> None:
            queue_pet_action(target_session, {"action": "eye", "sub": "calibrate", "duration": dur_sec})

        def _start_cal_stream(target_session: str, stream_file: Path) -> None:
            queue_pet_action(
                target_session,
                {"action": "eye", "sub": "cal_stream_start", "path": str(stream_file)},
            )

        def _stop_cal_stream(target_session: str) -> None:
            queue_pet_action(target_session, {"action": "eye", "sub": "cal_stream_stop"})

        def _daemon_up(target_session: str) -> bool:
            return bool(_probe_pet_lock(target_session)[0])

        targets_file = state_dir() / "pet" / f"{_safe_segment(session)}.eye.targets.json"

        def _snapshot_targets() -> list[dict[str, Any]]:
            if opt == "center":
                return [{"label": "CENTER", "nx": 0.5, "ny": 0.5}]
            try:
                panes = list_panes(session)
                tabs = list_tabs(session)
                tab_panes, _floating = _filter_active_tab_panes(panes, tabs)
                return build_layout_calibration_targets(tab_panes or panes)
            except Exception:
                return build_layout_calibration_targets([])

        if getattr(args, "tui", False):
            loaded_targets: list[dict[str, Any]] | None = None
            if targets_file.is_file():
                try:
                    raw_t = json.loads(targets_file.read_text(encoding="utf-8"))
                    if isinstance(raw_t, list) and raw_t:
                        loaded_targets = raw_t
                except Exception:
                    loaded_targets = None
                try:
                    targets_file.unlink()
                except OSError:
                    pass
            try:
                if static_mode:
                    if loaded_targets is None:
                        loaded_targets = _snapshot_targets()
                    run_eye_calibration_tui(
                        session,
                        queue_calibrate_fn=_queue_cal,
                        is_daemon_running_fn=_daemon_up,
                        targets=loaded_targets,
                        start_stream_fn=_start_cal_stream,
                        stop_stream_fn=_stop_cal_stream,
                    )
                else:
                    run_eye_pursuit_calibration_tui(
                        session,
                        is_daemon_running_fn=_daemon_up,
                        start_stream_fn=_start_cal_stream,
                        stop_stream_fn=_stop_cal_stream,
                    )
            finally:
                raw_pane = os.environ.get("ZELLIJ_PANE_ID", "").strip()
                if raw_pane:
                    norm_id = normalize_pane_id(raw_pane)
                    term_id = (
                        raw_pane
                        if raw_pane.startswith("plugin_")
                        else f"terminal_{norm_id or raw_pane}"
                    )
                    close_pane(session, term_id)
            return 0

        if not use_json and not getattr(args, "no_tui", False):
            cal_targets = _snapshot_targets() if static_mode else []
            if static_mode:
                _eye_atomic_write(targets_file, json.dumps(cal_targets) + "\n")
            mog_bin = shutil.which("mog")
            if not mog_bin and sys.argv and os.path.isfile(sys.argv[0]) and os.access(sys.argv[0], os.X_OK):
                mog_bin = os.path.abspath(sys.argv[0])
            cal_cmd = [mog_bin] if mog_bin else [sys.executable, "-m", "panemog"]
            cal_cmd.extend(["pet", "eye", "calibrate"])
            if opt == "center":
                cal_cmd.append("center")
            cal_cmd.extend(["--tui", "-s", session])
            if static_mode:
                cal_cmd.append("--static")
            if config_override:
                cal_cmd.extend(["--config", str(config_override)])
            ok, pane_res = new_pane(
                session,
                cal_cmd,
                name="eye-calibrate",
                floating=True,
                close_on_exit=True,
                x=0,
                y=0,
                width="100%",
                height="100%",
                borderless=True,
                pinned=True,
            )
            if ok:
                mode_desc = f"{len(cal_targets)} points" if static_mode else "smooth pursuit"
                print(EYE_CALIBRATION_DISCLAIMER)
                print(f"Opened Zellij eye calibration pane ({pane_res}, {mode_desc}).")
                return 0
            try:
                targets_file.unlink()
            except OSError:
                pass
            _queue_cal(session, 2.0)
            print(EYE_CALIBRATION_DISCLAIMER)
            print(f"Queued eye calibration for {session!r} ({pane_res})")
            return 0

        _queue_cal(session, 2.0)
        msg = f"Queued eye calibration for {session!r} (look straight at center X)"
        if use_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "session": session,
                        "eye": eye_cfg,
                        "disclaimer": EYE_CALIBRATION_DISCLAIMER,
                        "message": msg,
                    },
                    indent=2,
                )
            )
        else:
            print(EYE_CALIBRATION_DISCLAIMER)
            print(msg)
        return 0

    if sub == "status":
        tracks = list_eye_tracks(session=session, limit=1)
        sota_st = sota_runtime_status(model=eye_cfg.get("model"))
        eff_engine = f"unigaze:{eye_cfg['model']}" if sota_st["ready"] else "not-installed"
        payload = {
            "ok": True,
            "session": session,
            "eye": eye_cfg,
            "effective_engine": eff_engine,
            "runtime": sota_st,
            "latest_track": tracks[0] if tracks else None,
            "modes": list(EYE_MODES),
        }
        if use_json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"Eye tracking [experimental] ({session}): mode={eye_cfg['mode']} "
                f"engine={eff_engine} "
                f"record={eye_cfg['record']} fps={eye_cfg['fps']} "
                f"camera={eye_cfg['camera'] or 'auto'}"
            )
            if tracks:
                t0 = tracks[0]
                print(f"  latest: {t0['name']} ({t0['duration']:.1f}s, {t0['sample_count']} samples)")
            if eye_cfg["mode"] != "off":
                print("  hotkeys: Cmd+R (recalibrate) | Cmd+E (stop)")
        return 0

    if sub in ("on", "eyes", "start", "follow", "focus", "reticle", "off", "stop", "toggle"):
        if sub == "toggle":
            new_mode = "off" if eye_cfg.get("mode") != "off" else "eyes"
        elif sub in ("off", "stop"):
            new_mode = "off"
        elif sub == "follow":
            new_mode = "follow"
        elif sub in ("focus", "reticle"):
            new_mode = "focus"
        else:
            new_mode = "eyes"

        if new_mode != "off" and not sota_runtime_status(model=eye_cfg.get("model"))["ready"]:
            interactive = (not use_json) and sys.stdin.isatty() and sys.stdout.isatty()
            if not interactive and not getattr(args, "yes", False):
                msg = "Eye gaze needs a one-time model download. Run `mog pet eye setup` in a terminal first."
                if use_json:
                    print(json.dumps({"ok": False, "session": session, "error": "eye_runtime_missing", "message": msg}, indent=2))
                else:
                    print(msg, file=sys.stderr)
                return 2
            if not _confirm_eye_download(eye_cfg.get("model"), assume_yes=bool(getattr(args, "yes", False))):
                print("Eye gaze left off; nothing downloaded.")
                return 1
            res = _run_eye_setup(eye_cfg, session, eye_cfg.get("model"), force=False, use_json=use_json)
            if not res.get("ok"):
                return 1
            eye_cfg = load_pet_eye_config(session)

        if new_mode != eye_cfg.get("mode"):
            try:
                parent = subprocess.run(
                    ["ps", "-o", "command=", "-p", str(os.getppid())],
                    capture_output=True, text=True, timeout=1,
                ).stdout.strip()
            except Exception:
                parent = "?"
            log(f"[{session}] eye mode {eye_cfg.get('mode')} -> {new_mode} via `mog pet eye {sub}` (parent: {parent[:80]})")
        eye_cfg["mode"] = new_mode
        if new_mode != "off":
            if bool(getattr(args, "no_rec", False)):
                eye_cfg["record"] = False
            elif len(tokens) >= 2 and tokens[1].lower() in ("no-rec", "norec"):
                eye_cfg["record"] = False
            else:
                eye_cfg["record"] = True
        if getattr(args, "camera", None):
            eye_cfg["camera"] = str(args.camera).strip()
        if getattr(args, "fps", None) is not None:
            eye_cfg["fps"] = max(2.0, min(60.0, float(args.fps)))
        elif new_mode == "focus" and float(eye_cfg.get("fps") or 15.0) < 30.0:
            eye_cfg["fps"] = 30.0
        if getattr(args, "flip_x", False):
            eye_cfg["flip_x"] = not bool(eye_cfg.get("flip_x", False))
        if getattr(args, "flip_y", False):
            eye_cfg["flip_y"] = not bool(eye_cfg.get("flip_y", False))

        save_pet_eye_config(session, eye_cfg)
        queue_pet_action(session, {"action": "eye", "sub": new_mode})
        started = False
        if new_mode != "off" and not load_pet_enabled(session, cfg):
            save_pet_enabled(session, True, cfg=cfg)
            started = ensure_pet_daemon(session, config_path=config_override, cfg=cfg)

        auto_cal = (
            new_mode != "off"
            and not use_json
            and sys.stdout.isatty()
            and not getattr(args, "no_calibrate", False)
            and not eye_is_calibrated(eye_cfg)
        )
        if use_json:
            print(json.dumps({"ok": True, "session": session, "mode": new_mode, "eye": eye_cfg, "started_pet": started}, indent=2))
        else:
            rec_note = " + recording" if (new_mode != "off" and eye_cfg["record"]) else ""
            hint_note = " (Cmd+R recalibrate, Cmd+E stop)" if new_mode != "off" else ""
            print(f"CyberPet eye tracking ({session}) -> {new_mode}{rec_note}{hint_note}")
        if auto_cal:
            # Uncalibrated gaze is ~5 cm off; open the ~30 s calibration first.
            print("Not calibrated yet: opening the ~30 s calibration. Follow the dot with your eyes.")
            mog_bin = shutil.which("mog")
            cal_cmd = [mog_bin] if mog_bin else [sys.executable, "-m", "panemog"]
            cal_cmd.extend(["pet", "eye", "calibrate", "--if-active", "-s", session])
            if config_override:
                cal_cmd.extend(["--config", str(config_override)])
            try:
                subprocess.Popen(
                    cal_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                print("Could not open calibration; press Cmd+R to run it.")
        return 0

    msg = (
        f"Unknown eye subcommand {sub!r}. "
        "Valid: status, on, eyes, follow, focus, reticle, off, toggle, cameras, tracks, calibrate, export, setup, engine, boot, voice"
    )
    if use_json:
        print(json.dumps({"ok": False, "error": msg}, indent=2))
    else:
        print(msg, file=sys.stderr)
    return 2


def _voice_cue(kind: str) -> None:
    try:
        from panemog.eye_voice import play_voice_cue

        play_voice_cue(kind)
    except Exception:
        pass


def _confirm_eye_download(model: str | None, *, assume_yes: bool = False, force: bool = False) -> bool:
    """Show the one-time download/licence notice and ask for consent (True if accepted)."""
    plan = eye_download_plan(model=model)
    if plan["ready"] and not force:
        return True
    print("")
    print(f"Eye gaze uses {plan['label']}, a neural gaze model that runs locally on this Mac.")
    print(f"  One-time download: ~{plan['total_mb']:,} MB  (disk after setup: ~{plan['disk_mb']:,} MB,")
    print("  plus ~1.5 GB GPU cache built on first run)")
    print("  Sources: Hugging Face (UniGaze/UniGaze-models), Google (MediaPipe), PyPI. All files SHA-256 pinned.")
    print("  Licence: UniGaze weights are MG-NC-RAI-2.0, non-commercial use only:")
    print(f"           {plan['license_url']}")
    print("  Video never leaves this machine.")
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        ans = input("Download and set up now? [Y/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("")
        return False
    return ans in ("", "y", "yes")


def _run_eye_setup(
    eye_cfg: dict[str, Any], session: str, model: str | None, *, force: bool, use_json: bool
) -> dict[str, Any]:
    progress = None if use_json else EyeSetupProgress(sys.stderr)
    try:
        res = setup_sota_eye_runtime(force=force, model=model, progress=progress)
    except KeyboardInterrupt:
        sys.stderr.write("\nInterrupted; the partial download resumes next time.\n")
        return {"ok": False, "error": "interrupted"}
    if res.get("ok"):
        eye_cfg["engine"] = "unigaze"
        eye_cfg["model"] = res.get("model") or eye_cfg.get("model")
        for key, val in (("cal_x", 0.0), ("cal_y", 0.0), ("cal_affine", None), ("cal_model", None), ("cal_anchors", [])):
            eye_cfg[key] = val
        save_pet_eye_config(session, eye_cfg)
        queue_pet_action(session, {"action": "eye", "sub": "reload"})
        if not use_json:
            print(f"Eye gaze ready: {res.get('model')} ({res.get('infer_ms', '?')} ms/frame on CPU; GPU kicks in after warm-up).")
    elif not use_json:
        print(f"Eye gaze setup failed: {res.get('error', 'unknown')}", file=sys.stderr)
    return res


def cmd_pet(args: argparse.Namespace) -> int:
    """Execute the ``mog pet`` CLI subcommand."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )
    action = str(getattr(args, "action", None) or "status").strip().lower()
    use_json = bool(getattr(args, "json", False))

    if action not in _PET_ACTIONS:
        msg = f"Unknown pet action {action!r}."
        if use_json:
            print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
        else:
            print(msg, file=sys.stderr)
        return 2

    if action == "status":
        _emit_pet_status(pet_status(session, cfg), use_json)
        return 0

    if action == "tricks":
        payload = {
            "count": len(PET_ANIMATIONS),
            "tricks": list(PET_ANIMATIONS),
            "groups": {k: list(v) for k, v in PET_ANIMATION_GROUPS.items()},
        }
        if use_json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"CyberPet animations ({len(PET_ANIMATIONS)}):")
            for group_name, items in PET_ANIMATION_GROUPS.items():
                print(f"  [{group_name} ({len(items)})]")
                for i in range(0, len(items), 4):
                    row = ", ".join(f"{t:<18}" for t in items[i : i + 4])
                    print(f"    {row.rstrip()}")
            print("Run: mog pet trick <name|random>")
        return 0

    if action == "trick":
        tokens = _target_tokens(args)
        raw_name = tokens[0] if tokens else "random"
        try:
            res = trigger_pet_trick(session, raw_name)
        except ValueError as exc:
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": str(exc)}, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return 2
        if use_json:
            print(json.dumps({"ok": True, "session": session, **res}, indent=2))
        else:
            print(f"Queued CyberPet trick -> {res['trick']}")
        return 0

    if action == "feed":
        tokens = _target_tokens(args)
        raw_snack = (tokens[0] if tokens else "random").strip().lower()
        snack = random.choice(PET_SNACKS) if raw_snack in ("", "random") else raw_snack
        if snack not in PET_SNACKS:
            msg = f"Unknown snack {snack!r}. Valid: random, {', '.join(PET_SNACKS)}"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        queue_pet_action(session, {"action": "feed", "snack": snack})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "feed", "snack": snack}, indent=2))
        else:
            print(f"Tossed {snack} snack to CyberPet in {session!r}")
        return 0

    if action == "play":
        tokens = _target_tokens(args)
        raw_toy = (tokens[0] if tokens else "random").strip().lower()
        toy = random.choice(PET_TOYS) if raw_toy in ("", "random") else raw_toy
        if toy not in PET_TOYS:
            msg = f"Unknown toy {toy!r}. Valid: random, {', '.join(PET_TOYS)}"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        queue_pet_action(session, {"action": "play", "toy": toy})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "play", "toy": toy}, indent=2))
        else:
            print(f"Launched CyberPet toy '{toy}' in {session!r}")
        return 0

    if action == "say":
        tokens = _target_tokens(args)
        text = " ".join(tokens).strip()
        if not text:
            msg = "Usage: mog pet say <message>"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        clipped = text[:88]
        queue_pet_action(session, {"action": "say", "text": clipped, "ttl": 6.0})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "say", "text": clipped}, indent=2))
        else:
            print(f"CyberPet whisper -> {clipped!r}")
        return 0

    if action == "quip":
        tokens = _target_tokens(args)
        raw_cat = (tokens[0] if tokens else "window").strip().lower()
        cat = "window" if raw_cat in ("", "window", "auto") else ("any" if raw_cat == "random" else raw_cat)
        if cat not in ("window", "any") and cat not in QUIP_CATEGORIES:
            msg = f"Unknown quip category {cat!r}. Valid: window, any, {', '.join(QUIP_CATEGORIES)}"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        if cat == "window":
            try:
                live_states = list_pane_states(session)
            except Exception:
                live_states = []
            text = compose_window_quip(live_states)
        else:
            text = pick_quip(cat)
        queue_pet_action(session, {"action": "quip", "category": cat, "text": text})
        if use_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "session": session,
                        "action": "quip",
                        "category": cat,
                        "quip": text,
                        "corpus_size": total_quip_count(),
                    },
                    indent=2,
                )
            )
        else:
            print(f"CyberPet quip [{cat}] -> {text!r}")
        return 0

    if action == "game":
        tokens = _target_tokens(args)
        raw_mode = (tokens[0] if tokens else "missile").strip().lower()
        if raw_mode == "stop":
            raw_mode = "off"
        elif raw_mode == "breakout-auto":
            raw_mode = "auto"
        if raw_mode == "status":
            mem = load_pet_memory()
            active_game = load_pet_game_mode(session)
            if use_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "active_game": active_game,
                            "game": "missile" if active_game == "off" else active_game,
                            "missile": {
                                "high_score": mem.get("missile_high_score", 0),
                                "games_played": mem.get("missile_games_played", 0),
                                "best_wave": mem.get("missile_best_wave", 0),
                                "intercepts": mem.get("missile_intercepts", 0),
                            },
                            "breakout": {
                                "high_score": mem.get("breakout_high_score", 0),
                                "games_played": mem.get("breakout_games_played", 0),
                                "best_wave": mem.get("breakout_best_wave", 0),
                                "bricks_broken": mem.get("breakout_bricks_broken", 0),
                            },
                        },
                        indent=2,
                    )
                )
            else:
                print(
                    f"CyberPet game [{active_game}]: "
                    f"Missile HI={mem.get('missile_high_score', 0)} (wave {mem.get('missile_best_wave', 0)})  "
                    f"Breakout HI={mem.get('breakout_high_score', 0)} (wave {mem.get('breakout_best_wave', 0)})"
                )
                print("Toggle hotkey: Cmd+Shift+G (WezTerm) or Alt+Shift+G (Zellij)")
            return 0
        if raw_mode == "toggle":
            cur_mode = load_pet_game_mode(session)
            raw_mode = "off" if cur_mode != "off" else "missile"
            if raw_mode != "off" and not load_pet_enabled(session, cfg):
                save_pet_enabled(session, True, cfg=cfg)
                ensure_pet_daemon(session, config_path=config_override, cfg=cfg)
        if raw_mode not in _VALID_GAME_MODES:
            msg = f"Unknown game mode {raw_mode!r}. Valid: missile, missile-auto, breakout, auto, toggle, off, status"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        save_pet_game_mode(session, raw_mode)
        queue_pet_action(session, {"action": "game", "mode": raw_mode})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "game", "mode": raw_mode}, indent=2))
        else:
            if raw_mode == "off":
                print(f"Stopped CyberPet game mode in {session!r} (back to work mode)")
            elif raw_mode == "missile-auto":
                print(f"Started Autonomous Missile Command (6 Panes = 6 Cities) in {session!r} (Cmd+Shift+G to toggle)")
            elif raw_mode == "missile":
                print(
                    f"Started Mog Missile Command (6 Panes = 6 Cities) in {session!r} — hover over missiles or click to fire ABM interceptors (Cmd+Shift+G to toggle)"
                )
            elif raw_mode == "auto":
                print(f"Started Autonomous CyberPet Brick Breaker in {session!r} (Cmd+Shift+G to toggle)")
            else:
                print(
                    f"Started CyberPet Brick Breaker in {session!r} — move mouse left/right over WezTerm to steer paddle (Cmd+Shift+G to toggle)"
                )
        return 0

    if action == "talk":
        tokens = _target_tokens(args)
        raw_mode = (tokens[0] if tokens else "").strip().lower()
        if not raw_mode:
            mem = load_pet_memory()
            cur = mem.get("chatter", "normal")
            if use_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "chatter": cur,
                            "corpus_size": total_quip_count(),
                            "choices": ["on", *CHATTER_MODES.keys()],
                        },
                        indent=2,
                    )
                )
            else:
                print(f"CyberPet chatter: {cur} ({total_quip_count()} Atari/arcade lines)")
                print("Modes: on, off, quiet, normal, chatty")
            return 0
        normalized = "normal" if raw_mode == "on" else raw_mode
        if normalized not in CHATTER_MODES:
            msg = f"Unknown talk mode {raw_mode!r}. Valid: on, {', '.join(CHATTER_MODES)}"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        mem = load_pet_memory()
        mem["chatter"] = normalized
        save_pet_memory(mem)
        queue_pet_action(session, {"action": "talk", "mode": normalized})
        if use_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "session": session,
                        "action": "talk",
                        "chatter": normalized,
                    },
                    indent=2,
                )
            )
        else:
            print(f"Set CyberPet chatter -> {normalized}")
        return 0

    if action == "pat":
        queue_pet_action(session, {"action": "pat"})
        running, _pid = _probe_pet_lock(session)
        if not running:
            brain = PetBrain(session=session)
            brain.record_petted()
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "pat"}, indent=2))
        else:
            print(f"Petted CyberPet in {session!r} ♥")
        return 0

    if action == "skin":
        tokens = _target_tokens(args)
        raw_skin = (tokens[0] if tokens else "").strip().lower()
        if not raw_skin:
            mem = load_pet_memory()
            cur_skin = mem.get("skin", "synth")
            if use_json:
                print(json.dumps({"ok": True, "skin": cur_skin, "choices": list(PET_SKIN_CHOICES)}, indent=2))
            else:
                print(f"Current CyberPet skin: {cur_skin}")
                print(f"Available skins: {', '.join(PET_SKIN_CHOICES)}")
            return 0
        if raw_skin not in PET_SKIN_CHOICES:
            msg = f"Unknown skin {raw_skin!r}. Valid: {', '.join(PET_SKIN_CHOICES)}"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        mem = load_pet_memory()
        mem["skin"] = raw_skin
        save_pet_memory(mem)
        queue_pet_action(session, {"action": "skin", "skin": raw_skin})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "skin", "skin": raw_skin}, indent=2))
        else:
            print(f"Set CyberPet skin -> {raw_skin}")
        return 0

    if action == "mood":
        tokens = _target_tokens(args)
        raw_ch = (tokens[0] if tokens else "").strip().lower()
        if not raw_ch:
            live = load_pet_brain_state(session) or {}
            if use_json:
                print(json.dumps({"ok": True, "chapter": live.get("chapter"), "choices": list(BEHAVIOR_CHAPTERS)}, indent=2))
            else:
                print(f"Chapters: {', '.join(BEHAVIOR_CHAPTERS)}")
            return 0
        if raw_ch not in BEHAVIOR_CHAPTERS:
            msg = f"Unknown chapter {raw_ch!r}. Valid: {', '.join(BEHAVIOR_CHAPTERS)}"
            if use_json:
                print(json.dumps({"ok": False, "session": session, "error": msg}, indent=2))
            else:
                print(msg, file=sys.stderr)
            return 2
        queue_pet_action(session, {"action": "mood", "chapter": raw_ch})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "mood", "chapter": raw_ch}, indent=2))
        else:
            print(f"Switched CyberPet chapter -> {raw_ch}")
        return 0

    if action == "name":
        tokens = _target_tokens(args)
        raw_nm = " ".join(tokens).strip()
        if not raw_nm:
            mem = load_pet_memory()
            if use_json:
                print(json.dumps({"ok": True, "name": mem.get("name", "MOG")}, indent=2))
            else:
                print(f"CyberPet name: {mem.get('name', 'MOG')}")
            return 0
        cleaned = sanitize_pet_name(raw_nm)
        mem = load_pet_memory()
        mem["name"] = cleaned
        save_pet_memory(mem)
        queue_pet_action(session, {"action": "name", "name": cleaned})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "action": "name", "name": cleaned}, indent=2))
        else:
            print(f"Renamed CyberPet -> {cleaned}")
        return 0

    if action == "journal":
        mem = load_pet_memory()
        live = load_pet_brain_state(session)
        tier = resolve_companion_tier(mem)
        collectibles = compute_collectibles(mem, tier=tier)
        if use_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "session": session,
                        "tier": tier,
                        "collectibles": collectibles,
                        "memory": mem,
                        "live": live,
                    },
                    indent=2,
                )
            )
        else:
            print(render_pet_journal(mem, live, tier=tier, use_color=sys.stdout.isatty()))
        return 0

    if action == "once":
        pet_cfg = cfg.get("pet", {}) if isinstance(cfg, dict) else {}
        owner_hint = str(
            pet_cfg.get("window_owner", "WezTerm")
            if isinstance(pet_cfg, dict)
            else "WezTerm"
        )
        front_rect, _, _ = _window_for_session(session, owner_hint, None, -1.0, 0.0)
        panes = list_panes(session)
        tabs = list_tabs(session)
        states = list_pane_states(session)
        target = select_pet_target(panes, states, front_rect, time.monotonic(), tabs=tabs)
        ascii_lines = render_ascii_pet(states)
        payload = {"ok": True, "session": session, **target, "ascii": ascii_lines}
        if use_json:
            print(json.dumps(payload, indent=2))
        else:
            vis = "hidden" if target["hide"] else f"({target['x']}, {target['y']})"
            lbl = f" [{target['label']}]" if target["label"] else ""
            print(f"Pet ({session}): mood={target['mood']}{lbl} pos={vis}")
            for line in ascii_lines:
                print(line)
        return 0

    if action == "eye":
        return _handle_pet_eye(args, session, cfg, config_override, use_json)

    if action == "toggle":
        current = pet_status(session, cfg)
        action = "off" if (current["running"] or current["enabled"]) else "on"
        toggled = True
    else:
        toggled = False

    if action == "on":
        flags = save_pet_enabled(session, True, cfg=cfg)
        started = ensure_pet_daemon(session, config_path=config_override, cfg=cfg)
        status = pet_status(session, cfg)
        payload = {
            "ok": True,
            "action": "toggle" if toggled else "on",
            "toggled_to": "on" if toggled else None,
            "started": started,
            **status,
            **flags,
        }
        if not toggled:
            payload.pop("toggled_to", None)
        _emit_pet_status(payload, use_json, f"Enabled synthwave cyber-pet for {session!r}")
        return 0

    # action == "off"
    flags = save_pet_enabled(session, False, cfg=cfg)
    stopped = stop_pet_daemon(session)
    status = pet_status(session, cfg)
    payload = {
        "ok": True,
        "action": "toggle" if toggled else "off",
        "toggled_to": "off" if toggled else None,
        "stopped": stopped,
        **status,
        **flags,
    }
    if not toggled:
        payload.pop("toggled_to", None)
    _emit_pet_status(payload, use_json, f"Disabled synthwave cyber-pet for {session!r}")
    return 0


def cmd__pet(args: argparse.Namespace) -> int:
    """Execute the hidden ``mog _pet`` daemon entry point."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = str(getattr(args, "session", "") or "").strip() or str(cfg["grid"]["session"])
    return run_pet_daemon(session, cfg)


def configure_pet_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Configure parser options for ``mog pet``."""
    parser.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=list(_PET_ACTIONS),
        help="Pet action (default: status)",
    )
    parser.add_argument(
        "target",
        nargs="*",
        default=[],
        help="Optional target argument (trick, snack, toy, skin, chapter, name, message, or eye subcommand)",
    )
    parser.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )
    parser.add_argument("--camera", default=None, help="[experimental] Camera name or ID for mog pet eye")
    parser.add_argument("--fps", type=float, default=None, help="[experimental] FPS for mog pet eye capture/export")
    parser.add_argument(
        "--format",
        "--fmt",
        dest="format",
        default="all",
        help="Export format for mog pet eye export (json, csv, svg, blender, ae, all)",
    )
    parser.add_argument("--out", default=None, help="Output directory for mog pet eye export")
    parser.add_argument("--no-rec", action="store_true", help="Disable session eye-track recording")
    parser.add_argument("--flip-x", action="store_true", help="Flip horizontal camera gaze axis")
    parser.add_argument("--flip-y", action="store_true", help="Flip vertical camera gaze axis")
    parser.add_argument("--width", type=int, default=1920, help="Export canvas width (default: 1920)")
    parser.add_argument("--height", type=int, default=1080, help="Export canvas height (default: 1080)")
    parser.add_argument("--no-calibrate", action="store_true", help="Skip the automatic first-run eye calibration")
    parser.add_argument("--tui", action="store_true", help="Run fullscreen black calibration TUI in current terminal")
    parser.add_argument("--static", action="store_true", help="Use static multi-point X calibration instead of smooth pursuit")
    parser.add_argument("--no-tui", action="store_true", help="Queue calibration without opening a Zellij calibration pane")
    parser.add_argument("--if-active", action="store_true", help="Only run eye calibration when eye tracking is active")
    parser.add_argument("--model", default=None, help="Eye gaze model: unigaze_b16 (default), unigaze_l16, unigaze_h14")
    parser.add_argument("-y", "--yes", action="store_true", help="Accept the one-time eye model download without prompting")
    return parser


def configure_hidden_pet_parser(
    parser: argparse.ArgumentParser,
) -> argparse.ArgumentParser:
    """Configure parser options for ``mog _pet``."""
    parser.add_argument("session")
    parser.add_argument("--config")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Standalone CLI entrypoint for ``python -m panemog.pet``."""
    parser = argparse.ArgumentParser(prog="mog pet")
    configure_pet_parser(parser)
    args = parser.parse_args(argv)
    return cmd_pet(args)


if __name__ == "__main__":
    raise SystemExit(main())
