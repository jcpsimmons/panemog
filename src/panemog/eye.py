"""Eye gaze: the standalone ``mog eye`` feature and its ``mog _eye`` daemon.

Eye tracking used to live inside the CyberPet daemon. It now runs on its own:

- its own daemon (``mog _eye <session>``) and lock, so the pet and eye tracking start,
  stop and crash independently;
- its own action queue (calibration, reloads);
- its own instance of the overlay binary, used only to draw the gaze reticle;
- notices (calibrated, voice hints, errors) shown in the eye top bar instead of the
  pet's speech bubble.

The pet keeps its gaze-driven ``eyes`` / ``follow`` modes by reading the latest gaze
sample this daemon publishes (``<session>.eye.gaze.json``).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from panemog.config import load_config
from panemog.eye_voice import ClosedEyeDetector, ensure_claude_ptt_binding
from panemog.mic_level import MicLevelMonitor
from panemog.eye_voice import VoiceFollower, agent_status_from_title
from panemog.mouse_daemon import (
    _acknowledge_pane_click,
    _build_state_map,
    _filter_active_tab_panes,
    get_left_click_count,
    get_mouse_location,
    is_mouse_button_down,
)
from panemog.pet import (
    PET_GAZE_MODES,
    _DICTATION_HOLD_BUTTONS,
    _atomic_write_text,
    _clamp_to_window,
    _close_eye_tracker,
    _close_overlay,
    _poll_overlay_events,
    _send_overlay_cmd,
    _spawn_eye_tracker,
    _spawn_overlay,
    _target_tokens,
    _window_for_session,
    ensure_pet_binary,
    ensure_pet_daemon,
    load_pet_enabled,
    save_pet_enabled,
)
from panemog.pet_eye import (
    EYE_CALIBRATION_DISCLAIMER,
    EYE_MODES,
    EXPORT_FORMATS,
    UNIGAZE_MODELS,
    EyeSetupProgress,
    EyeTrackRecorder,
    GazeCursorFilter,
    GazePaneFocusTracker,
    GazeStabilizer,
    OnlineClickCalibrator,
    _atomic_write_text as _eye_atomic_write,
    apply_calibration,
    build_layout_calibration_targets,
    compute_calibration_offset,
    export_eye_track,
    eye_download_plan,
    eye_is_calibrated,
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
    write_eye_boot_status,
    write_eye_gaze,
    write_eye_notice,
)
from panemog.state import (
    _safe_segment,
    list_pane_states,
    log,
    normalize_pane_id,
    state_dir,
)
from panemog.zellij import (
    close_pane,
    dump_screen,
    focus_pane_id,
    list_panes,
    list_sessions,
    list_tabs,
    new_pane,
    set_pane_border_style,
    set_session_theme_mode,
    write_bytes,
)

# Seconds the WezTerm window may stay hidden before the tracker (and camera) is stopped:
# a restart costs a fresh ~20 s GPU warm-up.
EYE_HIDE_GRACE_S = 120.0
# The daemon exits this long after eye mode goes off with nothing pending.
EYE_IDLE_EXIT_S = 3.0
_GAZE_PUBLISH_S = 0.05  # ~20 Hz

EYE_SUBCOMMANDS = (
    "status",
    "on",
    "eyes",
    "start",
    "follow",
    "focus",
    "reticle",
    "off",
    "stop",
    "toggle",
    "cameras",
    "tracks",
    "export",
    "setup",
    "install",
    "engine",
    "model",
    "calibrate",
    "topbar",
    "voice",
)


# -- daemon plumbing ---------------------------------------------------------------


def eye_lock_path(session: str) -> Path:
    """Return the flock lock file path for the ``mog _eye`` daemon."""
    return state_dir() / f"eye-{_safe_segment(session)}.lock"


def eye_actions_path(session: str) -> Path:
    """Return the queued eye actions JSON file path."""
    return state_dir() / f"eye-actions-{_safe_segment(session)}.json"


def queue_eye_action(
    session: str,
    action: dict[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Append an action (calibrate, reload, ...) for the running ``mog _eye`` daemon."""
    ts = float(now if now is not None else time.time())
    entry = {**action, "ts": ts}
    path = eye_actions_path(session)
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
    _atomic_write_text(path, json.dumps(existing), ".tmp-eye-act-")
    return entry


