"""Fresh-session transitions and Antigravity CLI `/clear` history watcher."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from panemog.config import config_path, load_config
from panemog.history import record_event
from panemog.state import (
    list_pane_states,
    load_pane_state,
    log,
    save_pane_state,
    state_dir,
)
from panemog.timing import transition_status
from panemog.zellij import apply_pane_appearance, list_sessions

CLEAR_COMMANDS = frozenset({"/clear", "/new"})
DEFAULT_TAIL_BYTES = 262_144


def _which(name: str) -> str | None:
    import shutil  # deferred: shutil is slow to import on the hook path

    return shutil.which(name)


def agy_history_path() -> Path:
    """Return the Antigravity CLI command history JSONL path."""
    env_path = os.environ.get("PANEMOG_AGY_HISTORY")
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / ".gemini" / "antigravity-cli" / "history.jsonl"


def fresh_pane_title(cfg: dict[str, Any]) -> str:
    """Return the configured title shown for a freshly cleared session."""
    title = str(cfg.get("status", {}).get("fresh_title") or "").strip()
    return title or "new session"


def apply_fresh_state(
    cfg: dict[str, Any],
    session: str,
    pane_id: str,
    agent: str,
    *,
    session_id: str = "",
    cwd: str = "",
) -> dict[str, Any]:
    """Reset pane state to `fresh` (`○ new session`) and update Zellij appearance."""
    existing = load_pane_state(session, pane_id)
    effective_cwd = cwd or str(existing.get("cwd") or "")
    title = fresh_pane_title(cfg)
    now = time.time()
    prev_title = str(existing.get("title") or "").strip()
    prev_source = str(existing.get("title_source") or "").strip()
    prev_status = str(existing.get("status") or "").strip()
    had_non_fresh_title = bool(
        prev_title
        and prev_source != "fresh"
        and prev_status != "fresh"
        and prev_title != title
    )
    state: dict[str, Any] = {
        "pane_id": pane_id,
        "session": session,
        "agent": agent,
        "session_id": session_id,
        "title": title,
        "title_source": "fresh",
        "cwd": effective_cwd,
        "history": [],
        "updated": now,
    }
    for key in ("machine", "remote_cwd", "remote_up", "remote_watch", "model", "effort"):
        if key in existing:
            state[key] = existing[key]
    if existing.get("status") == "fresh" and existing.get("status_since") is not None:
        state["status"] = "fresh"
        state["status_since"] = existing["status_since"]
    transition_status(state, "fresh", now=now)
    save_pane_state(session, pane_id, state)
    apply_pane_appearance(
        cfg,
        session,
        pane_id,
        agent,
        "fresh",
        title,
        reset_if_untinted=True,
        cwd=effective_cwd,
    )
    if had_non_fresh_title:
        record_event(
            session,
            pane_id,
            agent or str(existing.get("agent") or ""),
            "cleared",
            title=prev_title,
            cwd=effective_cwd,
            ts=now,
        )
    return state


def is_clear_history_entry(entry: Any) -> bool:
    """Return True if a parsed `history.jsonl` record represents `/clear` or `/new`."""
    if not isinstance(entry, dict):
        return False
    display = str(entry.get("display") or "").strip().lower()
    if display not in CLEAR_COMMANDS:
        return False
    entry_type = str(entry.get("type") or "").strip()
    if entry_type and entry_type != "slash_command":
        return False
    return bool(str(entry.get("conversationId") or "").strip())


def _entry_timestamp_seconds(entry: dict[str, Any]) -> float:
    raw = entry.get("timestamp")
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.0
    # Antigravity CLI writes epoch milliseconds; tolerate seconds too.
    return val / 1000.0 if val > 1e11 else val


def apply_agy_clear_entry(
    session: str,
    cfg: dict[str, Any],
    entry: dict[str, Any],
    *,
    require_newer_than_state: bool = False,
) -> list[str]:
    """Apply a `/clear` or `/new` history record to matching `agy` panes in `session`."""
    if not is_clear_history_entry(entry):
        return []
    conv_id = str(entry.get("conversationId") or "").strip()
    ts_sec = _entry_timestamp_seconds(entry)
    cleared: list[str] = []

    for st in list_pane_states(session):
        if st.get("agent") != "agy":
            continue
        if str(st.get("session_id") or "") != conv_id:
            continue
        pane_id = str(st.get("pane_id") or "").strip()
        if not pane_id:
            continue
        if require_newer_than_state and ts_sec > 0:
            updated = float(st.get("updated") or 0.0)
            if ts_sec < updated:
                continue
        apply_fresh_state(
            cfg,
            session,
            pane_id,
            "agy",
            session_id="",
            cwd=str(st.get("cwd") or ""),
        )
        try:
            from panemog.atari_sfx import play_cue

            play_cue("clear", cfg)
        except Exception:
            pass
        log(f"[{session}:{pane_id}] agy /clear -> {fresh_pane_title(cfg)!r}")
        cleared.append(pane_id)

    return cleared


def _iter_history_tail(path: Path, tail_bytes: int = DEFAULT_TAIL_BYTES) -> tuple[list[dict[str, Any]], int, int]:
    """Read complete JSON records from the tail of `path`. Returns `(entries, inode, offset)`."""
    try:
        st = path.stat()
    except OSError:
        return [], 0, 0

    inode = int(st.st_ino)
    size = int(st.st_size)
    start = max(0, size - tail_bytes) if tail_bytes > 0 else 0

    try:
        with path.open("rb") as f:
            if start > 0:
                f.seek(start)
                # Skip partial first line when seeking into the middle of the file.
                f.readline()
            raw = f.read()
    except OSError:
        return [], inode, size

    last_nl = raw.rfind(b"\n")
    if last_nl == -1:
        return [], inode, size - len(raw)

    complete = raw[: last_nl + 1]
    end_offset = size - (len(raw) - (last_nl + 1))

    entries: list[dict[str, Any]] = []
    for raw_line in complete.splitlines():
        if not raw_line.strip():
            continue
        try:
            parsed = json.loads(raw_line.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(parsed, dict):
            entries.append(parsed)
    return entries, inode, end_offset


def sync_agy_clears(
    session: str,
    cfg: dict[str, Any],
    history_path: Path | None = None,
    *,
    tail_bytes: int = DEFAULT_TAIL_BYTES,
) -> list[str]:
    """Catch up any `agy` panes whose conversation already saw `/clear` in history."""
    path = history_path or agy_history_path()
    entries, _, _ = _iter_history_tail(path, tail_bytes=tail_bytes)
    cleared: list[str] = []
    for entry in entries:
        cleared.extend(
            apply_agy_clear_entry(session, cfg, entry, require_newer_than_state=True)
        )
    return cleared


def _watcher_lock_path(session: str) -> Path:
    safe = "".join(c for c in (session or "default") if c.isalnum() or c in "-_.") or "default"
    return state_dir() / f"watch-{safe}.lock"


def _acquire_watcher_lock(session: str):
    """Acquire an exclusive non-blocking lock for `session`; returns open file or None."""
    lock_path = _watcher_lock_path(session)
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


def is_watcher_running(session: str) -> bool:
    """Return True if a `_watch` process currently holds the lock for `session`."""
    lock_path = _watcher_lock_path(session)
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


def _session_is_active(session: str) -> bool:
    sessions = dict(list_sessions())
    if session not in sessions:
        return False
    return not sessions[session]


def ensure_agy_watcher(
    panemog_cmd: str,
    session: str,
    config_override: str | None = None,
) -> bool:
    """Ensure a single detached `mog _watch <session>` process is running."""
    if not session or os.environ.get("PANEMOG_NO_WATCHER"):
        return False
    if is_watcher_running(session):
        return False
    if not _session_is_active(session):
        return False

    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    if panemog_cmd and os.path.isfile(panemog_cmd) and os.access(panemog_cmd, os.X_OK):
        cmd = [panemog_cmd, "_watch", session]
    else:
        cmd = [sys.executable, "-m", "panemog", "_watch", session]
    if config_override:
        cmd.extend(["--config", config_override])
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=env,
    )
    return True


def _config_mtime(override: str | None) -> float:
    try:
        return config_path(override).stat().st_mtime
    except OSError:
        return 0.0


def run_agy_watcher(
    session: str,
    config_override: str | None = None,
    *,
    history_path: Path | None = None,
    poll_interval: float = 0.25,
    session_check_ticks: int = 40,
    sleep_fn: Callable[[float], None] = time.sleep,
    session_active_fn: Callable[[str], bool] | None = None,
    max_ticks: int | None = None,
) -> None:
    """Tail Antigravity CLI `history.jsonl` and reset panes when `/clear` or `/new` runs."""
    lock_file = _acquire_watcher_lock(session)
    if lock_file is None:
        return

    path = history_path or agy_history_path()
    check_active = session_active_fn or _session_is_active
    interval = max(0.05, float(poll_interval))
    check_every = max(1, int(session_check_ticks))

    try:
        cfg_mtime = _config_mtime(config_override)
        cfg = load_config(config_override)

        entries, inode, offset = _iter_history_tail(path)
        for entry in entries:
            apply_agy_clear_entry(session, cfg, entry, require_newer_than_state=True)

        ticks = 0
        while max_ticks is None or ticks < max_ticks:
            if ticks > 0 and ticks % check_every == 0:
                if not state_dir().is_dir() or not check_active(session):
                    return
                new_mtime = _config_mtime(config_override)
                if new_mtime != cfg_mtime:
                    cfg_mtime = new_mtime
                    cfg = load_config(config_override)

            try:
                st = path.stat()
            except OSError:
                st = None

            if st is not None:
                cur_inode = int(st.st_ino)
                cur_size = int(st.st_size)
                if cur_inode != inode or cur_size < offset:
                    inode = cur_inode
                    offset = 0
                if cur_size > offset:
                    try:
                        with path.open("rb") as f:
                            f.seek(offset)
                            chunk = f.read()
                    except OSError:
                        chunk = b""
                    if chunk:
                        last_nl = chunk.rfind(b"\n")
                        if last_nl != -1:
                            complete = chunk[: last_nl + 1]
                            offset += last_nl + 1
                            for raw_line in complete.splitlines():
                                if not raw_line.strip():
                                    continue
                                try:
                                    parsed = json.loads(
                                        raw_line.decode("utf-8", errors="replace")
                                    )
                                except ValueError:
                                    continue
                                if isinstance(parsed, dict):
                                    apply_agy_clear_entry(
                                        session,
                                        cfg,
                                        parsed,
                                        require_newer_than_state=False,
                                    )
                                    try:
                                        from panemog.forks import apply_agy_fork_entry

                                        apply_agy_fork_entry(
                                            session, cfg, parsed, config_override=config_override,
                                            panemog_cmd=_which("mog") or _which("panemog"),
                                        )
                                    except Exception as exc:
                                        log(f"[{session}] agy fork pane error: {exc!r}")

            ticks += 1
            if ticks % 4 == 0:
                try:
                    from panemog.harnesses import poll_generic_watcher_panes

                    poll_generic_watcher_panes(session, cfg)
                except Exception as exc:
                    log(f"[{session}] generic harness watcher error: {exc!r}")
                try:
                    from panemog.queue import process_queues_once

                    process_queues_once(session, cfg)
                except Exception as exc:
                    log(f"[{session}] queue tick error: {exc!r}")
            if ticks % 20 == 0:
                try:
                    from panemog.snapshots import checkpoint_session

                    min_iv = float(cfg.get("snapshots", {}).get("auto_interval_seconds", 60) or 0)
                    if min_iv > 0:
                        checkpoint_session(session, cfg, min_interval=min_iv)
                except Exception as exc:
                    log(f"[{session}] snapshot tick error: {exc!r}")
            if max_ticks is not None and ticks >= max_ticks:
                return
            sleep_fn(interval)
    except Exception as exc:
        log(f"[{session}] agy watcher error: {exc!r}")
    finally:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            lock_file.close()
        except OSError:
            pass
