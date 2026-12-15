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
    _build_state_map,
    _filter_active_tab_panes,
    get_frontmost_window_if_owner,
    get_frontmost_window_info_if_owner,
    query_wezterm_active_pane,
)

_DICTATION_HOLD_BUTTONS: tuple[int, ...] = (2, 3, 4, 5, 6, 7)
# Eye modes in which the pet itself moves with your gaze (fed by the eye daemon).
PET_GAZE_MODES = ("eyes", "follow")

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
    stream_safe_states,
    total_quip_count,
)
from panemog.pet_eye import (
    read_eye_gaze,
    load_pet_eye_config,
)
from panemog.state import (
    _safe_segment,
    list_pane_states,
    log,
    normalize_pane_id,
    state_dir,
)
from panemog.zellij import (
    list_panes,
    list_sessions,
    list_tabs,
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


def _stream_redacted(session: str | None) -> bool:
    """Stream privacy (``mog redact``) for the pet; a failed read counts as off."""
    try:
        from panemog.redact import stream_redacted

        return stream_redacted(session)
    except Exception:
        return False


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
    pet_states: dict[str, dict[str, Any]] = {}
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

    # Eye tracking runs in its own daemon (panemog.eye). The pet only reads the shared
    # gaze sample for its eyes/follow modes.
    eye_cfg: dict[str, Any] = load_pet_eye_config(session)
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
                    # Stream privacy is re-read with each state refresh; the pet only
                    # ever sees titles, folders and prompts when it is off.
                    pet_states = (
                        stream_safe_states(cached_states) if _stream_redacted(session) else cached_states
                    )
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
                    states=pet_states,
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
                payload["cities"] = build_pane_cities(cached_panes, pet_states)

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
                            pet_states,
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
            eye_mode = str(eye_cfg.get("mode") or "off")
            pet_gaze = read_eye_gaze(session) if eye_mode in PET_GAZE_MODES else None
            if eye_mode in PET_GAZE_MODES:
                payload["eye_mode"] = eye_mode
                payload["eye_rec"] = bool(pet_gaze.get("rec")) if pet_gaze else False
                payload["eye_reticle"] = False
                if pet_gaze is not None:
                    payload["eye_gaze_x"] = round(float(pet_gaze.get("gaze_x", 0.0)), 4)
                    payload["eye_gaze_y"] = round(float(pet_gaze.get("gaze_y", 0.0)), 4)
                    payload["eye_blink"] = bool(pet_gaze.get("blink", False))
                    if pet_gaze.get("wink"):
                        payload["eye_wink"] = str(pet_gaze["wink"])
                    if eye_mode == "follow" and front_rect is not None and not payload.get("hide"):
                        wx, wy, ww, wh = (float(v) for v in front_rect)
                        raw_fx = wx + float(pet_gaze.get("nx", 0.5)) * ww
                        raw_fy = wy + float(pet_gaze.get("ny", 0.5)) * wh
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
                eye_follow_x = None
                eye_follow_y = None

            # Stay out of the way of the fullscreen eye calibration pane.
            if any(str(p.get("title") or "") == "eye-calibrate" for p in cached_panes if p.get("is_floating")):
                payload["hide"] = True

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

            if eye_mode == "follow" and front_rect is not None:
                time.sleep(0.03)
            else:
                time.sleep(0.1 if front_rect is not None else 0.3)
    finally:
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
            if _stream_redacted(session):
                live_states = stream_safe_states(live_states)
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
        # Eye tracking is its own feature now: `mog pet eye ...` is an alias of `mog eye ...`.
        from panemog.eye import handle_eye

        return handle_eye(args, session, cfg, config_override, use_json)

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
        help="Optional target argument (trick, snack, toy, skin, chapter, name, message; `eye ...` is an alias of `mog eye ...`)",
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
    # Flags for the `mog pet eye ...` alias (same as `mog eye`).
    from panemog.eye import add_eye_options

    add_eye_options(parser)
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