def _pending_eye_actions(session: str, *, max_age_sec: float = 15.0) -> bool:
    path = eye_actions_path(session)
    if not path.is_file():
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, list):
        return False
    now_val = time.time()
    return any(isinstance(it, dict) and (now_val - float(it.get("ts") or 0.0)) <= max_age_sec for it in raw)


def _consume_eye_actions(session: str, *, max_age_sec: float = 15.0) -> list[dict[str, Any]]:
    """Read and remove queued eye actions if fresh."""
    path = eye_actions_path(session)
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
        return [
            item
            for item in raw
            if isinstance(item, dict) and (now_val - float(item.get("ts") or 0.0)) <= max_age_sec
        ]
    except (OSError, ValueError, TypeError):
        return []


def _acquire_eye_lock(session: str):
    """Acquire an exclusive non-blocking flock for ``session``; return open file or None."""
    lock_path = eye_lock_path(session)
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


def _probe_eye_lock(session: str) -> tuple[bool, int | None]:
    """Return ``(is_running, pid)`` by probing the eye daemon flock."""
    lock_path = eye_lock_path(session)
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


def ensure_eye_daemon(
    session: str,
    *,
    config_path: str | Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Ensure a single detached ``mog _eye <session>`` daemon is running on macOS."""
    _ = cfg
    if (
        sys.platform != "darwin"
        or os.environ.get("PANEMOG_NO_EYE_DAEMON")
        or os.environ.get("PANEMOG_NO_PET_DAEMON")
    ):
        return False
    running, _pid = _probe_eye_lock(session)
    if running:
        return True
    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    cmd = [sys.executable, "-m", "panemog", "_eye", session]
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


def stop_eye_daemon(session: str) -> bool:
    """Stop a running eye daemon for ``session`` via SIGTERM."""
    running, pid = _probe_eye_lock(session)
    if not running or pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not _probe_eye_lock(session)[0]:
            return True
        time.sleep(0.05)
    return not _probe_eye_lock(session)[0]


def _mog_cmd() -> list[str]:
    mog_bin = shutil.which("mog")
    if not mog_bin and sys.argv and os.path.isfile(sys.argv[0]) and os.access(sys.argv[0], os.X_OK):
        mog_bin = os.path.abspath(sys.argv[0])
    return [mog_bin] if mog_bin else [sys.executable, "-m", "panemog"]


# -- daemon --------------------------------------------------------------------------


def _os_notify(title: str, body: str) -> None:
    """Best-effort macOS notification (for errors the closed top bar can't show)."""
    if sys.platform != "darwin":
        return
    script = f"display notification {json.dumps(body)} with title {json.dumps(title)}"
    try:
        subprocess.Popen(
            ["osascript", "-e", script],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def run_eye_daemon(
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
    """Run the eye gaze daemon loop: tracker, pane focus, reticle overlay, voice."""
    lock_file = _acquire_eye_lock(session)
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
    owner_hint = str(pet_cfg.get("window_owner", "WezTerm") if isinstance(pet_cfg, dict) else "WezTerm")
    overlay_spawner = spawn_overlay_fn or _spawn_overlay
    overlay_proc: Any = None
    last_overlay_spawn_ts = -10.0
    overlay_bin: Path | None = binary_path
    last_payload: dict[str, Any] | None = None
    last_send_ts = -1.0

    cached_panes: list[dict[str, Any]] = []
    cached_tabs: list[dict[str, Any]] = []
    cached_states: dict[str, dict[str, Any]] = {}
    cached_wt_pane: dict[str, Any] | None = None
    last_cfg_ts = -1.0
    last_panes_ts = -1.0
    last_wt_ts = -1.0
    last_session_ts = time.monotonic()
    consecutive_session_misses = 0
    idle_since: float | None = None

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
    # The pane hit-test uses its own fixation/saccade-aware filter: the stabilizer's
    # deadband (good for steady pane focus) lags real jumps.
    reticle_filter = GazeCursorFilter()
    click_calibrator = OnlineClickCalibrator()
    click_calibrator.seed_anchors(eye_cfg.get("cal_anchors"))
    latest_raw_features: list[float] | None = None
    latest_raw_features_at = -10.0
    latest_raw_blink = False
    closed_eyes = ClosedEyeDetector()
    latest_raw_ears: tuple[float, float] = (0.3, 0.3)
    last_click_count: int | None = None
    gaze_focus_tracker = GazePaneFocusTracker(dwell_seconds=0.28, cooldown_seconds=0.22)
    styled_focus_pane: str | None = None
    last_focus_center: tuple[float, float] | None = None
    eye_theme_active = False
    last_theme_retry_ts = -10.0
    eye_topbar_pane_id: str | None = None
    last_eye_topbar_ts = -10.0
    eye_boot: dict[str, Any] = {"pending": False}
    eye_boot_written: tuple[Any, ...] | None = None
    eye_hidden_since: float | None = None
    last_gaze_publish = -10.0
    # Voice follows gaze: real daemon only (tests inject a fake tracker).
    voice_follower: VoiceFollower | None = (
        VoiceFollower(
            session,
            write_bytes_fn=write_bytes,
            dump_screen_fn=lambda sess, pane: dump_screen(sess, pane),
            mic=MicLevelMonitor(),
            claude_ptt_fn=ensure_claude_ptt_binding,
        )
        if spawn_eye_fn is None
        else None
    )
    voice_dbg_last: tuple[Any, ...] | None = None
    eye_spawned_fps: float | None = None
    eye_error_noticed = False
    now = 0.0

    def _notice(text: str, ttl: float = 3.0) -> None:
        write_eye_notice(session, text, ttl)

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
        bar_cmd = _mog_cmd() + ["eye", "topbar", "-s", session]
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

    iterations = 0
    try:
        while not stop_requested:
            if max_iterations is not None and iterations >= max_iterations:
                break

            now = time.monotonic()
            if last_cfg_ts < 0 or (now - last_cfg_ts) >= 0.5:
                eye_cfg = load_pet_eye_config(session)
                last_cfg_ts = now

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
                    log(f"[{session}] eye daemon stopping: session gone")
                    break

            front_rect, cached_wt_pane, last_wt_ts = _window_for_session(
                session, owner_hint, cached_wt_pane, last_wt_ts, now
            )
            if front_rect is not None and (last_panes_ts < 0 or (now - last_panes_ts) >= 0.35):
                cached_panes = list_panes(session)
                cached_tabs = list_tabs(session)
                cached_states = _build_state_map(list_pane_states(session))
                last_panes_ts = now

            # -- actions ------------------------------------------------------------
            queued_actions = _consume_eye_actions(session)
            for act in queued_actions:
                eye_cfg = load_pet_eye_config(session)
                eye_error_noticed = False
                sub = str(act.get("sub") or act.get("action") or "status").strip().lower()
                if sub == "calibrate":
                    dur = max(0.35, min(10.0, float(act.get("duration") or 2.0)))
                    calibrating_settle = min(0.35, dur * 0.2)
                    calibrating_started_at = now
                    calibrating_until = now + dur
                    calibrating_samples = []
                    _notice("CALIBRATING...", dur + 1.0)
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
                    gaze_stabilizer.reset()
                    gaze_focus_tracker.reset()
                    _notice("EYE CALIBRATED ★", 7.0)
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
                    _notice("VOICE ON" if eye_cfg.get("voice", True) else "VOICE OFF", 2.0)

            if cal_stream_path is not None and now > cal_stream_until:
                cal_stream_path = None
                cal_stream_until = -1.0

            eye_mode = str(eye_cfg.get("mode") or "off")
            calibrating_now = (cal_stream_path is not None and now <= cal_stream_until) or calibrating_until > now
            # Overlay/reticle visibility: needs the session's window in front and no calibration.
            hidden = front_rect is None or calibrating_now

            # -- lifetime -----------------------------------------------------------
            busy = eye_mode != "off" or calibrating_now or calibrating_until > 0 or bool(queued_actions)
            if busy:
                idle_since = None
            else:
                if idle_since is None:
                    idle_since = now
                if (now - idle_since) >= EYE_IDLE_EXIT_S and not _pending_eye_actions(session):
                    # Re-check: `mog eye focus` may have just turned it back on and, seeing
                    # this daemon's lock, not spawned a new one.
                    eye_cfg = load_pet_eye_config(session)
                    if str(eye_cfg.get("mode") or "off") == "off":
                        log(f"[{session}] eye daemon stopping: eye mode off")
                        break
                    idle_since = None

            # Keep the tracker alive through brief hides (app switch, pane churn).
            if front_rect is None:
                if eye_hidden_since is None:
                    eye_hidden_since = now
            else:
                eye_hidden_since = None
            hide_grace_over = eye_hidden_since is not None and (now - eye_hidden_since) >= EYE_HIDE_GRACE_S
            need_eye_proc = (eye_mode != "off" and not hide_grace_over) or calibrating_now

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
                        elif not eye_error_noticed:
                            _notice("EYE: RUN mog eye setup", 5.0)
                            eye_error_noticed = True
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

            # -- tracker samples ----------------------------------------------------
            if eye_proc is not None:
                for sample in _poll_overlay_events(eye_proc, eye_buf):
                    if sample.get("error"):
                        err_code = str(sample.get("error"))
                        if not eye_error_noticed:
                            _notice(f"EYE ERR: {err_code[:24]}", 4.5)
                            eye_error_noticed = True
                        if err_code in ("camera_permission_denied", "no_camera_found"):
                            if spawn_eye_fn is None:  # real daemon only; tests use a fake tracker
                                _os_notify(
                                    "Eye tracking stopped",
                                    "No camera found." if err_code == "no_camera_found"
                                    else "Camera access denied: allow your terminal in System Settings > Privacy > Camera.",
                                )
                            eye_cfg["mode"] = "off"
                            save_pet_eye_config(session, eye_cfg)
                            log(f"[{session}] eye mode -> off ({err_code})")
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
                            closed_eyes.update(*latest_raw_ears, latest_raw_blink, now)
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

            # Share gaze with the pet for its eyes/follow modes (~20 Hz).
            if eye_mode in PET_GAZE_MODES and latest_eye is not None and (now - last_gaze_publish) >= _GAZE_PUBLISH_S:
                last_gaze_publish = now
                write_eye_gaze(
                    session,
                    {
                        "ts": round(time.time(), 3),
                        "mode": eye_mode,
                        "nx": round(float(latest_eye.get("nx", 0.5)), 4),
                        "ny": round(float(latest_eye.get("ny", 0.5)), 4),
                        "gaze_x": round(float(latest_eye.get("gaze_x", 0.0)), 4),
                        "gaze_y": round(float(latest_eye.get("gaze_y", 0.0)), 4),
                        "blink": bool(latest_eye.get("blink", False)),
                        "wink": latest_eye.get("wink") or None,
                        "rec": eye_recorder is not None,
                    },
                )

            # -- implicit click self-calibration on the active WezTerm grid ----------
            if eye_mode != "off" and front_rect is not None and not hidden:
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
                            wx_c, wy_c, ww_c, wh_c = (float(v) for v in front_rect)
                            if (
                                ww_c > 10.0
                                and wh_c > 10.0
                                and wx_c <= mpos[0] <= wx_c + ww_c
                                and wy_c <= mpos[1] <= wy_c + wh_c
                            ):
                                new_model = click_calibrator.record_click(
                                    latest_raw_features,
                                    (mpos[0] - wx_c) / ww_c,
                                    (mpos[1] - wy_c) / wh_c,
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
                _notice("EYE CALIBRATED ★", 7.0)
                calibrating_started_at = -1.0
                calibrating_until = -1.0
                calibrating_samples = []

            # -- focus mode: pane hit-test, focus switch, reticle --------------------
            payload: dict[str, Any] = {"hide": True, "eye_reticle": False}
            voice_focus_pane: str | None = None
            if eye_mode != "focus":
                gaze_focus_tracker.reset()
                last_focus_center = None
                _set_focus_border(None)
            elif latest_eye is not None and front_rect is not None and not hidden:
                wx, wy, ww, wh = (float(v) for v in front_rect)
                # Hit-test with the fixation/saccade-aware point: steady on a pane,
                # switches within ~2 samples of a real jump.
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
                dictation_hold = any(is_mouse_button_down(btn) for btn in _DICTATION_HOLD_BUTTONS)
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
                    focus_id, dwell = gaze_focus_tracker.step(now, hit_id, current_focused_id=cur_focused)
                    # Reticle snaps to the center of the pane being looked at.
                    if hit_rect is not None:
                        target_fx = round(hit_rect[0] + hit_rect[2] * 0.5, 1)
                        target_fy = round(hit_rect[1] + hit_rect[3] * 0.5, 1)
                        last_focus_center = (target_fx, target_fy)
                    elif last_focus_center is not None:
                        target_fx, target_fy = last_focus_center
                payload = {
                    "hide": False,
                    "eye_reticle": True,
                    "eye_mode": "focus",
                    "x": target_fx,
                    "y": target_fy,
                    "eye_dwell": round(dwell, 3),
                    "win_x": round(wx, 1),
                    "win_y": round(wy, 1),
                    "win_w": round(ww, 1),
                    "win_h": round(wh, 1),
                }
                voice_focus_pane = cur_focused
                if focus_id:
                    if focus_pane_id(session, f"terminal_{focus_id}"):
                        _acknowledge_pane_click(session, focus_id, cfg)
                        _set_focus_border(focus_id)
                        last_panes_ts = -1.0
                        voice_focus_pane = focus_id
                elif cur_focused is not None:
                    _set_focus_border(cur_focused)

            # -- voice follows gaze --------------------------------------------------
            if voice_follower is not None:
                v_dbg = (
                    eye_mode,
                    bool(eye_cfg.get("voice", True)),
                    bool(eye_boot.get("pending")),
                    front_rect is not None,
                    hidden,
                )
                if v_dbg != voice_dbg_last:
                    voice_dbg_last = v_dbg
                    log(
                        f"[{session}] voice gate mode={v_dbg[0]} voice={v_dbg[1]} warming={v_dbg[2]} "
                        f"front={v_dbg[3]} hide={v_dbg[4]}"
                    )
                voice_on = eye_mode == "focus" and bool(eye_cfg.get("voice", True)) and not hidden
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
                            (now - latest_raw_features_at) <= 0.25 and closed_eyes.closed(now)
                        ),
                    )
                except Exception as exc:
                    log(f"voice follower error: {exc!r}")
                if voice_follower.hint:
                    _notice(voice_follower.hint, 4.0)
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

            _set_eye_theme(eye_mode == "focus" and not hidden)
            _sync_eye_topbar(eye_mode != "off" and not hidden)

            # -- reticle overlay (focus mode only) -----------------------------------
            if eye_mode == "focus" and (overlay_proc is None or overlay_proc.poll() is not None):
                if overlay_proc is not None:
                    _close_overlay(overlay_proc)
                    overlay_proc = None
                if (now - last_overlay_spawn_ts) >= 2.0:
                    last_overlay_spawn_ts = now
                    try:
                        if overlay_bin is None and spawn_overlay_fn is None:
                            overlay_bin = ensure_pet_binary()
                            if overlay_bin is None:
                                # A failing swift build blocks this loop; don't retry for 5 min.
                                last_overlay_spawn_ts = now + 300.0
                                log(f"[{session}] eye overlay build failed; retrying in 5 min")
                        if overlay_bin is not None or spawn_overlay_fn is not None:
                            overlay_proc = overlay_spawner(overlay_bin or Path("panemog-pet-overlay"))
                            last_payload = None
                    except Exception as exc:
                        log(f"[{session}] eye overlay spawn failed: {exc!r}")
                        overlay_proc = None
            if overlay_proc is not None:
                _poll_overlay_events(overlay_proc, [""])  # drain; the reticle emits no events
                if payload != last_payload or (now - last_send_ts) >= 0.4:
                    if _send_overlay_cmd(overlay_proc, payload):
                        last_payload = dict(payload)
                        last_send_ts = now
                    else:
                        _close_overlay(overlay_proc)
                        overlay_proc = None
                if eye_mode != "focus" and payload.get("hide"):
                    # Reticle no longer needed: free the overlay process.
                    _close_overlay(overlay_proc)
                    overlay_proc = None

            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if stop_requested:
                break

            if calibrating_now:
                time.sleep(0.06)
            elif eye_mode in ("follow", "focus", "eyes") and front_rect is not None:
                time.sleep(0.03)
            else:
                time.sleep(0.1 if front_rect is not None else 0.3)
    finally:
        _set_focus_border(None)
        _set_eye_theme(False)
        _sync_eye_topbar(False)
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
        try:
            write_eye_boot_status(session, {"pending": False, "remaining": None, "eta": None, "ts": round(time.time(), 2)})
        except Exception:
            pass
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


# -- CLI -------------------------------------------------------------------------------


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
        queue_eye_action(session, {"sub": "reload"})
        if not use_json:
            print(f"Eye gaze ready: {res.get('model')} ({res.get('infer_ms', '?')} ms/frame on CPU; GPU kicks in after warm-up).")
    elif not use_json:
        print(f"Eye gaze setup failed: {res.get('error', 'unknown')}", file=sys.stderr)
    return res


def _emit_error(msg: str, use_json: bool, code: int = 2) -> int:
    if use_json:
        print(json.dumps({"ok": False, "error": msg}, indent=2))
    else:
        print(msg, file=sys.stderr)
    return code


def handle_eye(
    args: argparse.Namespace,
    session: str,
    cfg: dict[str, Any],
    config_override: str | None,
    use_json: bool,
) -> int:
    """Handle ``mog eye <subcommand>`` (and the ``mog pet eye`` alias)."""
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
            return _emit_error(f"Unknown model {req!r}. Valid: {', '.join(UNIGAZE_MODELS)}", use_json)
        if not sota_runtime_status(model=req)["ready"]:
            if use_json:
                print(json.dumps({"ok": False, "error": f"{req} not installed; run `mog eye setup {req}`"}, indent=2))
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
        queue_eye_action(session, {"sub": "reload"})
        if use_json:
            print(json.dumps({"ok": True, "session": session, "model": req}, indent=2))
        else:
            print(f"Eye model ({session}) -> {req} (calibration reset; Cmd+R to calibrate)")
        return 0

    if sub == "cameras":
        cams = list_cameras()
        if use_json:
            print(json.dumps({"ok": True, "cameras": cams}, indent=2))
        elif not cams:
            print("No cameras found (or eye runtime not installed: run `mog eye setup`).")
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
            return _emit_error(f"Unknown format {fmt!r}. Valid: {', '.join(EXPORT_FORMATS)}", use_json)
        resolved = resolve_eye_track_path(target_track, session=session)
        if resolved is None:
            return _emit_error(f"No eye track found matching {target_track!r}", use_json)
        written = export_eye_track(
            resolved,
            fmt=fmt,
            out_dir=getattr(args, "out", None),
            fps=getattr(args, "fps", None),
            width=int(getattr(args, "width", 1920) or 1920),
            height=int(getattr(args, "height", 1080) or 1080),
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
            queue_eye_action(session, {"sub": "reload_cfg"})
            _voice_cue("on" if new else "off")
            cur = new
        elif arg != "status":
            print("Usage: mog eye voice [on|off|toggle|status]", file=sys.stderr)
            return 2
        if use_json:
            print(json.dumps({"ok": True, "session": session, "voice": cur}, indent=2))
        else:
            print(
                f"Voice follows gaze ({session}): {'on' if cur else 'off'}  "
                "(Claude Code + Antigravity; close eyes ~0.6 s or say \"send it\" to submit)"
            )
        return 0

    if sub == "calibrate":
        return _handle_calibrate(args, session, eye_cfg, tokens, config_override, use_json)

    if sub == "status":
        tracks = list_eye_tracks(session=session, limit=1)
        sota_st = sota_runtime_status(model=eye_cfg.get("model"))
        eff_engine = f"unigaze:{eye_cfg['model']}" if sota_st["ready"] else "not-installed"
        running, pid = _probe_eye_lock(session)
        payload = {
            "ok": True,
            "session": session,
            "eye": eye_cfg,
            "effective_engine": eff_engine,
            "runtime": sota_st,
            "daemon_running": running,
            "daemon_pid": pid,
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
                f"camera={eye_cfg['camera'] or 'auto'} daemon={'running' if running else 'stopped'}"
            )
            if tracks:
                t0 = tracks[0]
                print(f"  latest: {t0['name']} ({t0['duration']:.1f}s, {t0['sample_count']} samples)")
            if eye_cfg["mode"] != "off":
                print("  hotkeys: Cmd+R (recalibrate) | Cmd+E (stop) | Cmd+Shift+M (voice)")
        return 0

    if sub in ("on", "eyes", "start", "follow", "focus", "reticle", "off", "stop", "toggle"):
        return _handle_mode(args, session, cfg, eye_cfg, sub, tokens, config_override, use_json)

    return _emit_error(
        f"Unknown eye subcommand {sub!r}. Valid: {', '.join(EYE_SUBCOMMANDS)}",
        use_json,
    )


def _handle_mode(
    args: argparse.Namespace,
    session: str,
    cfg: dict[str, Any],
    eye_cfg: dict[str, Any],
    sub: str,
    tokens: list[str],
    config_override: str | None,
    use_json: bool,
) -> int:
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
            msg = "Eye gaze needs a one-time model download. Run `mog eye setup` in a terminal first."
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
                capture_output=True,
                text=True,
                timeout=1,
            ).stdout.strip()
        except Exception:
            parent = "?"
        log(f"[{session}] eye mode {eye_cfg.get('mode')} -> {new_mode} via `mog eye {sub}` (parent: {parent[:80]})")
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
    label_map = {"eyes": "EYE TRACK ON", "follow": "EYE FOLLOW ON", "focus": "EYE FOCUS ON", "off": "EYE TRACK OFF"}
    write_eye_notice(session, label_map.get(new_mode, "EYE MODE"), 2.5)
    started = False
    started_pet = False
    if new_mode != "off":
        started = ensure_eye_daemon(session, config_path=config_override, cfg=cfg)
        # eyes/follow move the pet with your gaze, so those modes also need the pet.
        if new_mode in PET_GAZE_MODES and not load_pet_enabled(session, cfg):
            save_pet_enabled(session, True, cfg=cfg)
            started_pet = ensure_pet_daemon(session, config_path=config_override, cfg=cfg)

    auto_cal = (
        new_mode != "off"
        and not use_json
        and sys.stdout.isatty()
        and not getattr(args, "no_calibrate", False)
        and not eye_is_calibrated(eye_cfg)
    )
    if use_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "session": session,
                    "mode": new_mode,
                    "eye": eye_cfg,
                    "started_eye": started,
                    "started_pet": started_pet,
                },
                indent=2,
            )
        )
    else:
        rec_note = " + recording" if (new_mode != "off" and eye_cfg["record"]) else ""
        hint_note = " (Cmd+R recalibrate, Cmd+E stop)" if new_mode != "off" else ""
        print(f"Eye tracking ({session}) -> {new_mode}{rec_note}{hint_note}")
    if auto_cal:
        # Uncalibrated gaze is ~5 cm off; open the ~30 s calibration first.
        print("Not calibrated yet: opening the ~30 s calibration. Follow the dot with your eyes.")
        cal_cmd = _mog_cmd() + ["eye", "calibrate", "--if-active", "-s", session]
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


def _handle_calibrate(
    args: argparse.Namespace,
    session: str,
    eye_cfg: dict[str, Any],
    tokens: list[str],
    config_override: str | None,
    use_json: bool,
) -> int:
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
        queue_eye_action(session, {"sub": "reload"})
        msg = f"Reset eye calibration for {session!r}"
        if use_json:
            print(json.dumps({"ok": True, "session": session, "eye": eye_cfg, "message": msg}, indent=2))
        else:
            print(msg)
        return 0

    def _queue_cal(target_session: str, dur_sec: float = 2.0) -> None:
        queue_eye_action(target_session, {"sub": "calibrate", "duration": dur_sec})
        ensure_eye_daemon(target_session, config_path=config_override)

    def _start_cal_stream(target_session: str, stream_file: Path) -> None:
        queue_eye_action(target_session, {"sub": "cal_stream_start", "path": str(stream_file)})
        ensure_eye_daemon(target_session, config_path=config_override)

    def _stop_cal_stream(target_session: str) -> None:
        queue_eye_action(target_session, {"sub": "cal_stream_stop"})

    def _daemon_up(target_session: str) -> bool:
        if _probe_eye_lock(target_session)[0]:
            return True
        ensure_eye_daemon(target_session, config_path=config_override)
        # The new process needs a moment to import and take its lock; without this wait
        # the calibration TUI would think there's no daemon and open a second camera tracker.
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if _probe_eye_lock(target_session)[0]:
                return True
            time.sleep(0.1)
        return False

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
                term_id = raw_pane if raw_pane.startswith("plugin_") else f"terminal_{norm_id or raw_pane}"
                close_pane(session, term_id)
        return 0

    if not use_json and not getattr(args, "no_tui", False):
        cal_targets = _snapshot_targets() if static_mode else []
        if static_mode:
            _eye_atomic_write(targets_file, json.dumps(cal_targets) + "\n")
        cal_cmd = _mog_cmd() + ["eye", "calibrate"]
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
                {"ok": True, "session": session, "eye": eye_cfg, "disclaimer": EYE_CALIBRATION_DISCLAIMER, "message": msg},
                indent=2,
            )
        )
    else:
        print(EYE_CALIBRATION_DISCLAIMER)
        print(msg)
    return 0


def _resolve_session(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    return (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )


def cmd_eye(args: argparse.Namespace) -> int:
    """Execute the ``mog eye`` CLI subcommand."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = _resolve_session(args, cfg)
    use_json = bool(getattr(args, "json", False))
    if not getattr(args, "target", None) and getattr(args, "sub", None):
        args.target = [args.sub, *list(getattr(args, "rest", []) or [])]
    return handle_eye(args, session, cfg, config_override, use_json)


def cmd__eye(args: argparse.Namespace) -> int:
    """Execute the hidden ``mog _eye`` daemon entry point."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = str(getattr(args, "session", "") or "").strip() or str(cfg["grid"]["session"])
    return run_eye_daemon(session, cfg)


def add_eye_options(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Eye flags shared by ``mog eye`` and the ``mog pet eye`` alias."""
    parser.add_argument("--camera", default=None, help="[experimental] Camera name or ID for eye capture")
    parser.add_argument("--fps", type=float, default=None, help="[experimental] FPS for eye capture/export")
    parser.add_argument(
        "--format",
        "--fmt",
        dest="format",
        default="all",
        help="Export format for eye export (json, csv, svg, blender, ae, all)",
    )
    parser.add_argument("--out", default=None, help="Output directory for eye export")
    parser.add_argument("--no-rec", action="store_true", help="Disable session eye-track recording")
    parser.add_argument("--flip-x", action="store_true", help="Flip horizontal camera gaze axis")
    parser.add_argument("--flip-y", action="store_true", help="Flip vertical camera gaze axis")
    parser.add_argument("--width", type=int, default=1920, help="Export canvas width (default: 1920)")
    parser.add_argument("--height", type=int, default=1080, help="Export canvas height (default: 1080)")
    parser.add_argument("--no-calibrate", action="store_true", help="Skip the automatic first-run eye calibration")
    parser.add_argument("--tui", action="store_true", help="Run fullscreen black calibration TUI in current terminal")
    parser.add_argument("--static", action="store_true", help="Use static multi-point X calibration instead of smooth pursuit")
    parser.add_argument("--no-tui", action="store_true", help="Queue calibration without opening a Zellij calibration pane")
    parser.add_argument("--if-active", action="store_true", help="Only act when eye tracking is active")
    parser.add_argument("--model", default=None, help="Eye gaze model: unigaze_b16 (default), unigaze_l16, unigaze_h14")
    parser.add_argument("-y", "--yes", action="store_true", help="Accept the one-time eye model download without prompting")
    return parser


def configure_eye_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Configure parser options for ``mog eye``."""
    parser.add_argument(
        "target",
        nargs="*",
        default=[],
        help=f"Eye subcommand and its argument (default: status). One of: {', '.join(EYE_SUBCOMMANDS)}",
    )
    parser.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")
    return add_eye_options(parser)


def configure_hidden_eye_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Configure parser options for ``mog _eye``."""
    parser.add_argument("session")
    parser.add_argument("--config")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Standalone CLI entrypoint for ``python -m panemog.eye``."""
    parser = argparse.ArgumentParser(prog="mog eye")
    configure_eye_parser(parser)
    return cmd_eye(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
